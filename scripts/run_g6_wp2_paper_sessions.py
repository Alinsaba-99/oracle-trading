#!/usr/bin/env python3
"""G6-WP2 — 30 independent paper sessions on ES/MES via the new stack.

Uses the regime-aware ensemble (trend / mean-reversion / breakout /
lorentzian) with the Lorentzian causal fix.  Each session is a
non-overlapping window of ES_1d (or MES) bars executed against a fresh
simulated ``PaperBroker`` with in-memory state. This historical harness is
for research and replay only; it never uses the operational account.

Gate criteria (M32a lineage):
  - pass_rate ≥ 0.90  (sessions without hard incidents)
  - mean_sharpe ≥ -0.5
  - mean_max_dd ≤ 3.0%

Usage::

    .venv/bin/python scripts/run_g6_wp2_paper_sessions.py \\
        --sessions 30 --data data/ohlcv/ES_1d.parquet --storage memory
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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

from analytics.portfolio.hrp import compute_hrp_weights
from analytics.qualification.paper_sessions import _build_ensemble as _build_ensemble
from analytics.qualification.paper_sessions import require_replay_storage
from analytics.qualification.paper_sessions import run_historical_session as _run_session
from analytics.research.factor_timing import compute_per_session_ic
from analytics.research.memory import ResearchMemory


async def main() -> int:
    parser = argparse.ArgumentParser(description="G6-WP2 — 30 ES/MES paper sessions")
    parser.add_argument("--sessions", type=int, default=30)
    parser.add_argument("--data", default="data/ohlcv/ES_1d.parquet")
    parser.add_argument("--instrument", default="ES")
    parser.add_argument("--capital", type=float, default=100_000.0)
    parser.add_argument(
        "--point-value", type=float, default=None, help="Auto-detect: 5.0 for MES, 50.0 for ES"
    )
    parser.add_argument("--max-dd-pct", type=float, default=3.0)
    parser.add_argument("--storage", choices=["memory"], default="memory")
    parser.add_argument("--output", default="logs/g6_wp2_paper_sessions.json")
    parser.add_argument(
        "--weights",
        default=None,
        help="Path to GA weights JSON (data/ga_weights.json). Overrides default ensemble weights.",
    )
    args = parser.parse_args()

    if args.point_value is None:
        args.point_value = 5.0 if args.instrument.upper() == "MES" else 50.0

    try:
        require_replay_storage(args.storage, None)
    except ValueError as exc:
        parser.error(str(exc))

    # ── Parse timeframe from filename ───────────────────────────
    import re as _re

    tf_match = _re.search(r"_(\d+[mhdw])\.", args.data)
    args.timeframe = tf_match.group(1) if tf_match else "1d"

    # ── Load and split data ───────────────────────────────────────────
    df = pl.read_parquet(args.data)
    df = df.rename({c: c.lower() for c in df.columns})
    n_total = len(df)
    n_per_session = n_total // args.sessions

    print(f"\n{'=' * 70}")
    print(f"G6-WP2 — {args.sessions} independent paper sessions")
    print(f"  Data: {args.data} ({n_total} bars)")
    print(f"  Instrument: {args.instrument}  |  Capital: ${args.capital:,.0f}")
    print(f"  Point value: ${args.point_value}  |  Max DD cap: {args.max_dd_pct}%")
    print(f"  Storage: {args.storage}")
    print(f"  Bars per session: {n_per_session}")
    print(f"{'=' * 70}\n")

    if n_per_session < 30:
        print(f"ERROR: not enough bars ({n_total}) for {args.sessions} sessions")
        return 1

    capital_dec = Decimal(str(args.capital))
    point_value_dec = Decimal(str(args.point_value))

    # Shared research memory for factor timing
    session_memory = ResearchMemory("logs/research_memory.db")

    results: list[dict[str, Any]] = []
    for s in range(args.sessions):
        start = s * n_per_session
        end = start + n_per_session if s < args.sessions - 1 else n_total
        df_session = df[start:end]
        res = await _run_session(
            session_id=s + 1,
            df_session=df_session,
            instrument=args.instrument,
            capital=capital_dec,
            point_value=point_value_dec,
            max_dd_pct=args.max_dd_pct,
            storage=args.storage,
            dsn=None,
            memory=session_memory,
            timeframe=args.timeframe,
            weights_path=args.weights,
        )
        results.append(res)
        status = "✅" if res["passed"] else "❌"
        extra = f"  ⚠️  {', '.join(res['hard_incidents'])}" if not res["passed"] else ""
        print(
            f"  [{s + 1:>2d}/{args.sessions}] {status}  "
            f"regime={res['regime']:<8} spec={res['specialist']:<10} "
            f"P&L=${res['total_pnl']:>+8.2f}  R={res['return_pct']:>+6.2f}%  "
            f"S={res['sharpe']:>6.2f}  DD={res['max_drawdown_pct']:>5.2f}%  "
            f"T={res['n_trades']:>2d}{extra}"
        )

    # ── Summary ───────────────────────────────────────────────────────
    n = len(results)
    passed_sessions = sum(1 for r in results if r["passed"])
    pnls = [r["total_pnl"] for r in results]
    dds = [r["max_drawdown_pct"] for r in results]
    shs = [r["sharpe"] for r in results]

    pass_rate = passed_sessions / n if n else 0.0
    mean_sharpe = statistics.mean(shs) if shs else 0.0
    mean_dd = statistics.mean(dds) if dds else 0.0
    reconcile_clean_count = sum(1 for r in results if r["reconcile_clean"])

    print(f"\n{'=' * 70}")
    print("SUMMARY — G6-WP2 Independent Paper Sessions")
    print(f"{'=' * 70}")
    print(f"  Sessions:          {n}")
    print(f"  Passed:            {passed_sessions} ({pass_rate:.0%})")
    print(f"  Reconcile clean:   {reconcile_clean_count}/{n}")
    print(f"  Total P&L:         ${sum(pnls):>+10.2f}")
    print(f"  Mean P&L/session:  ${statistics.mean(pnls):>+10.2f}")
    print(f"  Mean Sharpe:       {mean_sharpe:.4f}")
    print(f"  Mean Max DD:       {mean_dd:.2f}% (max: {max(dds):.2f}%)")

    gate_passed = pass_rate >= 0.90 and mean_sharpe >= -0.5 and mean_dd <= 3.0
    print(f"\n  G6-WP2 gate: {'✅ PASS' if gate_passed else '❌ FAIL'}")
    print(f"{'=' * 70}\n")

    # ── Factor Timing Report ──────────────────────────────────────────
    ic_results: dict[str, list[Any]] = {}
    for res in results:
        spec = res.get("specialist", "unknown")
        sig = np.array(res.get("_signal_series", []), dtype=float)
        eq = res.get("_equity_curve", [])
        if len(sig) >= 8 and len(eq) >= 9:
            ft = compute_per_session_ic(sig, eq, specialist=spec)
            ic_results.setdefault(spec, []).append(ft)

    if ic_results:
        print("FACTOR TIMING — IC Scores & Decay States")
        lines = [
            "  Specialist        IC     IC_rec   ICIR   WR%   Mean$   N  Decay      Wt",
            "  " + "-" * 75,
        ]
        for spec, vals in sorted(ic_results.items()):
            avg_ic = float(np.mean([v.rank_ic for v in vals]))
            avg_icr = float(np.mean([v.rank_ic_recent for v in vals]))
            avg_icir = float(np.mean([v.icir for v in vals]))
            avg_wr = float(np.mean([v.win_rate for v in vals]))
            avg_pnl = float(np.mean([v.mean_pnl for v in vals]))
            total_n = sum(v.n for v in vals)
            # Dominant decay state
            states = [v.decay_state for v in vals]
            dom_state = max(set(states), key=states.count)
            dom_weight = float(np.mean([v.weight for v in vals]))
            decay_mark = {"stable": "🟢", "fading": "🟡", "decaying": "🔴"}.get(dom_state, "⚪")
            lines.append(
                f"  {spec:<16s} {avg_ic:>+6.3f} {avg_icr:>+6.3f} "
                f"{avg_icir:>+6.3f} {avg_wr:>5.1%} {avg_pnl:>+7.2f} "
                f"{total_n:>3d}  {decay_mark} {dom_state:<8s} {dom_weight:.2f}"
            )
        print("\n".join(lines) + "\n")
    else:
        print("  (insufficient data for IC computation)\n")

    # ── HRP Portfolio Weights ──────────────────────────────────────────
    try:
        import pandas as pd_util

        spec_pnls: dict[str, list[float]] = {}
        for res_ in results:
            spec = res_.get("specialist", "unknown")
            pnl = res_.get("total_pnl", 0.0)
            spec_pnls.setdefault(spec, []).append(float(pnl))
        if len(spec_pnls) >= 2:
            max_len = max(len(v) for v in spec_pnls.values())
            returns_dict = {}
            for s_, vals_ in spec_pnls.items():
                padded = vals_ + [0.0] * (max_len - len(vals_))
                returns_dict[s_] = padded
            hrp_weights = compute_hrp_weights(pd_util.DataFrame(returns_dict))
            if hrp_weights:
                print("HRP PORTFOLIO WEIGHTS — Allocation per Specialist")
                print(f"  {'=' * 45}")
                for spec_, w_ in sorted(hrp_weights.items(), key=lambda x: -x[1]):
                    bar = "█" * int(w_ * 40)
                    print(f"  {spec_:<16s} {w_:>6.1%} {bar}")
                print()
    except Exception as exc:
        print(f"  HRP weights skipped: {exc}\n")

    print(f"{'=' * 70}\n")

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(
            {
                "metadata": {
                    "schema_version": "g6-wp2-v1",
                    "instrument": args.instrument,
                    "data": args.data,
                    "sessions": n,
                    "capital": args.capital,
                    "point_value": args.point_value,
                    "storage": args.storage,
                    "gate_passed": gate_passed,
                    "timestamp": datetime.now(UTC).isoformat(),
                },
                "gate": {
                    "decision": "approved" if gate_passed else "rejected",
                    "pass_rate": round(pass_rate, 4),
                    "mean_sharpe": round(mean_sharpe, 4),
                    "mean_drawdown_pct": round(mean_dd, 4),
                    "reconcile_clean_rate": round(reconcile_clean_count / n, 4),
                },
                "results": results,
            },
            indent=2,
        )
    )
    print(f"Results saved to {output_path}")
    return 0 if gate_passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
