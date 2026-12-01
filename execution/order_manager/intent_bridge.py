"""Safe boundary from explicitly composed PAPER intents to OMS requests."""

from __future__ import annotations

from decimal import Decimal

from application.contracts import OrderStyle, TradeIntent, TradingMode
from execution.order_manager.types import OrderRequest


class TradeIntentBridge:
    """Compile approved intents into requests without submitting them.

    Only PAPER requests are rendered. Desk proposals are not trade intents;
    the deterministic OrderManager risk gate still applies to any request.
    """

    def to_order_request(self, intent: TradeIntent, mode: TradingMode) -> OrderRequest | None:
        if mode is not TradingMode.PAPER or not isinstance(intent, TradeIntent):
            return None

        order_type = "market" if intent.execution.order_style is OrderStyle.MARKET else "limit"
        execution_algo: str | None = None
        if intent.execution.order_style in {OrderStyle.TWAP, OrderStyle.VWAP}:
            execution_algo = intent.execution.order_style.value

        return OrderRequest(
            request_id=intent.intent_id,
            instrument_id=intent.instrument_id,
            side=intent.side,
            quantity=Decimal(intent.quantity),
            order_type=order_type,
            price=(
                Decimal(str(intent.execution.limit_price))
                if intent.execution.limit_price is not None
                else None
            ),
            stop_price=(
                Decimal(str(intent.execution.stop_price))
                if intent.execution.stop_price is not None
                else None
            ),
            execution_algo=execution_algo,
            algo_config={
                "urgency": intent.execution.urgency.value,
                "max_slippage_bps": intent.execution.max_slippage_bps,
                "action": intent.action.value,
            },
            source="paper_strategy",
            strategy_id=intent.decision_id,
        )
