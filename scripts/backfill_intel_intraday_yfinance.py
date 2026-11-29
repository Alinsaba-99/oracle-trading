#!/usr/bin/env python3
"""Refresh free Yahoo 1m/5m OHLCV for Intel Bridge markouts.

Yahoo's 1m retention is short (roughly seven days), so this is intentionally
an incremental daily refresh, not a historical backfill. It writes the same
capitalised OHLCV schema used by ``eval_intel_shadow_markout.py`` into
``data/ohlcv_intraday/<TICKER>_<interval>.parquet`` and never touches the
execution/risk path.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from market.sources.yfinance_source import yfinanceSource

DEFAULT_TICKERS = (
    "NVDA",
    "MSFT",
    "AMZN",
    "GOOGL",
    "META",
    "CRWD",
    "PANW",
    "NET",
    "SMH",
    "SOXX",
    "CIBR",
    "TLT",
    "XLE",
    "USO",
    "UNG",
    "GLD",
    "SPY",
    "QQQ",
)


def _clean_frame(frame: pl.DataFrame, ticker: str) -> pl.DataFrame:
    rename = {
        name: name.capitalize()
        for name in ("open", "high", "low", "close", "volume")
        if name in frame.columns
    }
    frame = frame.rename(rename)
    timestamp = (
        "Datetime"
        if "Datetime" in frame.columns
        else "Date"
        if "Date" in frame.columns
        else "timestamp"
    )
    if timestamp != "Date":
        frame = frame.rename({timestamp: "Date"})
    required = ["Open", "High", "Low", "Close", "Volume", "Date"]
    for name in required:
        if name not in frame.columns:
            frame = frame.with_columns(pl.lit(None).cast(pl.Float64).alias(name))
    return (
        frame.select(required)
        .with_columns(pl.lit(ticker).alias("Ticker"))
        .unique(subset=["Date"])
        .sort("Date")
    )


async def refresh(
    tickers: list[str], intervals: list[str], output: Path, period: str
) -> dict[str, object]:
    source = yfinanceSource()
    output.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    failed: dict[str, str] = {}
    for ticker in tickers:
        for interval in intervals:
            key = f"{ticker}_{interval}"
            try:
                frame = await source.fetch_history(ticker, period=period, interval=interval)
                clean = _clean_frame(frame, ticker)
                path = output / f"{key}.parquet"
                # Yahoo's 1m retention is rolling. Preserve older bars from
                # previous daily runs, then deduplicate by timestamp so day 1
                # is not lost on day 8 and overlapping refreshes are safe.
                if path.is_file():
                    existing = pl.read_parquet(path)
                    clean = (
                        pl.concat([existing, clean], how="diagonal_relaxed")
                        .unique(subset=["Date"], keep="last")
                        .sort("Date")
                    )
                clean.write_parquet(path)
                written.append(f"{key}:{clean.height}")
            except Exception as exc:  # one ticker never blocks the refresh
                failed[key] = f"{type(exc).__name__}: {exc}"
    return {
        "ok": not failed,
        "generated_at": datetime.now(UTC).isoformat(),
        "written": written,
        "failed": failed,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh Intel Bridge intraday Yahoo bars")
    parser.add_argument("--tickers", default=",".join(DEFAULT_TICKERS))
    parser.add_argument("--intervals", default="1m,5m")
    parser.add_argument(
        "--period", default="5d", help="Yahoo period; 1m must remain within retention"
    )
    parser.add_argument("--output", default="data/ohlcv_intraday")
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)
    report = asyncio.run(
        refresh(
            [x.strip() for x in args.tickers.split(",") if x.strip()],
            [x.strip() for x in args.intervals.split(",")],
            Path(args.output),
            args.period,
        )
    )
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
