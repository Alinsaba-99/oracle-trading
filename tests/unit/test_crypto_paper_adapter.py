"""Tests for the simulated crypto perpetual paper book.

The book is deliberately boring: Decimal accounting, an injected quote source and
no exchange client.  What these tests protect is that a paper session which
restarts cannot forget a stop, and that a retry cannot double a position.
"""

from __future__ import annotations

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
    ReconciliationBlockedError,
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
