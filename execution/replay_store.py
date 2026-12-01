"""In-process OMS and ledger for research, replay, and simulation tests.

State (including deduplication and order events) lives only for one run.
This is not a persistence backend for operational order or account state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class AccountEntry:
    """A single account with its current balance and invariants."""

    account_id: str = field(default_factory=lambda: str(uuid4()))
    account_type: str = "paper"
    mode: str = "research"
    initial_balance: Decimal = Decimal("0")
    current_balance: Decimal = Decimal("0")
    currency: str = "USD"
    status: str = "active"
    version: int = 1
    created_at: datetime = field(default_factory=_utcnow)

    def check_invariant(self) -> bool:
        """Balance must never be negative."""
        return self.current_balance >= 0


@dataclass(frozen=True)
class LedgerEntry:
    """A signed line in the simulated cash ledger."""

    entry_id: str = field(default_factory=lambda: str(uuid4()))
    account_id: str = ""
    order_id: str | None = None
    fill_id: str | None = None

    # Debit / credit (signed: positive = credit, negative = debit)
    amount: Decimal = Decimal("0")
    currency: str = "USD"

    # Entry type
    entry_type: str = "trade"
    # trade, commission, deposit, withdrawal, fee, roll, adjustment

    description: str = ""
    created_at: datetime = field(default_factory=_utcnow)


class InMemoryLedger:
    """Track simulated account balances and cash movements for one replay."""

    def __init__(self) -> None:
        self._accounts: dict[str, AccountEntry] = {}
        self._entries: list[LedgerEntry] = []

    # ── Account management ──────────────────────────────────────────────

    def create_account(
        self,
        account_type: str = "paper",
        initial_balance: Decimal = Decimal("0"),
        currency: str = "USD",
        mode: str = "research",
    ) -> AccountEntry:
        account = AccountEntry(
            account_type=account_type,
            initial_balance=initial_balance,
            current_balance=initial_balance,
            currency=currency,
            mode=mode,
        )
        self._accounts[account.account_id] = account
        return account

    def get_account(self, account_id: str) -> AccountEntry | None:
        return self._accounts.get(account_id)

    # ── Ledger entries ──────────────────────────────────────────────────

    def record_fill(
        self,
        account_id: str,
        order_id: str,
        fill_id: str,
        quantity: Decimal,
        price: Decimal,
        commission: Decimal = Decimal("0"),
        realized_pnl: Decimal = Decimal("0"),
        side: str = "buy",
        futures: bool = False,
    ) -> list[LedgerEntry]:
        """Record a fill and update the account balance.

        The fill creates up to three entries that together preserve the
        accounting invariant ``current_balance + unrealized_pnl = equity``:

        1. **Notional entry** (unless ``futures``): ``-price * quantity``
           for BUY (cash decreases by the asset value) or ``+price *
           quantity`` for SELL (cash increases).  This models the cash
           side of an equity trade.  For FUTURES the notional is NOT a
           cash flow (margin is separate; only P&L and commission move
           cash), so the entry is skipped and the balance moves by
           ``realized_pnl - commission`` only.
        2. **P&L entry** (if ``realized_pnl != 0``): records realized
           profit/loss from closing (part of) a position.
        3. **Commission entry** (if ``commission > 0``): always a debit.

        Returns the list of entries written.
        """
        account = self._accounts.get(account_id)
        if account is None:
            raise ValueError(f"Account {account_id} not found")

        # Calculate net cash impact:
        # notional + realized_pnl - commission  (equities)
        # realized_pnl - commission             (futures)
        if futures:
            notional_amount = Decimal("0")
        else:
            notional_amount = -(price * quantity) if side == "buy" else (price * quantity)
        total_impact = notional_amount + realized_pnl - commission

        written: list[LedgerEntry] = []

        # 1. Notional entry (equities only — futures have no notional cash flow)
        if not futures:
            notional_entry = LedgerEntry(
                account_id=account_id,
                order_id=order_id,
                fill_id=fill_id,
                amount=notional_amount,
                entry_type="notional",
                description=f"Notional {side}: {quantity} @ {price}",
            )
            self._entries.append(notional_entry)
            written.append(notional_entry)

        # 2. P&L entry (only if non-zero)
        if realized_pnl != 0:
            pnl_entry = LedgerEntry(
                account_id=account_id,
                order_id=order_id,
                fill_id=fill_id,
                amount=realized_pnl,
                entry_type="trade",
                description=f"Fill P&L: {quantity} @ {price}",
            )
            self._entries.append(pnl_entry)
            written.append(pnl_entry)

        # 3. Commission entry (only if positive)
        if commission > 0:
            comm_entry = LedgerEntry(
                account_id=account_id,
                order_id=order_id,
                fill_id=fill_id,
                amount=-commission,
                entry_type="commission",
                description=f"Commission: {commission}",
            )
            self._entries.append(comm_entry)
            written.append(comm_entry)

        # Update balance (immutable update via dataclass replace)
        new_balance = account.current_balance + total_impact
        if new_balance < 0:
            raise ValueError(
                f"Insufficient balance: {account.current_balance} + {total_impact} = {new_balance}"
            )
        self._accounts[account_id] = AccountEntry(
            **{**account.__dict__, "current_balance": new_balance, "version": account.version + 1}
        )

        return written

    def get_balance(self, account_id: str) -> Decimal:
        account = self._accounts.get(account_id)
        if account is None:
            raise ValueError(f"Account {account_id} not found")
        return account.current_balance

    def get_entries(self, account_id: str) -> list[LedgerEntry]:
        return [e for e in self._entries if e.account_id == account_id]

    def get_all_entries(self) -> list[LedgerEntry]:
        return list(self._entries)


@dataclass(frozen=True)
class Order:
    """Immutable replay order record."""

    order_id: str = field(default_factory=lambda: str(uuid4()))
    account_id: str = ""
    client_order_id: str = ""
    broker_order_id: str | None = None

    instrument_id: str = ""
    side: str = "buy"
    order_type: str = "market"
    quantity: Decimal = Decimal("0")
    price: Decimal | None = None
    stop_price: Decimal | None = None
    time_in_force: str = "day"
    execution_algo: str | None = None

    status: str = "pending"
    filled_quantity: Decimal = Decimal("0")
    avg_fill_price: Decimal | None = None

    source: str = "api"
    strategy_id: str | None = None
    reject_reason: str | None = None
    error_message: str | None = None

    created_at: datetime = field(default_factory=_utcnow)
    updated_at: datetime = field(default_factory=_utcnow)
    version: int = 1


@dataclass(frozen=True)
class Fill:
    """A single fill against an order."""

    fill_id: str = field(default_factory=lambda: str(uuid4()))
    order_id: str = ""
    account_id: str = ""
    broker_fill_id: str | None = None

    quantity: Decimal = Decimal("0")
    price: Decimal = Decimal("0")
    commission: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")

    # Side of the fill: "buy" debits cash by price*qty,
    # "sell" credits cash by price*qty.  Defaults to "buy" for
    # backward compatibility with existing callers.
    side: str = "buy"

    fill_time: datetime = field(default_factory=_utcnow)
    idempotency_key: str | None = None


# ── Outbox event ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class OutboxEvent:
    """In-process order event recorded during a replay."""

    event_id: str = field(default_factory=lambda: str(uuid4()))
    aggregate_type: str = ""
    aggregate_id: str = ""
    event_type: str = ""
    event_version: int = 1
    payload: dict[str, Any] = field(default_factory=dict)
    status: str = "pending"
    created_at: datetime = field(default_factory=_utcnow)


class InMemoryOMS:
    """Track simulated orders, fills, and order events for one replay."""

    def __init__(self, ledger: InMemoryLedger | None = None, futures: bool = False) -> None:
        self._orders: dict[str, Order] = {}
        self._fills: dict[str, Fill] = {}
        self._broker_fill_index: dict[str, str] = {}
        self._outbox: list[OutboxEvent] = []
        self._idempotency: dict[str, str] = {}  # client_order_id → order_id
        self._ledger = ledger
        # Futures fills do not debit/credit the full notional — only P&L
        # and commission move cash (margin is separate). See
        # InMemoryLedger.record_fill(futures=True).
        self._futures = futures

    # ── Order lifecycle ─────────────────────────────────────────────

    def create_order(self, order: Order) -> Order:
        """Store a new order or return the one with the same client ID in this replay."""
        if order.client_order_id in self._idempotency:
            return self._orders[self._idempotency[order.client_order_id]]

        self._orders[order.order_id] = order
        self._idempotency[order.client_order_id] = order.order_id
        self._outbox.append(
            OutboxEvent(
                aggregate_type="order",
                aggregate_id=order.order_id,
                event_type="order.created",
                payload={"order_id": order.order_id, "status": order.status},
            )
        )
        return order

    def update_order(self, order: Order) -> Order:
        """Update an existing order (idempotent status transitions)."""
        if order.order_id not in self._orders:
            raise ValueError(f"Order {order.order_id} not found")

        existing = self._orders[order.order_id]
        # Prevent backward status transitions
        if order.status == "pending" and existing.status != "pending":
            raise ValueError(
                f"Cannot revert order {order.order_id} from {existing.status} to {order.status}"
            )

        self._orders[order.order_id] = order
        self._outbox.append(
            OutboxEvent(
                aggregate_type="order",
                aggregate_id=order.order_id,
                event_type=f"order.{order.status}",
                payload={"order_id": order.order_id, "status": order.status},
            )
        )
        return order

    def get_order(self, order_id: str) -> Order | None:
        return self._orders.get(order_id)

    def get_orders_by_account(self, account_id: str) -> list[Order]:
        return [o for o in self._orders.values() if o.account_id == account_id]

    # ── Fill management ─────────────────────────────────────────────

    def record_fill(self, fill: Fill) -> Fill:
        """Record a fill and update the linked order.

        Duplicate detection via ``broker_fill_id``.

        Computes ``avg_fill_price`` as a volume-weighted average across
        all fills received so far for this order (NOT just the latest
        fill price).  Also enforces a cumulative overfill guard: raises
        ValueError if accepting this fill would push cumulative
        ``filled_quantity`` above ``order.quantity``.
        """
        if fill.broker_fill_id:
            dup_key = f"{fill.order_id}:{fill.broker_fill_id}"
            existing_fill_id = self._broker_fill_index.get(dup_key)
            if existing_fill_id is not None:
                return self._fills[existing_fill_id]

        self._fills[fill.fill_id] = fill
        if fill.broker_fill_id:
            self._broker_fill_index[f"{fill.order_id}:{fill.broker_fill_id}"] = fill.fill_id

        # Update the order's filled quantity + VWAP
        order = self._orders.get(fill.order_id)
        if order:
            new_filled = order.filled_quantity + fill.quantity
            # Overfill guard: cumulative fills must not exceed order quantity
            if new_filled > order.quantity:
                raise ValueError(
                    f"Cumulative fill quantity {new_filled} would exceed "
                    f"order {order.order_id} quantity {order.quantity}"
                )

            # VWAP across all fills so far for this order, weighted by quantity
            order_fills = self.get_fills(fill.order_id)
            total_qty = sum((f.quantity for f in order_fills), Decimal("0"))
            if total_qty > 0:
                vwap = sum((f.price * f.quantity for f in order_fills), Decimal("0")) / total_qty
            else:
                vwap = fill.price

            new_status = "filled" if new_filled >= order.quantity else "partially_filled"
            updated = Order(
                **{
                    **order.__dict__,
                    "filled_quantity": new_filled,
                    "avg_fill_price": vwap,
                    "status": new_status,
                    "version": order.version + 1,
                    "updated_at": fill.fill_time,
                }
            )
            self._orders[fill.order_id] = updated

            # Outbox
            self._outbox.append(
                OutboxEvent(
                    aggregate_type="order",
                    aggregate_id=order.order_id,
                    event_type="order.filled",
                    payload={
                        "order_id": order.order_id,
                        "fill_id": fill.fill_id,
                        "quantity": str(fill.quantity),
                        "price": str(fill.price),
                    },
                )
            )

            # Update ledger if attached
            if self._ledger and fill.account_id:
                self._ledger.record_fill(
                    account_id=fill.account_id,
                    order_id=fill.order_id,
                    fill_id=fill.fill_id,
                    quantity=fill.quantity,
                    price=fill.price,
                    commission=fill.commission,
                    realized_pnl=fill.realized_pnl,
                    side=fill.side,
                    futures=self._futures,
                )

        return fill

    def get_fills(self, order_id: str) -> list[Fill]:
        return [f for f in self._fills.values() if f.order_id == order_id]

    # ── Outbox ──────────────────────────────────────────────────────

    def pending_events(self) -> list[OutboxEvent]:
        return [e for e in self._outbox if e.status == "pending"]

    def mark_published(self, event_id: str) -> None:
        for evt in self._outbox:
            if evt.event_id == event_id:
                self._outbox.remove(evt)
                self._outbox.append(OutboxEvent(**{**evt.__dict__, "status": "published"}))
                break

    # ── Snapshot ─────────────────────────────────────────

    def account_snapshot(self, account_id: str) -> dict[str, Any]:
        """Return a snapshot of all orders and fills for an account."""
        orders = self.get_orders_by_account(account_id)
        fills = [f for o in orders for f in self.get_fills(o.order_id)]
        return {
            "account_id": account_id,
            "orders": [o.__dict__ for o in orders],
            "fills": [f.__dict__ for f in fills],
            "snapshot_time": _utcnow().isoformat(),
        }
