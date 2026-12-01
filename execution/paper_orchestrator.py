"""Step 4 Opzione C — Paper trading orchestrator.

Bridges backtest signal functions to the PaperBroker. For each signal
emitted by a strategy, submits a paper order at the current market price
and records the slippage vs the backtest's assumed entry price.

MVP scope (this file):
  - PaperOrchestrator class
  - SlippageLedger (JSONL persister)
  - OrderIntent dataclass (signal function output)

Out of MVP scope (next iterations):
  - Live price feed (yfinance delayed 15min / IBKR Gateway delayed)
  - Lane B / Lane D signal adapters
  - systemd timer / cron
  - Real-time loop (this MVP is single-shot run_once)

Usage:
  from execution.paper_orchestrator import PaperOrchestrator, OrderIntent
  from execution.brokers.paper import PaperBroker

  broker = PaperBroker()
  orch = PaperOrchestrator(broker, ledger_path=Path("data/lake/paper_ledger/today.jsonl"))
  intents = [OrderIntent(instrument_id="SPY", side="buy", quantity=Decimal("10"),
                         backtest_price=Decimal("450.00"))]
  await orch.run_once(intents, market_prices={"SPY": Decimal("451.50")})
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from application.contracts import OrderIntent
from execution.application_service import PaperExecutionApplicationService
from execution.brokers.paper import PaperBroker
from execution.brokers.types import BrokerFill
from execution.order_manager.types import OrderRequest
from execution.order_risk import PaperOrderRiskAdapter

# Compatibility with the original module-level import.
__all__ = ["FillCallback", "OrderIntent", "PaperOrchestrator", "SlippageLedger", "SlippageRecord"]

#: Signature of the optional ``run_once`` callback. Receives the
#: originating intent, the broker fill, and the computed slippage in
#: bps. Used by the BL-730 runner to record fills into the durable
#: :class:`~execution.store.ExecutionStore` keyed by intent.
FillCallback = Callable[["OrderIntent", BrokerFill, int], None]


def _get_logger() -> logging.Logger:
    """Module-level logger; lazy import keeps stdlib only at module load."""
    return logging.getLogger("oracle.execution.paper_orchestrator")


@dataclass
class SlippageRecord:
    """One fill → one slippage record persisted to JSONL."""

    timestamp: str
    strategy: str
    instrument_id: str
    side: str
    quantity: Decimal
    backtest_price: Decimal
    paper_fill_price: Decimal
    slippage_bps: int  # signed: +100 = filled 1% worse than backtest assumed
    broker_order_id: str
    meta: dict[str, Any]

    def to_json(self) -> str:
        return json.dumps(
            {
                "timestamp": self.timestamp,
                "strategy": self.strategy,
                "instrument_id": self.instrument_id,
                "side": self.side,
                "quantity": str(self.quantity),
                "backtest_price": str(self.backtest_price),
                "paper_fill_price": str(self.paper_fill_price),
                "slippage_bps": self.slippage_bps,
                "broker_order_id": self.broker_order_id,
                "meta": self.meta,
            },
            default=str,
        )


class SlippageLedger:
    """Append-only JSONL ledger for slippage records."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: SlippageRecord) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(record.to_json() + "\n")

    def read_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        rows: list[dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rows.append(json.loads(line))
        return rows


class PaperOrchestrator:
    """Drives signal → paper order → fill → slippage ledger.

    The orchestrator is single-shot: callers invoke ``run_once`` with the
    list of order intents for the current evaluation step. The real-time
    loop (cron / systemd / sleep) is layered on top in a future iteration.
    """

    def __init__(
        self,
        broker: PaperBroker,
        ledger: SlippageLedger,
        *,
        execution_service: PaperExecutionApplicationService | None = None,
    ) -> None:
        self.broker = broker
        self.ledger = ledger
        # Legacy single-shot callers also use the shared risk→OMS→broker path.
        # The long-running runner injects its configured service explicitly.
        self.execution_service = execution_service or PaperExecutionApplicationService(
            broker, PaperOrderRiskAdapter(reference_equity=Decimal("100000"), allow_short=True)
        )

    async def run_once(
        self,
        intents: list[OrderIntent],
        market_prices: dict[str, Decimal],
        *,
        on_fill: FillCallback | None = None,
    ) -> list[BrokerFill]:
        """Submit each intent as a market order at the current price.

        For each intent:
        1. Seed the PaperBroker's current price via ``on_price_update``.
        2. Submit a market order.
        3. Capture fills.
        4. Compute slippage vs ``backtest_price`` and persist to ledger.

        When ``on_fill`` is provided (BL-730 wiring), it is invoked once
        per fill with ``(intent, fill, slippage_bps)``. The default is
        ``None`` to preserve the pre-BL-730 contract (test suite still
        expects ``list[BrokerFill]``).

        Returns the list of fills produced.
        """
        fills: list[BrokerFill] = []
        durable = self.execution_service.durable
        if durable and any(not (intent.intent_id or "").strip() for intent in intents):
            raise ValueError("Durable paper strategy intents require stable intent_id values")
        for intent in intents:
            price = market_prices.get(intent.instrument_id)
            if price is None or not price.is_finite() or price <= 0:
                continue

            positions = None
            if not durable:
                positions = {p.instrument_id: p.quantity for p in await self.broker.positions()}
            request = OrderRequest(
                request_id=intent.intent_id or str(uuid4()),
                instrument_id=intent.instrument_id,
                side=intent.side,
                quantity=intent.quantity,
                order_type="market",
                source="paper_strategy",
                strategy_id=intent.strategy,
            )
            receipt = await self.execution_service.submit(
                request, reference_prices=market_prices, positions=positions
            )
            if receipt.order.status not in {"submitted", "filled"}:
                _get_logger().warning(
                    "paper_intent_rejected instrument=%s reason=%s",
                    intent.instrument_id,
                    receipt.order.error,
                )
                continue
            if receipt.replayed:
                continue  # Durable audit already exists; do not re-emit alerts or fills.

            for fill in receipt.fills:
                fills.append(fill)
                slippage_bps = self._slippage_bps(intent.backtest_price, fill.price, intent.side)
                if on_fill is not None:
                    try:
                        on_fill(intent, fill, slippage_bps)
                    except Exception:
                        logger = _get_logger()
                        logger.exception("on_fill_callback_failed fill_id=%s", fill.fill_id)
                record = SlippageRecord(
                    timestamp=datetime.now(UTC).isoformat(),
                    strategy=intent.strategy,
                    instrument_id=intent.instrument_id,
                    side=intent.side,
                    quantity=fill.quantity,
                    backtest_price=intent.backtest_price,
                    paper_fill_price=fill.price,
                    slippage_bps=slippage_bps,
                    broker_order_id=fill.broker_order_id,
                    meta=intent.meta,
                )
                self.ledger.append(record)
        return fills

    @staticmethod
    def _slippage_bps(backtest_price: Decimal, fill_price: Decimal, side: str) -> int:
        """Signed slippage in basis points vs the backtest-assumed price.

        Positive = filled WORSE than backtest assumed (cost).
        Negative = filled BETTER than backtest assumed (gift).

        For a buy: fill_price > backtest → positive slippage (paid more).
        For a sell: fill_price < backtest → positive slippage (received less).
        """
        if backtest_price == 0:
            return 0
        raw = (fill_price - backtest_price) / backtest_price
        if side.lower() == "sell":
            raw = -raw
        return round(float(raw) * 10_000)
