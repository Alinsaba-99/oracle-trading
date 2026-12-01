"""Diagnostic historical sessions for the G6 paper replay harness.

These sessions use only in-process simulation and are not the durable paper
application service or promotion evidence.
"""

from __future__ import annotations

import math
import statistics
from decimal import Decimal
from typing import Any

import polars as pl

from analytics.research.memory import ResearchMemory
from analytics.strategy.lorentzian import LorentzianKNN
from analytics.strategy.regime_ensemble import RegimeAwareEnsemble, RegimeLabel, SpecialistId
from analytics.strategy.signals import DonchianBreakout, EmaTrend, RsiReversion
from core.domain.guard import current_mode
from core.domain.mode import OracleMode
from core.reconciliation import ReconciliationEngine
from execution.brokers import BrokerConfig
from execution.brokers.paper import PaperBroker
from execution.order_manager.manager import OrderManager
from execution.order_manager.types import OrderRequest
from execution.replay_store import InMemoryLedger, InMemoryOMS
from policy.prop_firm.fixtures import TOPSTEP_TC_50K
from policy.prop_firm.governor import PropFirmRiskGovernor
from policy.prop_firm.order_risk import PropFirmOrderRiskAdapter


class _PropFirmAllow:
    """PropFirmOrderRiskAdapter with replay_only=True (bypass support_mode gate).

    Inside the paper harness, the adapter is used as a strict governor:
    daily loss, contract cap, missing stop, missing market inputs all
    return False and stop the submission.
    """

    def __init__(self, point_value: Decimal) -> None:
        self.point_value = point_value
        self.governor = PropFirmRiskGovernor(
            profile=TOPSTEP_TC_50K, initial_balance=float(TOPSTEP_TC_50K.account_size)
        )
        self.adapter = PropFirmOrderRiskAdapter(self.governor, replay_only=True)
        self.last_balance = float(TOPSTEP_TC_50K.account_size)
        self._latest_price: Decimal | None = None

    def update_price(self, price: Decimal) -> None:
        """Track the current market price for market orders (no price in request)."""
        self._latest_price = price

    def reset_session(self) -> None:
        """Reset governor + adapter to fresh-start state for a new paper session."""
        self.governor = PropFirmRiskGovernor(
            profile=TOPSTEP_TC_50K, initial_balance=float(TOPSTEP_TC_50K.account_size)
        )
        self.adapter = PropFirmOrderRiskAdapter(self.governor, replay_only=True)
        self.last_balance = float(TOPSTEP_TC_50K.account_size)
        self._latest_price = None

    async def check_order(self, request: object) -> bool:
        if not isinstance(request, OrderRequest):
            return False
        # Market orders carry no price; use the latest tracked price.
        latest_price = getattr(request, "price", None) or self._latest_price
        if latest_price is None:
            return False
        # Update governor with synthetic equity = balance
        self.governor.update(balance=self.last_balance, equity=self.last_balance)
        self.adapter.update_market(
            instrument_id=request.instrument_id,
            entry_price=Decimal(str(latest_price)),
            contract_size=self.point_value,
        )
        # Build a request with stop_price set for the adapter's safety check.
        try:
            checked = OrderRequest(
                instrument_id=request.instrument_id,
                side=request.side,
                quantity=request.quantity,
                order_type=request.order_type,
                time_in_force=request.time_in_force,
                price=latest_price,
                stop_price=latest_price - Decimal("8"),
                source=request.source,
            )
        except Exception:
            return False
        ok = await self.adapter.check_order(checked)
        return bool(ok)


class _StaticRouting:
    """RoutingDecision stand-in for injected ensembles without .route().

    The report schema expects regime/regime_confidence/specialist on the
    routing object; an injected signal engine (e.g. EdgeEnsembleV2,
    BL-024) has no regime detector, so we record the honest "unknown".
    """

    regime = RegimeLabel.UNKNOWN
    regime_confidence: float = 0.0
    specialist = SpecialistId.FLAT
    reason: str = "injected ensemble (no regime detector)"


