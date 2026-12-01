"""Tests for the simulated crypto perpetual paper book.

The book is deliberately boring: Decimal accounting, an injected quote source and
no exchange client.  What these tests protect is that a paper session which
restarts cannot forget a stop, and that a retry cannot double a position.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from execution.crypto_paper_adapter import (
    CryptoPaperAdapter,
    FeeSchedule,
    NoopStrategy,
    PaperError,
    PaperQuotes,
    Position,
    ReconciliationBlockedError,
    Side,
)


class DictStore:
    """A stand-in for the CLI's file-backed store."""

    def __init__(self) -> None:
        self.saved: Mapping[str, object] | None = None

    def load(self) -> Mapping[str, object] | None:
        return self.saved

    def save(self, state: Mapping[str, object]) -> None:
        self.saved = state


def _book(*, btc: str = "100", eth: str = "10", equity: str = "1000") -> CryptoPaperAdapter:
    quotes = PaperQuotes(
        marks={"BTCUSDT": Decimal(btc), "ETHUSDT": Decimal(eth)},
        fundings={"BTCUSDT": Decimal("0.0001"), "ETHUSDT": Decimal("0.0003")},
    )
    return CryptoPaperAdapter(
        quotes=quotes,
        equity=Decimal(equity),
        fees=FeeSchedule(),
        max_gross=Decimal("2"),
        max_net=Decimal("1"),
    )


def test_market_neutral_book_opens_long_and_short() -> None:
    book = _book()
    long_leg = book.submit(
        client_order_id="L1", symbol="BTCUSDT", quantity=Decimal("5"), side="buy", style="taker"
    )
    short_leg = book.submit(
        client_order_id="S1", symbol="ETHUSDT", quantity=Decimal("50"), side="sell", style="maker"
    )

    assert long_leg.cost == Decimal("500") * Decimal("6") / Decimal("10000")
    assert short_leg.cost == Decimal("500") * Decimal("1.5") / Decimal("10000")
    assert book.gross() == Decimal("1000")
    assert book.net() == Decimal("0")
    assert book.positions["ETHUSDT"].quantity == Decimal("-50")


def test_funding_is_paid_by_the_long_and_received_by_the_short() -> None:
    long_book = _book(equity="10000")
    long_book.submit(client_order_id="L", symbol="BTCUSDT", quantity=Decimal("1"), side="buy")
    before = long_book.equity

    paid = long_book.apply_funding(
        rates={"BTCUSDT": Decimal("0.001")}, at=datetime(2025, 1, 1, tzinfo=UTC)
    )

    assert paid == Decimal("0.1")
    assert long_book.equity < before

    short_book = _book(equity="10000")
    short_book.submit(client_order_id="S", symbol="BTCUSDT", quantity=Decimal("1"), side="sell")
    before_short = short_book.equity
    received = short_book.apply_funding(
        rates={"BTCUSDT": Decimal("0.001")}, at=datetime(2025, 1, 1, tzinfo=UTC)
    )

    assert received == Decimal("-0.1")
    assert short_book.equity > before_short


def test_leverage_and_net_caps_are_hard() -> None:
    book = _book()
    with pytest.raises(PaperError, match="cap"):
        book.submit(client_order_id="X", symbol="BTCUSDT", quantity=Decimal("21"), side="buy")

    with pytest.raises(PaperError, match="cap"):
        book.submit(client_order_id="N", symbol="BTCUSDT", quantity=Decimal("11"), side="buy")


def test_drawdown_stop_halts_the_book_and_survives_a_restart() -> None:
    store = DictStore()
    book = _book()
    book.store = store
    book.submit(client_order_id="L", symbol="BTCUSDT", quantity=Decimal("9"), side="buy")
    book.quotes = PaperQuotes(marks={"BTCUSDT": Decimal("80"), "ETHUSDT": Decimal("10")})
    book.refresh()

    assert book.halted == "drawdown limit breached"
    with pytest.raises(ReconciliationBlockedError):
        book.submit(client_order_id="L2", symbol="BTCUSDT", quantity=Decimal("1"), side="buy")

    book.persist()
    restarted = CryptoPaperAdapter(quotes=book.quotes, equity=Decimal("1000"), store=store)
    restarted.restore()

    assert restarted.halted == book.halted
    assert restarted.positions["BTCUSDT"].quantity == Decimal("9")
    with pytest.raises(ReconciliationBlockedError):
        restarted.submit(client_order_id="L3", symbol="BTCUSDT", quantity=Decimal("1"), side="buy")


def test_a_retry_never_doubles_the_position() -> None:
    book = _book()
    first = book.submit(client_order_id="abc", symbol="BTCUSDT", quantity=Decimal("1"), side="buy")
    again = book.submit(client_order_id="abc", symbol="BTCUSDT", quantity=Decimal("1"), side="buy")

    assert again is first
    assert len(book.fills) == 1
    assert book.positions["BTCUSDT"].quantity == Decimal("1")
    assert len(book.ledger) == 1


def test_dirty_reconciliation_blocks_new_orders() -> None:
    book = _book()
    book.submit(client_order_id="L", symbol="BTCUSDT", quantity=Decimal("1"), side="buy")

    with pytest.raises(ReconciliationBlockedError):
        book.reconcile(expected={"BTCUSDT": Decimal("2")})

    assert book.halted == "dirty reconciliation"
    with pytest.raises(ReconciliationBlockedError):
        book.submit(client_order_id="L2", symbol="BTCUSDT", quantity=Decimal("1"), side="buy")


