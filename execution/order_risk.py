"""Conservative deterministic risk adapter for isolated paper execution.

This adapter is intentionally not a prop-firm or funded risk kernel. It is a
fail-closed guard for paper-only execution: it requires a current reference
price, caps single-order and per-instrument notional, and prevents accidental
short positions. Production modes must use a separately certified risk
profile and durable account state.
"""

from __future__ import annotations

from decimal import Decimal

from execution.order_manager.types import OrderRequest


class PaperOrderRiskAdapter:
    """Bound paper orders by a fixed reference equity and live paper snapshot."""

    def __init__(
        self,
        *,
        reference_equity: Decimal,
        max_order_notional_pct: Decimal = Decimal("0.10"),
        max_position_notional_pct: Decimal = Decimal("0.25"),
        allow_short: bool = False,
    ) -> None:
        if not reference_equity.is_finite() or reference_equity <= 0:
            raise ValueError("reference_equity must be finite and positive")
        if not Decimal("0") < max_order_notional_pct <= Decimal("1"):
            raise ValueError("max_order_notional_pct must be in (0, 1]")
        if not Decimal("0") < max_position_notional_pct <= Decimal("1"):
            raise ValueError("max_position_notional_pct must be in (0, 1]")
        self.reference_equity = reference_equity
        self.max_order_notional_pct = max_order_notional_pct
        self.max_position_notional_pct = max_position_notional_pct
        self.allow_short = allow_short
        self._prices: dict[str, Decimal] = {}
        self._positions: dict[str, Decimal] = {}
        self.last_rejection: str | None = None

    def update_context(self, *, prices: dict[str, Decimal], positions: dict[str, Decimal]) -> None:
        """Replace the per-cycle market and broker-position snapshot."""
        self._prices = dict(prices)
        self._positions = dict(positions)

    async def check_order(self, request: OrderRequest) -> bool:
        """Return False unless the order is bounded by the paper risk limits."""
        self.last_rejection = None
        quantity = request.quantity
        if not quantity.is_finite() or quantity <= 0:
            return self._reject("Quantity must be finite and positive")

        side = request.side.lower()
        if side not in {"buy", "sell"}:
            return self._reject("Side must be buy or sell")

        price = request.price or self._prices.get(request.instrument_id)
        if price is None or not price.is_finite() or price <= 0:
            return self._reject("No current positive reference price for instrument")

        order_notional = quantity * price
        order_cap = self.reference_equity * self.max_order_notional_pct
        if order_notional > order_cap:
            return self._reject(f"Order notional exceeds paper cap {order_cap}")

        position = self._positions.get(request.instrument_id, Decimal("0"))
        signed_quantity = quantity if side == "buy" else -quantity
        resulting_position = position + signed_quantity
        if not self.allow_short and resulting_position < 0:
            return self._reject("Sell order would open or increase a short position")

        position_cap = self.reference_equity * self.max_position_notional_pct
        if abs(resulting_position * price) > position_cap:
            return self._reject(f"Resulting position exceeds paper cap {position_cap}")

        gross_exposure = abs(resulting_position * price)
        for symbol, current_quantity in self._positions.items():
            if symbol == request.instrument_id or current_quantity == 0:
                continue
            other_price = self._prices.get(symbol)
            if other_price is None or not other_price.is_finite() or other_price <= 0:
                return self._reject(f"No current price for existing position {symbol}")
            gross_exposure += abs(current_quantity * other_price)
        if gross_exposure > position_cap:
            return self._reject(f"Gross portfolio exposure exceeds paper cap {position_cap}")

        return True

    def _reject(self, reason: str) -> bool:
        self.last_rejection = reason
        return False


__all__ = ["PaperOrderRiskAdapter"]