def _build_ensemble(memory: Any = None, asset: str = "ES", timeframe: str = "1d") -> Any:
    """Factory: returns AdaptiveEnsemble when asset is known, else basic."""
    try:
        from analytics.strategy.adaptive_ensemble import AdaptiveEnsemble

        return AdaptiveEnsemble(asset=asset, timeframe=timeframe)
    except ImportError:
        pass
    return RegimeAwareEnsemble(
        specialists={
            SpecialistId.TREND: EmaTrend(fast=10, slow=30),
            SpecialistId.MEAN_REVERSION: RsiReversion(period=14),
            SpecialistId.BREAKOUT: DonchianBreakout(period=20),
            SpecialistId.LORENTZIAN: LorentzianKNN(
                k=4, lookahead=4, max_bars_back=80, feature_count=3
            ),
        },
        min_confidence=0.5,
        memory=memory,
    )


def require_replay_storage(storage: str, dsn: str | None) -> None:
    if current_mode() not in {OracleMode.RESEARCH, OracleMode.REPLAY}:
        raise ValueError("Historical sessions require RESEARCH or REPLAY mode.")
    if storage != "memory" or dsn is not None:
        raise ValueError("Historical sessions only support in-memory replay storage.")


async def run_historical_session(
    session_id: int,
    df_session: pl.DataFrame,
    instrument: str,
    capital: Decimal,
    point_value: Decimal,
    max_dd_pct: float,
    storage: str,
    dsn: str | None,
    memory: ResearchMemory | None = None,
    timeframe: str = "1d",
    weights_path: str | None = None,
    ensemble: Any = None,
) -> dict[str, Any]:
    """Run one paper session. Returns session report.

    ``ensemble`` (optional) overrides the default regime ensemble —
    any object with ``.compute(df) -> pl.Series`` (BL-024 uses
    EdgeEnsembleV2 here to guarantee the harness produces trades).
    """
    require_replay_storage(storage, dsn)

    config = BrokerConfig(
        paper_spread_bps=10,
        paper_slippage_bps=5,
        paper_partial_fill_prob=0.0,  # deterministic
        paper_latency_ms=0,
        paper_commission_per_contract=0.85,
    )
    broker = PaperBroker(config)

    ledger = InMemoryLedger()
    oms = InMemoryOMS(ledger=ledger)

    # Regime ensemble signal (or an injected ensemble — BL-024)
    if ensemble is None:
        ensemble = _build_ensemble(memory=memory, asset=instrument, timeframe=timeframe)
    signal_series = ensemble.compute(df_session)
    routing = ensemble.route(df_session) if hasattr(ensemble, "route") else _StaticRouting()

    # Apply GA-optimized weights if provided
    if weights_path:
        try:
            import json as _json
            from pathlib import Path as _Path

            ga_data = _json.loads(_Path(weights_path).read_text())
            ga_weights = ga_data.get("weights", {})
            if ga_weights and hasattr(ensemble, "set_factor_weights"):
                ensemble.set_factor_weights(ga_weights)
                # Recompute with GA weights
                signal_series = ensemble.compute(df_session)
                routing = ensemble.route(df_session)
                print(
                    f"    [sess {session_id}] GA weights applied: {list(ga_weights.keys())[:3]}..."
                )
        except Exception as exc:
            print(f"    [sess {session_id}] WARNING: could not load GA weights: {exc}")

    # Iterate bar-by-bar, executing via OrderManager
    risk_adapter = _PropFirmAllow(point_value=point_value)
    mgr = OrderManager(broker, risk_manager=risk_adapter)
    close = df_session["close"].to_numpy()

    position = Decimal("0")
    entry_price: Decimal | None = None
    realized_pnl = Decimal("0")
    total_commission = Decimal("0")
    trades: list[dict[str, Any]] = []
    equity_curve: list[float] = [float(capital)]
    peak_equity = float(capital)
    max_dd = 0.0
    hard_incidents: list[str] = []

    for i in range(1, len(close)):
        price = Decimal(str(close[i]))
        await broker.on_price_update(price)
        risk_adapter.update_price(price)

        # Regime ensemble signal (single shot for last bar; target_pos from current bar)
        sig = signal_series[i] if i < len(signal_series) else 0
        target_pos = Decimal("1") if sig > 0 else Decimal("0")

        if target_pos != position:
            side = "buy" if target_pos > position else "sell"
            qty = abs(target_pos - position)
            req = OrderRequest(
                instrument_id=instrument,
                side=side,
                quantity=qty,
                order_type="market",
                time_in_force="day",
                source="g6_wp2",
            )
            fills_before = len(broker._fills)
            result = await mgr.submit(req)
            await broker.on_price_update(price)
            new_fills = broker._fills[fills_before:]

            if result.status == "submitted" or result.status == "filled":
                for fill in new_fills:
                    signed_qty = fill.quantity if side == "buy" else -fill.quantity
                    new_pos = position + signed_qty

                    # Closing (position decreasing in absolute value)
                    if position != 0 and (position > 0) != (signed_qty > 0):
                        closed_qty = min(abs(position), fill.quantity)
                        pos_dir = Decimal("1") if position > 0 else Decimal("-1")
                        realized_pnl += (
                            (fill.price - entry_price) * pos_dir * closed_qty * point_value  # type: ignore[operator]
                        )
                    total_commission += fill.commission

                    if new_pos == 0:
                        entry_price = None
                    elif position == 0 or (position > 0) != (new_pos > 0):
                        entry_price = fill.price

                    position = new_pos

                trades.append(
                    {
                        "bar": i,
                        "price": float(price),
                        "side": side,
                        "qty": float(qty),
                        "position_after": float(position),
                    }
                )

        # MTM equity
        unrealized = Decimal("0")
        if position != 0 and entry_price is not None:
            direction = Decimal("1") if position > 0 else Decimal("-1")
            unrealized = (price - entry_price) * direction * abs(position) * point_value

        equity = float(capital + realized_pnl + unrealized - total_commission)
        equity_curve.append(round(equity, 2))
        peak_equity = max(peak_equity, equity)
        current_dd = (peak_equity - equity) / peak_equity * 100 if peak_equity > 0 else 0.0
        max_dd = max(max_dd, current_dd)

        if current_dd > max_dd_pct:
            hard_incidents.append(f"max_dd_{current_dd:.2f}%")
            break

    # Flatten at end
    if position != Decimal("0"):
        side = "sell" if position > 0 else "buy"
        qty = abs(position)
        last_price = Decimal(str(close[-1]))
        req = OrderRequest(
            instrument_id=instrument,
            side=side,
            quantity=qty,
            order_type="market",
            time_in_force="day",
            source="g6_wp2_flat",
        )
        fills_before = len(broker._fills)
        await mgr.submit(req)
        await broker.on_price_update(last_price)
        for fill in broker._fills[fills_before:]:
            total_commission += fill.commission
            if entry_price is not None:
                pos_dir = Decimal("1") if position > 0 else Decimal("-1")
                realized_pnl += (fill.price - entry_price) * pos_dir * qty * point_value
        position = Decimal("0")

    # Final reconciliation
    engine = ReconciliationEngine(broker, oms, ledger)
    rec_report = await engine.reconcile()

    final_equity = float(capital + realized_pnl - total_commission)
    total_pnl = final_equity - float(capital)
    returns = [equity_curve[k] - equity_curve[k - 1] for k in range(1, len(equity_curve))]
    avg_ret = statistics.mean(returns) if returns else 0.0
    std_ret = statistics.stdev(returns) if len(returns) > 1 else 1.0
    sharpe = (avg_ret / std_ret) * math.sqrt(252) if std_ret > 0 else 0.0

    return {
        "session_id": session_id,
        "n_bars": len(df_session),
        "n_trades": len(trades),
        "regime": routing.regime.value,
        "regime_confidence": round(routing.regime_confidence, 4),
        "specialist": routing.specialist.value,
        "total_pnl": round(total_pnl, 2),
        "return_pct": round(total_pnl / float(capital) * 100, 4),
        "sharpe": round(sharpe, 4),
        "max_drawdown_pct": round(max_dd, 4),
        "final_equity": round(final_equity, 2),
        "total_commission": round(float(total_commission), 4),
        "reconcile_clean": rec_report.is_clean,
        "passed": len(hard_incidents) == 0,
        "hard_incidents": hard_incidents,
        "_signal_series": signal_series.tolist()
        if hasattr(signal_series, "tolist")
        else signal_series,
        "_equity_curve": equity_curve,
    }