def test_unlinked_book_emits_nothing() -> None:
    book = _book()

    assert isinstance(book.strategy, NoopStrategy)
    assert book.strategy.qualified is False
    assert book.allowed_targets() == {}
    assert book.fills == {}
    assert book.ledger == []


def test_paper_vs_backtest_slippage_is_recorded_continuously() -> None:
    book = _book()

    bps = book.record_slippage(expected_price=Decimal("100"), filled_price=Decimal("101"))

    assert bps == Decimal("100")
    assert book.slippage_samples == [Decimal("100")]
    assert book.mean_slippage_bps() == Decimal("100")
    with pytest.raises(PaperError):
        book.record_slippage(expected_price=Decimal("0"), filled_price=Decimal("1"))


def test_closing_realises_pnl_and_leaves_no_ghost_position() -> None:
    book = _book()
    book.submit(
        client_order_id="L", symbol="BTCUSDT", quantity=Decimal("2"), side="buy", style="maker"
    )
    book.quotes = PaperQuotes(marks={"BTCUSDT": Decimal("120"), "ETHUSDT": Decimal("10")})
    cash_before = book.cash

    book.submit(
        client_order_id="C", symbol="BTCUSDT", quantity=Decimal("2"), side="sell", style="maker"
    )

    assert "BTCUSDT" not in book.positions
    assert book.cash > cash_before + Decimal("39")
    assert book.equity == book.cash
    assert book.net() == Decimal(0)


@pytest.mark.parametrize(
    ("entry_side", "reverse_side", "mark", "residual", "later"),
    [("buy", "sell", "110", "-3", "105"), ("sell", "buy", "90", "3", "95")],
)
def test_reversal_realises_closed_size_and_resets_entry(
    entry_side: Side, reverse_side: Side, mark: str, residual: str, later: str
) -> None:
    book = _book()
    first = book.submit(
        client_order_id="first", symbol="BTCUSDT", quantity=Decimal("2"), side=entry_side
    )
    book.quotes = PaperQuotes(marks={"BTCUSDT": Decimal(mark)})
    reverse = book.submit(
        client_order_id="reverse", symbol="BTCUSDT", quantity=Decimal("5"), side=reverse_side
    )
    assert book.positions["BTCUSDT"] == Position(Decimal(residual), Decimal(mark))
    assert book.cash + first.cost + reverse.cost - Decimal("1000") == Decimal("20")
    assert book.unrealised() == 0
    book.quotes = PaperQuotes(marks={"BTCUSDT": Decimal(later)})
    assert book.unrealised() == Decimal("15")


@pytest.mark.parametrize(
    ("mark", "remaining", "passes"), [("110", "9.95", False), ("90", "9.95", True)]
)
def test_closes_use_post_fill_equity_at_the_leverage_cap(
    mark: str, remaining: str, passes: bool
) -> None:
    book = _book()
    book.fees = FeeSchedule(taker_bps=Decimal(0), slippage_bps=Decimal(0))
    book.submit(client_order_id="long", symbol="BTCUSDT", quantity=Decimal(10), side="buy")
    close_price = Decimal(mark)
    book.quotes = PaperQuotes(marks={"BTCUSDT": close_price})
    equity = book.equity
    partial = Decimal(10) - Decimal(remaining)
    book.max_net = Decimal("0.99502")
    if not passes:
        # Add fee drag at the cap. Even the small profitable partial close must be rejected.
        book.fees = FeeSchedule(taker_bps=Decimal(100), slippage_bps=Decimal(0))
        snapshot = book.state()
        with pytest.raises(PaperError, match="cap"):
            book.submit(client_order_id="partial", symbol="BTCUSDT", quantity=partial, side="sell")
        assert book.state() == snapshot
    else:
        book.submit(client_order_id="partial", symbol="BTCUSDT", quantity=partial, side="sell")
        assert book.equity == equity
        assert book.net() <= book.max_net * book.equity
    size = book.positions["BTCUSDT"].quantity
    final = book.submit(client_order_id="close", symbol="BTCUSDT", quantity=size, side="sell")
    assert book.equity == equity - final.cost
    assert book.positions == {}


def test_persisted_fill_retry_returns_original_without_mutations() -> None:
    book = _book()
    store = DictStore()
    book.store = store
    first = book.submit(client_order_id="z", symbol="BTCUSDT", quantity=Decimal("1"), side="buy")
    book.submit(client_order_id="a", symbol="ETHUSDT", quantity=Decimal("3"), side="sell")
    book.persist()
    store.saved = json.loads(json.dumps(store.saved))
    assert store.saved is not None
    assert [row[0] for row in store.saved["fills"]] == ["a", "z"]
    restarted = CryptoPaperAdapter(quotes=PaperQuotes(), equity=Decimal(1), store=store)
    restarted.restore()
    before = restarted.state()
    retry = restarted.submit(
        client_order_id="z", symbol="BTCUSDT", quantity=Decimal("2"), side="sell"
    )
    assert retry == first
    assert restarted.state() == before == book.state()
    assert restarted.ledger == []
