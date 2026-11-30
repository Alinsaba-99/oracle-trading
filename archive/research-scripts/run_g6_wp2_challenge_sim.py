#!/usr/bin/env python3
"""G6-WP3 — Challenge-mode paper harness: prop-governor end-to-end.

Gap it closes (see docs/reports/prop-firm-readiness-analysis-2026-11-28.md,
gap #7): the existing G6 harness runs sessions in isolation with the
prop-firm risk adapter as a per-order filter, but never exercises the
governor *end-to-end in challenge semantics* — no daily rollover, no
EOD-trailing floor captured at day close, no consistency-rule history,
no challenge-level outcome.

What this harness adds on top of ``run_g6_wp2_paper_sessions``:

* **One challenge, not N sessions.** A single equity stream from the
  chosen window is evaluated as one evaluation account (Topstep TC 50K
  by default): the governor sees every bar close, every fill, every day
  boundary, from account open to terminal state.
* **Daily rollover** at the configured reset timezone (America/Chicago):
  EOD trailing floor capture, day-profits history for the consistency
  rule, pause latch reset.
* **Challenge-level outcome** via ``governor.challenge_outcome()``:
  PASSED / FAILED_OVERALL / FAILED_DAILY / IN_PROGRESS with the
  governor's own thresholds — not the session-level pass_rate proxy.
* **Honest attribution**: breaches are attributed to real bar-level
  events, and the report records governor state evolution for audit.

The signal engine is the same injected EdgeEnsembleV2 as BL-024 — this
harness measures the *governor interaction*, not a new strategy.  No
thresholds are changed; the BL-024 verdict is untouched; live/funded
stay disabled.  This is a measurement tool for G6 evidence quality.

Usage::

    uv run --frozen python archive/research-scripts/run_g6_wp2_challenge_sim.py \\
        --data data/pinned/ES_1d_m31.parquet \\
        --start 2025-07-21 --end 2026-07-17

    # Multi-window sweep (report per window, no aggregate cherry-pick):
    uv run --frozen python archive/research-scripts/run_g6_wp2_challenge_sim.py \\
        --data data/lake/normalized/symbol=ES/tf=1d/ --n-windows 8
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import scripts.run_g6_wp2_paper_sessions as base
from policy.prop_firm.fixtures import TOPSTEP_TC_50K
from policy.prop_firm.governor import ChallengeStatus, PropFirmRiskGovernor
from policy.prop_firm.profile import ContractCap, FirmProgramProfile

# ── window slicing ──────────────────────────────────────────────────────


def _load_frame(data: str) -> pl.DataFrame:
    p = Path(data)
    if p.is_dir():
        files = sorted(p.rglob("*.parquet"))
        if not files:
            raise SystemExit(f"no parquet files under {data}")
        df = pl.read_parquet(files)
    else:
        df = pl.read_parquet(p)
    # same normalisation as run_g6_wp2_100_sessions
    df = df.rename({c: c.lower() for c in df.columns})
    col_map = {
        "adj close": "close",
        "adj_close": "close",
        "close_adj": "close",
        "date": "timestamp",
    }
    for old, new in col_map.items():
        if old in df.columns:
            df = df.rename({old: new})
    if "close" not in df.columns or "timestamp" not in df.columns:
        raise SystemExit(f"missing close/timestamp columns after normalisation: {df.columns}")
    return df.sort("timestamp")


def _slice_windows(
    df: pl.DataFrame, n_windows: int, window_bars: int
) -> list[tuple[Any, pl.DataFrame]]:
    """Non-overlapping windows of ``window_bars`` from the tail end."""
    if len(df) < window_bars:
        raise SystemExit(f"dataset too small: {len(df)} bars < window {window_bars}")
    windows: list[tuple[Any, pl.DataFrame]] = []
    start_idx = len(df) - n_windows * window_bars
    if start_idx < 0:
        # slide: keep windows non-overlapping, step from the front
        start_idx = 0
        n_windows = min(n_windows, len(df) // window_bars)
    for w in range(n_windows):
        i0 = start_idx + w * window_bars
        seg = df[i0 : i0 + window_bars]
        windows.append((seg[0, 0] if len(seg) else None, seg))
    return windows


# ── challenge simulation ────────────────────────────────────────────


def make_challenge_gate(
    governor: PropFirmRiskGovernor,
    breach_log: list[dict[str, Any]],
    bar_ref: list[int],
    point_value: Decimal,
) -> Any:
    """Build the OrderManager risk gate for one challenge run.

    BL-040 requires a risk gate on every OrderManager; this one routes the
    projected-loss check through ``check_replay_order`` (RESEARCH_ONLY-safe
    deterministic replay) and records rejections for the audit log.  Orders
    with a close-flatten source bypass the status check: flatten and
    post-breach liquidation are consequences of account state, not new risk
    decisions (a real firm closes your position at breach).
    """
    gate_log = breach_log

    class _ChallengeGate:
        def __init__(self) -> None:
            self._latest_price: Decimal | None = None

        async def check_order(self, request: object) -> bool:
            price = getattr(request, "price", None)
            if price is None:
                price = self._latest_price
            if price is None:
                return False
            source = str(getattr(request, "source", ""))
            is_close = source in ("g6_wp3_flat", "g6_wp3_liquidation")
            if governor.status != ChallengeStatus.IN_PROGRESS and not is_close:
                gate_log.append(
                    {
                        "bar": bar_ref[0],
                        "where": "order_rejected",
                        "type": "ORDER_REJECTED",
                        "severity": "info",
                        "message": f"Challenge already {governor.status.value}",
                    }
                )
                return False
            check = governor.check_replay_order(
                entry=float(price),
                stop=float(price) - 8.0,
                lots=float(getattr(request, "quantity", 1)),
                contract_size=float(point_value),
            )
            if not check.allowed and not is_close:
                gate_log.append(
                    {
                        "bar": bar_ref[0],
                        "where": "order_rejected",
                        "type": "ORDER_REJECTED",
                        "severity": "info",
                        "message": check.reason or "governor rejected order",
                    }
                )
                return False
            return True

        def update_price(self, price: Decimal) -> None:
            self._latest_price = price

    return _ChallengeGate()


async def run_challenge(
    df_window: pl.DataFrame,
    *,
    window_bars_per_day: int,
    point_value: Decimal,
    ensemble: Any = None,
    contract_cap_override: int | None = None,
) -> dict[str, Any]:
    """Simulate one evaluation account over the window.

    One bar = one day-candle (daily dataset).  The governor's "day" is
    ``window_bars_per_day`` bars in intraday datasets (1) for daily bars.
    Equity follows mark-to-market on every bar; balance follows realised
    fills.  Day boundary closes the trading day (rollover).
    """
    from execution.brokers import BrokerConfig
    from execution.brokers.paper import PaperBroker
    from execution.order_manager.manager import OrderManager
    from execution.order_manager.types import OrderRequest

    config = BrokerConfig(
        paper_spread_bps=10,
        paper_slippage_bps=5,
        paper_partial_fill_prob=0.0,
        paper_latency_ms=0,
        paper_commission_per_contract=0.85,
    )
    broker = PaperBroker(config)

    profile = TOPSTEP_TC_50K
    if ensemble is None:
        ensemble = base._build_ensemble(asset="ES", timeframe="1d")

    profile = TOPSTEP_TC_50K
    if contract_cap_override is not None:
        # frozen fixture stays untouched; build an equivalent profile with a
        # wider contract cap for the sensitivity run only (explicit clone —
        # FirmProgramProfile is a plain class, not a dataclass).
        cap = ContractCap(
            max_mini_eq=contract_cap_override,
            per_product=dict(profile.contract_cap.per_product) if profile.contract_cap else {},
        )
        clone = FirmProgramProfile(
            firm=profile.firm,
            program=profile.program,
            stage=profile.stage,
            platform=profile.platform,
            account_size=profile.account_size,
            rule_version=profile.rule_version,
            effective_from=profile.effective_from,
            source_url=profile.source_url,
            source_checked_at=profile.source_checked_at,
            support_mode=profile.support_mode,
            profit_target_pct=profile.profit_target_pct,
            max_daily_loss_pct=profile.max_daily_loss_pct,
            max_overall_loss_pct=profile.max_overall_loss_pct,
            max_daily_loss_amount=profile.max_daily_loss_amount,
            max_overall_loss_amount=profile.max_overall_loss_amount,
            overall_loss_lock_at_initial=profile.overall_loss_lock_at_initial,
            dd_mode=profile.dd_mode,
            daily_loss_basis=profile.daily_loss_basis,
            daily_loss_reset_timezone=profile.daily_loss_reset_timezone,
            overall_loss_basis=profile.overall_loss_basis,
            min_trading_days=profile.min_trading_days,
            min_profitable_days=profile.min_profitable_days,
            consistency_pct=profile.consistency_pct,
            max_concurrent_positions=profile.max_concurrent_positions,
            contract_cap=cap,
            scaling_plan=profile.scaling_plan,
            session_rule=profile.session_rule,
            news_blackout=profile.news_blackout,
            allowed_products=list(profile.allowed_products) if profile.allowed_products else None,
            risk_per_trade_pct=profile.risk_per_trade_pct,
            effective_to=profile.effective_to,
            daily_loss_action=profile.daily_loss_action,
            min_trade_duration_minutes=profile.min_trade_duration_minutes,
            payout_buffer_pct=profile.payout_buffer_pct,
        )
        profile = clone
    gov = PropFirmRiskGovernor(profile=profile, initial_balance=float(profile.account_size))

    capital = float(profile.account_size)
    position = Decimal("0")
    entry_price: Decimal | None = None
    realized_total = Decimal("0")
    commission_total = Decimal("0")
    equity_curve: list[float] = [capital]
    current_day_key: Any = None
    terminal_status: ChallengeStatus | None = None
    terminal_bar: int | None = None

    def _close_position_at(price: Decimal, *, reason: str, bar: int) -> None:
        """Close the open position directly on the broker.

        Bypasses the order risk gate on purpose: an end-of-window flatten
        and a post-breach firm liquidation are not new risk decisions —
        they are consequences of the account state.  Synchronous broker
        path, logged in the breach audit log.
        """
        nonlocal position, entry_price, realized_total, commission_total
        if position == Decimal("0"):
            return
        side = "sell" if position > 0 else "buy"
        qty = abs(position)
        fill_price = (
            broker.simulate_market_fill(price, side, qty)
            if hasattr(broker, "simulate_market_fill")
            else price
        )
        pos_dir = Decimal("1") if position > 0 else Decimal("-1")
        realized_total += (
            (fill_price - entry_price) * pos_dir * qty * point_value  # type: ignore[operator]
        )
        commission_total += Decimal("0.85") * qty
        breach_log.append(
            {
                "bar": bar,
                "where": "close_fill",
                "type": reason.upper(),
                "severity": "info",
                "message": (
                    f"{side} {qty} @ {fill_price} (direct broker close, config commission applied)"
                ),
            }
        )
        position = Decimal("0")
        entry_price = None

    bar_ref = [0]
    breach_log: list[dict[str, Any]] = []
    day_metrics: list[dict[str, Any]] = []
    gate = make_challenge_gate(gov, breach_log, bar_ref, point_value)
    mgr = OrderManager(broker, risk_manager=gate)

    signal_series = ensemble.compute(df_window)
    close = df_window["close"].to_numpy()
    dates = (
        df_window["timestamp"].to_numpy()
        if "timestamp" in df_window.columns
        else list(range(len(close)))
    )

    def _equity_now(price: Decimal) -> float:
        unrealized = Decimal("0")
        if position != 0 and entry_price is not None:
            direction = Decimal("1") if position > 0 else Decimal("-1")
            unrealized = (price - entry_price) * direction * abs(position) * point_value
        return float(Decimal(str(capital)) + realized_total + unrealized - commission_total)

    def _log_breaches(where: str, i: int) -> list[str]:
        breaches = gov.evaluate()
        out = []
        for b in breaches:
            breach_log.append(
                {
                    "bar": i,
                    "where": where,
                    "type": str(b.type),
                    "severity": b.severity,
                    "message": b.message,
                }
            )
            out.append(f"{b.type}:{b.severity}")
        return out

    for i in range(len(close)):
        price = Decimal(str(close[i]))
        await broker.on_price_update(price)

        # day boundary detection (daily bars: every bar; intraday: per group)
        if window_bars_per_day <= 1:
            day_key = str(dates[i])[:10] if not isinstance(dates[i], (int, float)) else dates[i]
        else:
            day_key = i // window_bars_per_day
        if current_day_key is not None and day_key != current_day_key:
            # close the previous day: EOD trailing capture + rollover
            eod_balance = capital + float(realized_total - commission_total)
            gov.update(balance=eod_balance, equity=eod_balance)
            gov.rollover()
            day_metrics.append(
                {
                    "day": str(current_day_key),
                    "equity_eod": round(eod_balance, 2),
                    "trading_days_total": gov.state.trading_days,
                }
            )
        current_day_key = day_key
        gate.update_price(price)

        # 1. mark-to-market the account BEFORE any order
        equity = _equity_now(price)
        balance = capital + float(realized_total - commission_total)
        equity_curve.append(round(equity, 2))
        gov.update(balance=balance, equity=equity)

        # 2. check hard breaches at tick level — a hard breach means the
        # firm liquidates you: realize the open position at this price.
        severe = [b for b in gov.evaluate() if b.severity == "hard"]
        if severe:
            terminal_status = (
                ChallengeStatus.FAILED_DAILY
                if any("DAILY_LOSS" in str(b.type) for b in severe)
                else ChallengeStatus.FAILED_OVERALL
            )
            _log_breaches("tick_hard", i)
            terminal_bar = i
            _close_position_at(price, reason="liquidation", bar=i)
            break

        # 3. signal → order (same convention as BL-024: 1 contract in/out)
        if i < len(signal_series) and gov.status == ChallengeStatus.IN_PROGRESS:
            sig = signal_series[i]
            target_pos = Decimal("1") if sig > 0 else Decimal("0")
            if target_pos != position:
                side = "buy" if target_pos > position else "sell"
                qty = abs(target_pos - position)
                req = OrderRequest(
                    instrument_id="ES",
                    side=side,
                    quantity=qty,
                    order_type="market",
                    time_in_force="day",
                    price=price,
                    source="g6_wp3_challenge",
                )
                bar_ref[0] = i
                fills_before = len(broker._fills)
                await mgr.submit(req)
                await broker.on_price_update(price)
                for fill in broker._fills[fills_before:]:
                    signed_qty = fill.quantity if side == "buy" else -fill.quantity
                    new_pos = position + signed_qty
                    if position != 0 and (position > 0) != (signed_qty > 0):
                        closed_qty = min(abs(position), fill.quantity)
                        pos_dir = Decimal("1") if position > 0 else Decimal("-1")
                        realized_total += (
                            (fill.price - entry_price)  # type: ignore[operator]
                            * pos_dir
                            * closed_qty
                            * point_value
                        )
                    commission_total += fill.commission
                    if new_pos == 0:
                        entry_price = None
                    elif position == 0 or (position > 0) != (new_pos > 0):
                        entry_price = fill.price
                    position = new_pos
                    gov.record_trade(float(realized_total))

        # 4. daily-loss soft-pause handling: governor flips status on evaluate()
        if gov.status == ChallengeStatus.PAUSED:
            # no trading until rollover; recorded, not terminal
            pass

    else:
        # end of window without terminal breach: final flatten + outcome
        if position != Decimal("0"):
            _close_position_at(Decimal(str(close[-1])), reason="flat", bar=len(close) - 1)
        final_balance = capital + float(realized_total - commission_total)
        gov.update(balance=final_balance, equity=final_balance)
        gov.rollover()  # close the final day
        terminal_status = gov.challenge_outcome()

    final_balance = capital + float(realized_total - commission_total)
    final_equity = _equity_now(
        Decimal(str(close[terminal_bar if terminal_bar is not None else -1]))
    )

    return {
        "bars_total": len(close),
        "terminal_bar": terminal_bar,
        "terminal_status": terminal_status.value if terminal_status else None,
        "n_trades": sum(1 for b in breach_log if b["where"] == "close_fill"),
        "day_metrics": day_metrics,
        "final_balance": round(final_balance, 2),
        "final_equity": round(final_equity, 2),
        "return_pct": round((final_balance - capital) / capital * 100, 4),
        "n_breaches": len(breach_log),
        "breach_log": breach_log,
        "governor_profile": {
            "firm": profile.firm,
            "program": profile.program,
            "stage": profile.stage,
            "rule_version": profile.rule_version,
            "profit_target_pct": profile.profit_target_pct,
            "max_daily_loss_pct": profile.max_daily_loss_pct,
            "max_overall_loss_pct": profile.max_overall_loss_pct,
            "dd_mode": str(profile.dd_mode),
            "consistency_pct": profile.consistency_pct,
        },
        "_equity_curve_sample": equity_curve[:: max(1, len(equity_curve) // 100)],
    }


# ── CLI ─────────────────────────────────────────────────────────────────


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", default="data/pinned/ES_1d_m31.parquet")
    parser.add_argument("--n-windows", type=int, default=4)
    parser.add_argument("--window-bars", type=int, default=250)
    parser.add_argument("--bars-per-day", type=int, default=1)
    parser.add_argument(
        "--point-value",
        type=float,
        default=50.0,
        help="dollar value per point: 50.0 = ES mini (default), 5.0 = MES micro",
    )
    parser.add_argument("--start", default=None)
    parser.add_argument("--end", default=None)
    parser.add_argument("--out", default=None, help="output JSON path")
    parser.add_argument(
        "--allow-unpinned-data",
        action="store_true",
        help="acknowledge the dataset is a diagnostic slice, not a qualification run",
    )
    args = parser.parse_args()

    df = _load_frame(args.data)

    if args.start:
        df = df.filter(pl.col("timestamp") >= pl.lit(args.start).str.to_datetime())
    if args.end:
        df = df.filter(pl.col("timestamp") <= pl.lit(args.end).str.to_datetime())

    windows = _slice_windows(df, args.n_windows, args.window_bars)
    results = []
    for w_idx, (ts0, seg) in enumerate(windows):
        res = asyncio.run(
            run_challenge(
                seg,
                window_bars_per_day=args.bars_per_day,
                point_value=Decimal(str(args.point_value)),
            )
        )
        res["window_index"] = w_idx
        res["window_start"] = str(ts0)
        res["window_end"] = str(seg[-1, 0])
        results.append(res)

    outcomes = [r["terminal_status"] for r in results]
    summary = {
        "generated": datetime.now(UTC).isoformat(),
        "data": args.data,
        "pinned": args.data.startswith("data/pinned/") and not args.allow_unpinned_data,
        "n_windows": len(results),
        "window_bars": args.window_bars,
        "outcomes": outcomes,
        "pass_count": sum(1 for o in outcomes if o and "passed" in o.lower()),
        "fail_overall": sum(1 for o in outcomes if o and "overall" in o.lower()),
        "fail_daily": sum(1 for o in outcomes if o and "daily" in o.lower()),
        "n_in_progress": sum(1 for o in outcomes if o and "progress" in o.lower()),
        "mean_return_pct": round(statistics.mean([r["return_pct"] for r in results]), 4),
        "median_return_pct": round(statistics.median([r["return_pct"] for r in results]), 4),
    }
    payload = {"summary": summary, "windows": results}
    out_path = Path(args.out) if args.out else None
    rendered = json.dumps(payload, indent=2, default=str)
    if out_path:
        out_path.write_text(rendered + "\n")
        print(f"[out] {out_path}")
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
