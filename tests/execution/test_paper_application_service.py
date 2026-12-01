"""Tests for the shared fail-closed paper execution application service."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from core.domain.mode import OracleMode
from core.paper_execution_repository import PaperExecutionRepository, PaperStateError
from execution.application_service import PaperExecutionApplicationService, open_paper_repository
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


@pytest.mark.asyncio
async def test_writer_requires_its_own_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORACLE_MODE", OracleMode.PAPER.value)
    monkeypatch.setenv("ORACLE_PAPER_API_KEY", "fixture-execution-key")
    monkeypatch.setenv("ORACLE_PAPER_ACCOUNT_ID", "fixture-paper-account")
    monkeypatch.setenv("ORACLE_PAPER_READ_DSN", "postgresql://reader.invalid/paper")
    monkeypatch.setenv("ORACLE_INTEL_SHADOW_DSN", "postgresql://shadow.invalid/intel")
    connect = AsyncMock()
    monkeypatch.setattr(PaperExecutionRepository, "create", connect)

    with pytest.raises(PaperStateError, match="ORACLE_PAPER_POSTGRES_DSN"):
        async with open_paper_repository(readonly=False):
            pytest.fail("Opened a repository without a writer DSN")

    connect.assert_not_awaited()


@pytest.mark.asyncio
async def test_writer_uses_only_its_explicit_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORACLE_MODE", OracleMode.PAPER.value)
    monkeypatch.setenv("ORACLE_PAPER_API_KEY", "fixture-execution-key")
    monkeypatch.setenv("ORACLE_PAPER_ACCOUNT_ID", "fixture-paper-account")
    monkeypatch.setenv("ORACLE_PAPER_POSTGRES_DSN", " postgresql://writer.invalid/paper ")
    monkeypatch.setenv("ORACLE_PAPER_READ_DSN", "postgresql://reader.invalid/paper")
    repository = AsyncMock()
    connect = AsyncMock(return_value=repository)
    monkeypatch.setattr(PaperExecutionRepository, "create", connect)

    async with open_paper_repository(readonly=False) as opened:
        assert opened is repository

    connect.assert_awaited_once_with(
        dsn="postgresql://writer.invalid/paper", account_id="fixture-paper-account", readonly=False
    )
    repository.close.assert_awaited_once_with()
