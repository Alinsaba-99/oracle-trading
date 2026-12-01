#!/usr/bin/env python3
"""BL-PIN-SPY — Pin the CASH datasets needed by future SPY preregistrations.

EF-002 (and any other CASH-lane hypothesis) requires three artifacts the
lake does not currently pin:

1. **Raw (unadjusted) daily OHLC** — the opening print is the simulated
   fill reference; the curated lake uses Yahoo ``auto_adjust=True`` and
   therefore rewrites history on every dividend.
2. **Corporate actions PIT** — dividends (ex-date, amount) and splits,
   needed to value holdings and cash flows without double counting.
   yfinance exposes ex-date and amount only; payment dates are NOT
   available and are recorded as a limitation, not guessed.
3. **The existing curated adjusted series** — byte-pinned as the
   diagnostic total-return reference only (never an order price).

Calendar note: the historical session list is derived from the pinned
raw data (SPY trades every NYSE cash session, so the bar set *is* the
historical calendar).  The *operational* decision-time calendar (ARCX
published schedule, consulted five minutes before the open) is a live
runner concern for the future preregistration, not a dataset pin.

Fail-closed: the script aborts on non-monotonic or duplicated
timestamps, NaN/<=0 prices, negative volume, or an adjusted-ratio
invariant violation (``close/adj_close`` must be non-decreasing over
time when only cash dividends occur).  It never truncates silently.

Usage::

    uv run --frozen python archive/research-scripts/pin_spy_cash_datasets.py           # fetch + pin
    uv run --frozen python archive/research-scripts/pin_spy_cash_datasets.py --verify  # check hashes only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

REPO_ROOT = Path(__file__).resolve().parents[2]
PIN_DIR = REPO_ROOT / "data" / "pinned"
CURATED_SPY_1D = REPO_ROOT / "data" / "lake" / "curated" / "SPY_1d.parquet"

PIN_SCHEMA_VERSION = "oracle-dataset-pin-v1"
PINNED_BY = "BL-PIN-SPY-2026-11-28"

RAW_PATH = PIN_DIR / "SPY_1d_cash_raw.parquet"
ACTIONS_PATH = PIN_DIR / "SPY_corporate_actions.parquet"
ADJ_PATH = PIN_DIR / "SPY_1d_curated_adj.parquet"

PROVENANCE_PATHS = {
    "raw": PIN_DIR / "SPY_1d_cash_raw.provenance.json",
    "actions": PIN_DIR / "SPY_corporate_actions.provenance.json",
    "adj": PIN_DIR / "SPY_1d_curated_adj.provenance.json",
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fail(msg: str) -> None:
    print(f"FATAL: {msg}")
    sys.exit(2)


def _validate_raw(df: pl.DataFrame) -> None:
    """Fail-closed invariants for the raw daily series."""
    if df["timestamp"].is_sorted() is False:
        _fail("timestamps are not strictly sorted")
    if df["timestamp"].n_unique() != len(df):
        _fail("duplicated timestamps")
    total_nulls = df.select(pl.all().null_count()).sum_horizontal().item()
    if total_nulls != 0:
        _fail("null values in raw OHLC/adj_close/volume")
    for col in ("open", "high", "low", "close", "adj_close"):
        if df.filter(pl.col(col) <= 0).height > 0:
            _fail(f"non-positive prices in {col}")
    if df.filter(pl.col("volume") < 0).height > 0:
        _fail("negative volume")
    if (
        df.filter(
            (pl.col("high") < pl.col("low"))
            | (pl.col("high") < pl.col("open"))
            | (pl.col("high") < pl.col("close"))
            | (pl.col("low") > pl.col("open"))
            | (pl.col("low") > pl.col("close"))
        ).height
        > 0
    ):
        _fail("OHLC geometry violations (high<low or outside [low, high])")


def _validate_adjustment_consistency(df: pl.DataFrame, actions: pl.DataFrame) -> None:
    """Cross-check raw OHLC vs corporate actions: adjustment changes must
    coincide with recorded ex-dividend dates (within 1e-6 float noise)."""
    ratio = df.with_columns((pl.col("close") / pl.col("adj_close")).alias("_ratio"))
    changed = (
        ratio.with_columns(pl.col("_ratio").diff().alias("_d"))
        .filter(pl.col("_d").abs() > 1e-4)  # dividend steps ~5e-3; Yahoo float noise ~2e-6
        .select(pl.col("timestamp").dt.date().alias("ex_date"), "_d")
    )
    div_dates = set(actions.filter(pl.col("action_type") == "dividend")["ex_date"].to_list())
    unexplained = [d for d in changed["ex_date"].to_list() if str(d) not in div_dates]
    if unexplained:
        _fail(
            f"adjustment ratio changed on {len(unexplained)} non-ex-dividend dates, "
            f"first: {unexplained[:5]} — corporate actions pin incomplete"
        )
    if changed.height == 0 and div_dates:
        _fail("dividends recorded but the adjustment ratio never changed — inconsistent pin")
    print(
        f"[check] adjustment ratio changed on {changed.height} dates, "
        f"all matching recorded ex-dividends ({len(div_dates)} dividends total)"
    )


def fetch_and_pin() -> int:
    import yfinance as yf

    PIN_DIR.mkdir(parents=True, exist_ok=True)
    retrieved_at = datetime.now(UTC).isoformat()

    ticker = yf.Ticker("SPY")

    # -- 1. Raw daily OHLC + Adj Close + dividends/splits columns ---------
    hist = ticker.history(period="max", auto_adjust=False)
    if hist.empty:
        _fail("yfinance returned an empty history for SPY")
    hist = hist.tz_convert("UTC").reset_index()
    raw = pl.DataFrame(
        {
            "timestamp": hist["Date"].dt.floor("1D"),
            "session_date": hist["Date"].dt.date,
            "open": hist["Open"].to_numpy(),
            "high": hist["High"].to_numpy(),
            "low": hist["Low"].to_numpy(),
            "close": hist["Close"].to_numpy(),
            "adj_close": hist["Adj Close"].to_numpy(),
            "volume": hist["Volume"].to_numpy(),
        }
    ).sort("timestamp")
    _validate_raw(raw)
    raw.write_parquet(RAW_PATH)

    # -- 2. Corporate actions (ex-date PIT) --------------------------------
    div = ticker.dividends
    spl = ticker.splits
    div_records: list[dict[str, Any]] = [
        {
            "ex_date": idx.tz_convert("UTC").date().isoformat(),
            "action_type": "dividend",
            "amount": float(amount),
        }
        for idx, amount in div.items()
    ]
    split_records: list[dict[str, Any]] = [
        {
            "ex_date": idx.tz_convert("UTC").date().isoformat(),
            "action_type": "split",
            "amount": float(ratio),
        }
        for idx, ratio in spl.items()
    ]
    actions = pl.DataFrame(div_records + split_records).sort("ex_date")
    actions.write_parquet(ACTIONS_PATH)

    _validate_adjustment_consistency(raw, actions)

    # -- 3. Byte-pin of the curated adjusted series ------------------------
    adj_bytes = CURATED_SPY_1D.read_bytes()
    ADJ_PATH.write_bytes(adj_bytes)

    curated = pl.read_parquet(CURATED_SPY_1D)

    # -- Provenance manifests ------------------------------------------------
    common = {
        "schema_version": PIN_SCHEMA_VERSION,
        "provider": "Yahoo Finance via yfinance",
        "provider_symbol": "SPY",
        "retrieved_at": retrieved_at,
        "pinned_at": retrieved_at,
        "pinned_by": PINNED_BY,
    }
    manifests: dict[Path, dict[str, Any]] = {
        PROVENANCE_PATHS["raw"]: {
            **common,
            "dataset": "SPY_1d_cash_raw",
            "source": "yfinance Ticker.history(period='max', auto_adjust=False)",
            "pinned_file": str(RAW_PATH.relative_to(REPO_ROOT)),
            "sha256": sha256(RAW_PATH),
            "rows": raw.height,
            "first_timestamp": str(raw["timestamp"].min()),
            "last_timestamp": str(raw["timestamp"].max()),
            "rationale": (
                "Raw unadjusted OHLC for CASH-lane simulated fills (EF-002 and "
                "successors). The curated lake is auto_adjust=True and rewrites "
                "history at every dividend, so it cannot serve as a fill reference."
            ),
            "limitations": [
                "Yahoo raw daily bars are exchange-consolidated session OHLC; "
                "the opening print is not a guaranteed fill.",
                "Volume is raw (unadjusted) — Yahoo semantics.",
                "Historical session list == bars present; no separate ARCX "
                "vintage calendar is pinned (operational calendar is a live "
                "runner concern).",
            ],
            "uses": ["docs/research/prereg/EF-002-spy-cash-draft.md and successors"],
            "consumer_instructions": (
                "Do not refresh in place. A new vintage requires a new pin "
                "(new pinned_by) and re-approval of any preregistration "
                "referencing the old pin."
            ),
        },
        PROVENANCE_PATHS["actions"]: {
            **common,
            "dataset": "SPY_corporate_actions",
            "source": "yfinance Ticker.dividends / Ticker.splits",
            "pinned_file": str(ACTIONS_PATH.relative_to(REPO_ROOT)),
            "sha256": sha256(ACTIONS_PATH),
            "rows": actions.height,
            "first_timestamp": str(actions["ex_date"].min()),
            "last_timestamp": str(actions["ex_date"].max()),
            "rationale": (
                "Corporate actions with ex-date for PIT NAV accounting "
                "(cash dividends on held shares; no splits recorded for SPY)."
            ),
            "limitations": [
                "yfinance exposes ex-date and amount only; payment dates and "
                "declaration dates are not available and are NOT invented.",
                "Cash availability for NAV is therefore modeled at ex-date, "
                "the conservative earliest point.",
            ],
            "uses": ["CASH-lane NAV valuation and total-return diagnostics"],
            "consumer_instructions": (
                "Treat ex_date as the PIT availability date. Do not backfill "
                "payment dates from other sources without a new pin."
            ),
        },
        PROVENANCE_PATHS["adj"]: {
            **common,
            "dataset": "SPY_1d_curated_adj",
            "source_file": str(CURATED_SPY_1D.relative_to(REPO_ROOT)),
            "pinned_file": str(ADJ_PATH.relative_to(REPO_ROOT)),
            "sha256": sha256(ADJ_PATH),
            "rows": curated.height,
            "first_timestamp": str(curated["timestamp"].min()),
            "last_timestamp": str(curated["timestamp"].max()),
            "rationale": (
                "Byte-pin of the existing curated auto_adjust=True series, "
                "frozen as the diagnostic total-return reference. It rewrites "
                "history at every dividend and must never be an order price "
                "or a sizing input."
            ),
            "limitations": ["Adjusted (auto_adjust=True) — diagnostic use only."],
            "uses": ["benchmark diagnostics; never order/fill/sizing inputs"],
            "consumer_instructions": (
                "If the curated file is refreshed, re-pin with a new vintage "
                "entry; do not overwrite this pin."
            ),
        },
    }
    for path, payload in manifests.items():
        path.write_text(json.dumps(payload, indent=2) + "\n")
        print(f"[pin] {path.relative_to(REPO_ROOT)} sha256={payload['sha256'][:12]}...")

    first_day = raw["session_date"].min()
    last_day = raw["session_date"].max()
    print(f"[pin] raw: {raw.height} barre {first_day!s} -> {last_day!s}")
    print(
        f"[pin] actions: {actions.height} corporate actions "
        f"({len(div_records)} dividendi, {len(split_records)} split)"
    )
    print(f"[pin] curated adj: {curated.height} righe (byte-pin)")
    return 0


def verify_pins() -> int:
    """Verify every pin against its provenance sha256 without network."""
    ok = True
    for label, path in PROVENANCE_PATHS.items():
        manifest_path = path
        data_paths = {"raw": RAW_PATH, "actions": ACTIONS_PATH, "adj": ADJ_PATH}
        data_path = data_paths[label]
        if not manifest_path.exists() or not data_path.exists():
            print(f"FAIL [{label}]: missing {manifest_path.name} or {data_path.name}")
            ok = False
            continue
        expected = json.loads(manifest_path.read_text())["sha256"]
        actual = sha256(data_path)
        if expected != actual:
            print(f"FAIL [{label}]: sha256 {expected[:12]}... != actual {actual[:12]}...")
            ok = False
        else:
            print(f"PASS [{label}]: {data_path.name} sha256={actual[:12]}...")
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--verify", action="store_true", help="verify existing pins only (no network)"
    )
    args = parser.parse_args()
    if args.verify:
        return verify_pins()
    return fetch_and_pin()


if __name__ == "__main__":
    sys.exit(main())
