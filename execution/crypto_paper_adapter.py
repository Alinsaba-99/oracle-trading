"""Simulated perpetual-futures paper book for the crypto lane.

Imports ``core``/``application`` and the standard library only -- never ``market``
and never ``ccxt``.  Prices and funding arrive through :class:`QuoteSource`,
injected by ``apps/cli/`` exactly as ``PaperRunner`` receives its source: a
protocol is a promise the layer contract can check, an exchange import is not.

Three accounting rules the tests exist to protect:

* a settlement is charged to the position open when it landed; long pays a
  positive rate, short receives it;
* a taker pays fee plus slippage, a maker pays only the fee;
* ``client_order_id`` is a promise -- a retry returns the original fill and
  never adds a second one -- and a book that failed reconciliation refuses new
  orders until a human says which side is wrong.

Nothing here can go live: there is no exchange client and no mode flag, and
:class:`NoopStrategy` is the default linkage, so an unlinked book emits nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Final, Literal, Protocol

Side = Literal["buy", "sell"]
Style = Literal["maker", "taker"]

_ZERO: Final[Decimal] = Decimal(0)
_BIPS: Final[Decimal] = Decimal(10_000)


class PaperError(RuntimeError):
    """The paper book cannot do what was asked."""


class NotQualifiedError(PaperError):
    """No promotion manifest is linked, so the book must stay empty."""


class ReconciliationBlockedError(PaperError):
    """A dirty reconciliation waits for a human; the book refuses to trade."""


class QuoteSource(Protocol):
    """Injected by the CLI: this layer never imports a broker or an exchange."""

    def mark(self, symbol: str) -> Decimal | None: ...

    def funding_rate(self, symbol: str, *, at: datetime) -> Decimal | None: ...


class StateStore(Protocol):
    """Restart survivability without a database import in this layer."""

    def load(self) -> Mapping[str, object] | None: ...

    def save(self, state: Mapping[str, object]) -> None: ...


class NoopStrategy:
    """The default linkage: no promoted manifest, therefore no orders."""

    qualified: bool = False

    def targets(self, *, at: datetime) -> Mapping[str, Decimal]:
        del at
        return {}


class TargetStrategy(Protocol):
    qualified: bool

    def targets(self, *, at: datetime) -> Mapping[str, Decimal]: ...


@dataclass(frozen=True, slots=True)
class FeeSchedule:
    """Realistic USD-M perpetual fees, in basis points of notional traded."""

    maker_bps: Decimal = Decimal("1.5")
    taker_bps: Decimal = Decimal("4.5")
    slippage_bps: Decimal = Decimal("1.5")

    def cost_bps(self, style: Style) -> Decimal:
        return self.maker_bps if style == "maker" else self.taker_bps + self.slippage_bps


@dataclass(frozen=True, slots=True)
class Fill:
    client_order_id: str
    symbol: str
    side: Side
    quantity: Decimal
    price: Decimal
    cost: Decimal


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    kind: Literal["fill", "funding"]
    stamp: datetime
    symbol: str
    amount: Decimal
    detail: str


@dataclass
class Position:
    """Signed size plus average entry, so the book can mark itself honestly."""

    quantity: Decimal = Decimal(0)
    entry: Decimal = Decimal(0)


@dataclass
class PaperQuotes:
    """A test double: marks and funding rates handed in explicitly."""

    marks: Mapping[str, Decimal] = field(default_factory=dict)
    fundings: Mapping[str, Decimal] = field(default_factory=dict)

    def mark(self, symbol: str) -> Decimal | None:
        return self.marks.get(symbol)

    def funding_rate(self, symbol: str, *, at: datetime) -> Decimal | None:
        del at
        return self.fundings.get(symbol)


class CryptoPaperAdapter:
    """Long/short perpetual book: capped leverage, 8h funding, idempotent orders."""

    def __init__(
        self,
        *,
        quotes: QuoteSource,
        equity: Decimal,
        fees: FeeSchedule | None = None,
        max_gross: Decimal = Decimal("2.0"),
        max_net: Decimal = Decimal("1.0"),
        max_drawdown: Decimal = Decimal("0.15"),
        strategy: TargetStrategy | None = None,
        store: StateStore | None = None,
    ) -> None:
        if equity <= 0:
            raise PaperError("equity must be positive")
        if not _ZERO < max_gross <= Decimal("2.0"):
            raise PaperError("max_gross must sit in (0, 2.0]")
        if not _ZERO < max_net <= Decimal("1.0"):
            raise PaperError("max_net must sit in (0, 1.0]")
        if not _ZERO < max_drawdown < Decimal(1):
            raise PaperError("max_drawdown must sit in (0, 1)")
        self.quotes = quotes
        self.cash = equity
        self.fees = fees or FeeSchedule()
        self.max_gross = max_gross
        self.max_net = max_net
        self.max_drawdown = max_drawdown
        self.strategy: TargetStrategy = strategy if strategy is not None else NoopStrategy()
        self.store = store
        self.high_water = equity
        self.halted: str | None = None
        self.positions: dict[str, Position] = {}
        self.fills: dict[str, Fill] = {}
        self.ledger: list[LedgerEntry] = []
        self.slippage_samples: list[Decimal] = []

    # -- geometry -------------------------------------------------------

    def unrealised(self) -> Decimal:
        """Mark to market: a book that never marks has no drawdown to stop."""
        total = _ZERO
        for symbol, position in self.positions.items():
            price = self.quotes.mark(symbol)
            if price is not None:
                total += position.quantity * (price - position.entry)
        return total

    @property
    def equity(self) -> Decimal:
        return self.cash + self.unrealised()

    def gross(self) -> Decimal:
        total = _ZERO
        for symbol, position in self.positions.items():
            price = self.quotes.mark(symbol)
            if price is not None:
                total += abs(position.quantity * price)
        return total

    def net(self) -> Decimal:
        total = _ZERO
        for symbol, position in self.positions.items():
            price = self.quotes.mark(symbol)
            if price is not None:
                total += position.quantity * price
        return total

    def leverage_ok(self, *, extra: Decimal = _ZERO) -> bool:
        equity = self.equity
        if equity <= 0:
            return False
        return (
            self.gross() + abs(extra) <= self.max_gross * equity
            and abs(self.net()) <= self.max_net * equity
        )

    def drawdown(self) -> Decimal:
        if self.high_water <= 0:
            return _ZERO
        return (self.high_water - self.equity) / self.high_water

    def halt(self, reason: str) -> None:
        self.halted = reason

    def _require_open(self) -> None:
        if self.halted is not None:
            raise ReconciliationBlockedError(f"book halted: {self.halted}")

    def allowed_targets(self) -> Mapping[str, Decimal]:
        """An unqualified strategy is not a strategy: it emits no target at all."""
        if not self.strategy.qualified:
            return {}
        if self.halted is not None:
            return {}
        return self.strategy.targets(at=datetime.now(UTC))

    # -- trading --------------------------------------------------------

    def refresh(self) -> None:
        """Mark the book, update the high-water mark, then let the stops speak."""
        equity = self.equity
        self.high_water = max(self.high_water, equity)
        self._check_drawdown()

    def _caps_ok(self, *, equity_after: Decimal, gross_after: Decimal, net_after: Decimal) -> bool:
        return bool(
            equity_after > 0
            and gross_after <= self.max_gross * equity_after
            and abs(net_after) <= self.max_net * equity_after
        )

    def submit(
        self,
        *,
        client_order_id: str,
        symbol: str,
        quantity: Decimal,
        side: Side,
        style: Style = "taker",
    ) -> Fill:
        """Idempotent on ``client_order_id``: the retry returns the first fill."""
        if client_order_id in self.fills:
            return self.fills[client_order_id]
        self._require_open()
        if quantity <= 0:
            raise PaperError("quantity must be positive")
        price = self.quotes.mark(symbol)
        if price is None or price <= 0:
            raise PaperError(f"{symbol}: no mark, refusing to invent one")

        signed = quantity if side == "buy" else -quantity
        cost = quantity * price * self.fees.cost_bps(style) / _BIPS
        book = self.positions.get(symbol, Position())
        realised = _ZERO
        if book.quantity == 0 or (book.quantity > 0) == (signed > 0):
            total = book.quantity + signed
            entry = (abs(book.quantity) * book.entry + quantity * price) / abs(total)
            updated = Position(total, entry)
        else:
            closed = min(quantity, abs(book.quantity))
            sign = Decimal(1) if book.quantity > 0 else Decimal(-1)
            realised = closed * (price - book.entry) * sign
            remaining = book.quantity + signed
            entry = price if (remaining > 0) != (book.quantity > 0) else book.entry
            updated = Position(remaining, entry) if remaining else Position()

        cash_after = self.cash + realised - cost
        unrealised_after = (
            self.unrealised()
            - book.quantity * (price - book.entry)
            + updated.quantity * (price - updated.entry)
        )
        equity_after = cash_after + unrealised_after
        gross_after = self.gross() - abs(book.quantity * price) + abs(updated.quantity * price)
        net_after = self.net() - book.quantity * price + updated.quantity * price
        if not self._caps_ok(
            equity_after=equity_after, gross_after=gross_after, net_after=net_after
        ):
            raise PaperError("leverage or net cap would be breached by this order")

        self.cash = cash_after
        if updated.quantity or updated.entry:
            self.positions[symbol] = updated
        else:
            self.positions.pop(symbol, None)
        fill = Fill(client_order_id, symbol, side, quantity, price, cost)
        self.fills[client_order_id] = fill
        self.ledger.append(
            LedgerEntry("fill", datetime.now(UTC), symbol, -cost, f"{side} {quantity}@{price}")
        )
        self._check_drawdown()
        return fill

    def apply_funding(self, *, rates: Mapping[str, Decimal], at: datetime) -> Decimal:
        """Charge long, credit short, at one 8h settlement; returns the total paid."""
        self._require_open()
        paid = _ZERO
        for symbol, position in sorted(self.positions.items()):
            rate = rates.get(symbol)
            if rate is None:
                rate = self.quotes.funding_rate(symbol, at=at)
            if rate is None:
                continue
            price = self.quotes.mark(symbol)
            if price is None:
                continue
            amount = position.quantity * price * rate
            paid += amount
            self.cash -= amount
            self.ledger.append(LedgerEntry("funding", at, symbol, -amount, f"rate {rate}"))
        self._high_water()
        self._check_drawdown()
        return paid

    def record_slippage(self, *, expected_price: Decimal, filled_price: Decimal) -> Decimal:
        """Continuous paper-vs-backtest slippage, in bips of the expected price."""
        if expected_price <= 0:
            raise PaperError("expected price must be positive")
        bps = (filled_price - expected_price) / expected_price * _BIPS
        self.slippage_samples.append(bps)
        return bps

    def mean_slippage_bps(self) -> Decimal | None:
        if not self.slippage_samples:
            return None
        return sum(self.slippage_samples) / Decimal(len(self.slippage_samples))

    def reconcile(self, *, expected: Mapping[str, Decimal]) -> None:
        """Refuse to keep trading when the book and the record disagree."""
        observed = {symbol: pos.quantity for symbol, pos in self.positions.items() if pos.quantity}
        wanted = {symbol: quantity for symbol, quantity in expected.items() if quantity}
        if observed != wanted:
            self.halt("dirty reconciliation")
            raise ReconciliationBlockedError(f"positions {observed} != expected {wanted}")

    def _high_water(self) -> None:
        self.high_water = max(self.high_water, self.equity)

    def _check_drawdown(self) -> None:
        if self.drawdown() >= self.max_drawdown:
            self.halt("drawdown limit breached")

    # -- persistence ----------------------------------------------------

    def state(self) -> dict[str, object]:
        """A restart must not silently reset a halt into a fresh book."""
        return {
            "equity": str(self.cash),
            "high_water": str(self.high_water),
            "halted": self.halted,
            "positions": [
                [symbol, str(position.quantity), str(position.entry)]
                for symbol, position in sorted(self.positions.items())
            ],
            "fills": [
                [
                    fill.client_order_id,
                    fill.symbol,
                    fill.side,
                    str(fill.quantity),
                    str(fill.price),
                    str(fill.cost),
                ]
                for _, fill in sorted(self.fills.items())
            ],
        }

    def persist(self) -> None:
        if self.store is not None:
            self.store.save(self.state())

    def restore(self) -> None:
        if self.store is None:
            return
        snapshot = self.store.load()
        if snapshot is None:
            return
        try:
            cash = Decimal(str(snapshot["equity"]))
            high_water = Decimal(str(snapshot["high_water"]))
            halted = snapshot["halted"]
            position_rows = snapshot["positions"]
            fill_rows = snapshot.get("fills", [])
            if not isinstance(position_rows, list | tuple) or not isinstance(
                fill_rows, list | tuple
            ):
                raise ValueError("expected position and fill lists")
            positions: dict[str, Position] = {}
            for symbol, quantity, entry in position_rows:
                positions[str(symbol)] = Position(Decimal(str(quantity)), Decimal(str(entry)))
            fills: dict[str, Fill] = {}
            for order_id, symbol, side, quantity, price, cost in fill_rows:
                if side not in ("buy", "sell") or order_id in fills:
                    raise ValueError("invalid fill side or duplicate client order ID")
                fills[order_id] = Fill(
                    order_id, symbol, side, Decimal(quantity), Decimal(price), Decimal(cost)
                )
        except (InvalidOperation, KeyError, IndexError, TypeError, ValueError) as err:
            self.halt("unreadable stored state")
            raise ReconciliationBlockedError(f"stored state is not readable: {err}") from err
        self.cash = cash
        self.high_water = high_water
        self.halted = str(halted) if halted is not None else None
        self.positions = positions
        self.fills = fills


__all__ = [
    "CryptoPaperAdapter",
    "FeeSchedule",
    "Fill",
    "LedgerEntry",
    "NoopStrategy",
    "NotQualifiedError",
    "PaperError",
    "PaperQuotes",
    "Position",
    "QuoteSource",
    "ReconciliationBlockedError",
    "StateStore",
    "Style",
    "TargetStrategy",
]
