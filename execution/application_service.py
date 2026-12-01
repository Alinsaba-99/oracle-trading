"""Shared risk → simulated broker → persistence boundary for paper orders."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal

from core.config.storage import PostgresDsn, find_dsn
from core.domain.guard import ModeGuardError, check_credential_isolation, current_mode, guard
from core.domain.mode import OracleMode
from core.paper_execution_repository import (
    PaperAccountState,
    PaperCashLimitError,
    PaperExecutionRepository,
    PaperRecordedExecution,
    PaperStateError,
)
from execution.brokers.config import BrokerConfig
from execution.brokers.paper import PaperBroker
from execution.brokers.types import BrokerFill
from execution.order_manager.manager import OrderManager
from execution.order_manager.types import OrderRequest, OrderResult
from execution.order_risk import PaperOrderRiskAdapter

PAPER_CASH_SYMBOLS = frozenset({"SPY", "QQQ", "AAPL", "MSFT"})


def require_paper_mode() -> None:
    """Explicit mode and cross-mode credential checks for paper operations."""
    guard(OracleMode.PAPER)
    if check_credential_isolation():
        raise ModeGuardError("Higher-authority credentials are forbidden in PAPER")


@asynccontextmanager
async def open_paper_repository(
    *, readonly: bool = True
) -> AsyncIterator[PaperExecutionRepository]:
    """Open the explicitly configured paper execution account."""
    require_paper_mode()
    dsn = find_dsn(PostgresDsn.PAPER_WRITER)
    account_id = os.environ.get("ORACLE_PAPER_ACCOUNT_ID", "").strip()
    if not dsn or not account_id:
        raise PaperStateError(f"Set {PostgresDsn.PAPER_WRITER} and ORACLE_PAPER_ACCOUNT_ID")
    repository = await PaperExecutionRepository.create(
        dsn=dsn, account_id=account_id, readonly=readonly
    )
    try:
        yield repository
    finally:
        await repository.close()


@dataclass(frozen=True)
class ExecutionReceipt:
    order: OrderResult
    fills: tuple[BrokerFill, ...] = ()
    replayed: bool = False


def _reject(request: OrderRequest, reason: str) -> ExecutionReceipt:
    return ExecutionReceipt(
        OrderResult(request_id=request.request_id, order_id="", status="rejected", error=reason)
    )


def _restore_receipt(
    request_id: str, saved: PaperRecordedExecution, *, replayed: bool
) -> ExecutionReceipt:
    return ExecutionReceipt(
        OrderResult(
            request_id=request_id,
            order_id=str(saved.order_id),
            broker_order_id=saved.fill.broker_order_id,
            status="filled",
            submitted_at=saved.fill.filled_at,
        ),
        (saved.fill,),
        replayed=replayed,
    )


class PaperExecutionApplicationService:
    """Cash equity market orders; persistent only with a PAPER PostgreSQL repository."""

    def __init__(
        self,
        broker: PaperBroker,
        risk: PaperOrderRiskAdapter | None = None,
        *,
        repository: PaperExecutionRepository | None = None,
    ) -> None:
        if repository is None and risk is None:
            raise ValueError("The ephemeral simulator requires a paper risk adapter")
        self.broker = broker
        self.risk = risk
        self.order_manager = OrderManager(broker, risk_manager=risk) if risk is not None else None
        self._repository = repository
        self._lock = asyncio.Lock()
        self._started = False

    def _check_mode(self) -> None:
        if self._repository is not None:
            require_paper_mode()
            return
        mode = current_mode()
        if mode not in {OracleMode.RESEARCH, OracleMode.REPLAY}:
            raise PaperStateError("Order entry requires durable PostgreSQL OMS/ledger integration")
        guard(mode)

    @property
    def durable(self) -> bool:
        return self._repository is not None

    async def start(self) -> None:
        self._check_mode()
        if not self._started:
            if self._repository is None:
                await self.broker.connect()
            else:
                await self._repository.recover()
            self._started = True

    async def close(self) -> None:
        if self._started and self._repository is None:
            await self.broker.disconnect()
        self._started = False

    async def paper_state(self) -> PaperAccountState:
        self._check_mode()
        if self._repository is None:
            raise PaperStateError("Paper account state is PostgreSQL-only")
        return await self._repository.recover()

    async def submit(
        self,
        request: OrderRequest,
        *,
        reference_prices: dict[str, Decimal],
        positions: dict[str, Decimal] | None = None,
    ) -> ExecutionReceipt:
        """Submit or replay; a key reused for a different request raises PaperOrderConflictError."""
        async with self._lock:
            await self.start()
            if self._repository is not None:
                return await self._submit_durable(request, reference_prices)
            assert self.risk is not None and self.order_manager is not None
            self.risk.update_context(prices=reference_prices, positions=positions or {})
            receipt = await self._simulate(
                request, reference_prices, self.broker, self.order_manager
            )
            if receipt.order.status == "rejected" and self.risk.last_rejection:
                return _reject(request, self.risk.last_rejection)
            return receipt

    async def _submit_durable(
        self, request: OrderRequest, prices: dict[str, Decimal]
    ) -> ExecutionReceipt:
        assert self._repository is not None
        if (
            request.instrument_id not in PAPER_CASH_SYMBOLS
            or request.side not in {"buy", "sell"}
            or request.order_type != "market"
            or request.price is not None
            or request.stop_price is not None
            or request.time_in_force != "day"
            or request.execution_algo is not None
            or request.algo_config
            or request.source not in {"cli", "paper_strategy"}
            or not request.request_id.strip()
            or len(request.request_id) > 128
            or not request.quantity.is_finite()
            or not 0 < request.quantity < Decimal("1000000000000")
        ):
            return _reject(
                request, "Only identified, supported USD cash market orders are accepted"
            )
        fingerprint = hashlib.sha256(
            json.dumps(
                [
                    request.instrument_id,
                    request.side,
                    str(request.quantity.normalize()),
                    request.strategy_id,
                    request.source,
                ],
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        try:
            async with self._repository.account_transaction() as tx:
                previous = await tx.find(request.request_id, fingerprint)
                if previous is not None:
                    return _restore_receipt(request.request_id, previous, replayed=True)
                price = prices.get(request.instrument_id)
                if (
                    price is None
                    or not price.is_finite()
                    or not 0 < price < Decimal("1000000000000")
                ):
                    return _reject(request, "A finite, positive simulated market price is required")
                state = await tx.state()
                risk = PaperOrderRiskAdapter(reference_equity=state.initial_cash)
                risk.update_context(prices=prices, positions=state.positions)

                # Stateless simulation: rollback cannot leave broker-side effects.
                broker = PaperBroker(BrokerConfig(paper_spread_bps=10, paper_slippage_bps=0))
                manager = OrderManager(broker, risk_manager=risk)
                receipt = await self._simulate(request, prices, broker, manager)
                if receipt.order.status != "submitted":
                    return _reject(
                        request, risk.last_rejection or "Paper simulator denied the request"
                    )
                if len(receipt.fills) != 1 or receipt.fills[0].quantity != request.quantity:
                    raise PaperStateError("Paper v1 must produce exactly one full fill")
                fill = receipt.fills[0]
                risk_prices = dict(prices)
                risk_prices[request.instrument_id] = (
                    max(price, fill.price) if request.side == "buy" else min(price, fill.price)
                )
                risk.update_context(prices=risk_prices, positions=state.positions)
                if not await risk.check_order(request):
                    return _reject(request, risk.last_rejection or "Fill exceeds paper risk limits")
                saved = await tx.record(
                    client_order_id=request.request_id,
                    request_hash=fingerprint,
                    instrument_id=request.instrument_id,
                    side=request.side,
                    strategy_id=request.strategy_id,
                    source="cli" if request.source == "cli" else "system",
                    fill=fill,
                )
                return _restore_receipt(request.request_id, saved, replayed=False)
        except PaperCashLimitError as exc:
            return _reject(request, str(exc))

    @staticmethod
    async def _simulate(
        request: OrderRequest,
        prices: dict[str, Decimal],
        broker: PaperBroker,
        manager: OrderManager,
    ) -> ExecutionReceipt:
        price = prices.get(request.instrument_id)
        if price is not None and price.is_finite() and price > 0:
            await broker.on_price_update(price)
        result = await manager.submit(request)
        if result.status != "submitted" or not result.broker_order_id:
            return ExecutionReceipt(result)
        await manager.reconcile()
        fills = tuple(
            fill
            for fill in await broker.get_fills()
            if fill.broker_order_id == result.broker_order_id
        )
        tracked = manager.get_order(result.order_id)
        if tracked is None or tracked.filled_quantity != sum(
            (fill.quantity for fill in fills), start=Decimal(0)
        ):
            raise PaperStateError("Simulated broker fills do not reconcile with the order manager")
        return ExecutionReceipt(result, fills)

    async def submit_intent(
        self,
        *,
        intent_id: str,
        instrument_id: str,
        side: str,
        quantity: Decimal,
        reference_price: Decimal,
        positions: dict[str, Decimal] | None = None,
        order_type: str = "market",
        limit_price: Decimal | None = None,
        stop_price: Decimal | None = None,
        strategy_id: str = "",
    ) -> ExecutionReceipt:
        request = OrderRequest(
            request_id=intent_id,
            instrument_id=instrument_id,
            side=side,
            quantity=quantity,
            order_type=order_type,
            price=limit_price,
            stop_price=stop_price,
            source="paper_strategy",
            strategy_id=strategy_id,
        )
        return await self.submit(
            request, reference_prices={instrument_id: reference_price}, positions=positions
        )
