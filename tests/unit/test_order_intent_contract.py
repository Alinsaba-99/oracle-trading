"""Focused tests for the canonical paper-order contract."""

from decimal import Decimal

from application.contracts import OrderIntent
from execution.paper_orchestrator import OrderIntent as LegacyOrderIntent


def test_execution_reexports_canonical_order_intent() -> None:
    assert LegacyOrderIntent is OrderIntent


def test_order_intent_preserves_strategy_metadata() -> None:
    intent = OrderIntent(
        instrument_id="AAPL",
        side="buy",
        quantity=Decimal("2"),
        backtest_price=Decimal("100"),
        strategy="lane_b_composite",
        meta={"reason": "entry_or_topup"},
    )
    assert intent.instrument_id == "AAPL"
    assert intent.meta["reason"] == "entry_or_topup"
