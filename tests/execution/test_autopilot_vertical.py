"""Explicit PAPER requests still reach only a simulated broker through risk and OMS."""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from application.contracts import (
    ExecutionPreference,
    IntentAction,
    OrderStyle,
    TradeIntent,
    TradingMode,
)
from execution.order_manager.intent_bridge import TradeIntentBridge
from execution.order_manager.manager import OrderManager
from policy.prop_firm.governor import PropFirmRiskGovernor
from policy.prop_firm.order_risk import InstrumentRiskInput, PropFirmOrderRiskAdapter
from policy.prop_firm.profile import ContractCap, FirmProgramProfile, SupportMode


def _profile() -> FirmProgramProfile:
    return FirmProgramProfile(
        firm="TEST",
        program="Paper Autopilot",
        stage="evaluation",
        platform="paper",
        account_size=100_000,
        rule_version="test-v1",
        effective_from="2026-01-01",
        source_url="https://example.invalid/rules",
        source_checked_at="2026-01-01T00:00:00Z",
        support_mode=SupportMode.AUTO_SUPPORTED,
        profit_target_pct=0.1,
        max_daily_loss_pct=0.03,
        max_overall_loss_pct=0.06,
        contract_cap=ContractCap(3),
    )


def _intent(qty: int) -> TradeIntent:
    return TradeIntent(
        intent_id="test-intent",
        decision_id="fixture",
        instrument_id="MES",
        action=IntentAction.INCREASE,
        side="buy",
        quantity=qty,
        rationale="fixture, not Desk",
        execution=ExecutionPreference(
            order_style=OrderStyle.LIMIT, limit_price=5500, stop_price=5490
        ),
    )


@pytest.mark.asyncio
async def test_explicit_paper_intent_reaches_simulator_only_through_risk_and_oms() -> None:
    request = TradeIntentBridge().to_order_request(_intent(1), TradingMode.PAPER)
    assert request is not None

    risk = PropFirmOrderRiskAdapter(
        PropFirmRiskGovernor(_profile(), 100_000),
        {"MES": InstrumentRiskInput(Decimal("5500"), Decimal("5"))},
    )
    broker = MagicMock()
    broker.submit_order = AsyncMock(return_value="paper-order-1")
    manager = OrderManager(broker=broker, risk_manager=risk)

    result = await manager.submit(request)

    assert result.status == "submitted"
    assert result.broker_order_id == "paper-order-1"
    broker.submit_order.assert_awaited_once()


@pytest.mark.asyncio
async def test_risk_rejection_prevents_broker_side_effect() -> None:
    request = TradeIntentBridge().to_order_request(_intent(4), TradingMode.PAPER)
    assert request is not None
    risk = PropFirmOrderRiskAdapter(
        PropFirmRiskGovernor(_profile(), 100_000),
        {"MES": InstrumentRiskInput(Decimal("5500"), Decimal("5"))},
    )
    broker = MagicMock()
    broker.submit_order = AsyncMock(return_value="must-not-run")

    result = await OrderManager(broker=broker, risk_manager=risk).submit(request)

    assert result.status == "rejected"
    broker.submit_order.assert_not_awaited()
