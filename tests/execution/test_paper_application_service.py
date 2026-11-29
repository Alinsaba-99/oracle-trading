"""Tests for the shared fail-closed paper execution application service."""

from __future__ import annotations

from decimal import Decimal

import pytest

from core.domain.mode import OracleMode
from execution.application_service import PaperExecutionApplicationService
from execution.brokers.config import BrokerConfig
from execution.brokers.paper import PaperBroker
from execution.order_manager.types import OrderRequest
from execution.order_risk import PaperOrderRiskAdapter


def _service() -> tuple[PaperExecutionApplicationService, PaperOrderRiskAdapter]:
    risk = PaperOrderRiskAdapter(reference_equity=Decimal("100000"))
    broker = PaperBroker(
        BrokerConfig(
            paper_spread_bps=0, paper_slippage_bps=0, paper_partial_fill_prob=0, paper_latency_ms=0
        )
    )
    return PaperExecutionApplicationService(broker, risk), risk


@pytest.mark.asyncio
async def test_service_routes_order_through_risk_oms_and_paper_broker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORACLE_MODE", OracleMode.RESEARCH.value)
    service, risk = _service()
    try:
        receipt = await service.submit(
            OrderRequest(
                request_id="paper-accept-1", instrument_id="SPY", side="buy", quantity=Decimal("10")
            ),
            reference_prices={"SPY": Decimal("100")},
            positions={},
        )
        assert receipt.order.status == "submitted"
        assert receipt.order.broker_order_id.startswith("paper_")
        assert len(receipt.fills) == 1
        assert receipt.fills[0].quantity == Decimal("10")
        assert service.order_manager.get_order(receipt.order.order_id) is not None
        assert risk.last_rejection is None
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_missing_reference_price_fails_closed_before_broker_submit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORACLE_MODE", OracleMode.RESEARCH.value)
    service, risk = _service()
    try:
        receipt = await service.submit(
            OrderRequest(
                request_id="paper-no-price", instrument_id="SPY", side="buy", quantity=Decimal("1")
            ),
            reference_prices={},
        )
        assert receipt.order.status == "rejected"
        assert "reference price" in (risk.last_rejection or "")
        assert receipt.fills == ()
        assert await service.broker.get_fills() == []
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_notional_cap_blocks_order_before_broker_submit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORACLE_MODE", OracleMode.RESEARCH.value)
    service, risk = _service()
    try:
        receipt = await service.submit(
            OrderRequest(
                request_id="paper-over-cap",
                instrument_id="SPY",
                side="buy",
                quantity=Decimal("101"),
            ),
            reference_prices={"SPY": Decimal("100")},
        )
        assert receipt.order.status == "rejected"
        assert "Order notional exceeds" in (risk.last_rejection or "")
        assert await service.broker.get_fills() == []
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_sell_cannot_open_short_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORACLE_MODE", OracleMode.RESEARCH.value)
    service, risk = _service()
    try:
        receipt = await service.submit(
            OrderRequest(
                request_id="paper-short", instrument_id="SPY", side="sell", quantity=Decimal("1")
            ),
            reference_prices={"SPY": Decimal("100")},
            positions={},
        )
        assert receipt.order.status == "rejected"
        assert "short position" in (risk.last_rejection or "")
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_sell_can_reduce_but_not_exceed_current_long_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORACLE_MODE", OracleMode.RESEARCH.value)
    service, risk = _service()
    try:
        receipt = await service.submit(
            OrderRequest(
                request_id="paper-reduce", instrument_id="SPY", side="sell", quantity=Decimal("2")
            ),
            reference_prices={"SPY": Decimal("100")},
            positions={"SPY": Decimal("3")},
        )
        assert receipt.order.status == "submitted"
        assert len(receipt.fills) == 1

        receipt_short = await service.submit(
            OrderRequest(
                request_id="paper-reduce-too-far",
                instrument_id="SPY",
                side="sell",
                quantity=Decimal("2"),
            ),
            reference_prices={"SPY": Decimal("100")},
            positions={"SPY": Decimal("1")},
        )
        assert receipt_short.order.status == "rejected"
        assert "short position" in (risk.last_rejection or "")
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_operational_paper_mode_blocks_in_memory_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORACLE_MODE", OracleMode.PAPER.value)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("ORACLE_POSTGRES__DSN", raising=False)
    service, _ = _service()
    with pytest.raises(RuntimeError, match="durable PostgreSQL OMS/ledger integration"):
        await service.submit(
            OrderRequest(
                request_id="paper-operational-blocked",
                instrument_id="SPY",
                side="buy",
                quantity=Decimal("1"),
            ),
            reference_prices={"SPY": Decimal("100")},
        )
    assert not service._started
