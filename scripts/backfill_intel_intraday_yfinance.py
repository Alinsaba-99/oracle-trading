#!/usr/bin/env python3
"""Refresh Yahoo intraday PIT price observations for Intel's study view only.

Yahoo labels the start of a bar. We store the effective close, the actual
observation time, and a session from the versioned calendar, not an assumed
instantaneous historical publication. Use a new directory for legacy OHLCV files.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from hashlib import sha256
from pathlib import Path
from time import time_ns
from zoneinfo import ZoneInfo

import polars as pl
import yaml
from intel_contracts.vocab import NS_PER_MIN, NS_PER_SEC

from intel_bridge.price_provenance import (
    YAHOO_INTRADAY_FEED,
    PriceObservation,
    read_prices,
    write_prices,
)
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
DEFAULT_CALENDAR = (
    Path(__file__).resolve().parents[2] / "oracle-intel/config/calendars/sessions.yaml"
)
_INTERVALS = {"1m": NS_PER_MIN, "5m": 5 * NS_PER_MIN}
_SPOT_TICKERS = frozenset({"BTC-USD", "ETH-USD", "SOL-USD"})
_NY = ZoneInfo("America/New_York")
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


@dataclass(frozen=True, slots=True)
class EquitySessions:
    years: frozenset[int]
    holidays: frozenset[date]
    weekdays: dict[str, tuple[time, time]]
    early_closes: dict[date, tuple[time, time]]
    sha256: str

    @classmethod
    def read(cls, path: Path) -> EquitySessions:
        def window(value: object) -> tuple[time, time]:
            if (
                not isinstance(value, list)
                or len(value) != 1
                or not isinstance(pair := value[0], list)
                or len(pair) != 2
            ):
                raise ValueError("expected one US equity RTH window")
            start, end = map(time.fromisoformat, pair)
            if not time(4) < start < end <= time(16) or start.tzinfo or end.tzinfo:
                raise ValueError("US equity calendar hours are invalid")
            return start, end

        data = path.read_bytes()
        document = yaml.safe_load(data)
        spec = document["calendars"]["us_equity_rth"]
        years = spec["coverage_years"]
        if (
            document["schema_version"] != "v1"
            or spec["timezone"] != _NY.key
            or spec["requires_coverage"] is not True
            or not years
            or any(type(year) is not int for year in years)
        ):
            raise ValueError("expected covered New York equity calendar v1")
        weekdays = {day: window(w) for day, w in spec["weekdays"].items()}
        if set(weekdays) != set(_WEEKDAYS[:5]):
            raise ValueError("invalid US equity trading weekdays")
        return cls(
            frozenset(years),
            frozenset(date.fromisoformat(d) for d in spec["holidays"]),
            weekdays,
            {date.fromisoformat(d): window(w) for d, w in spec["early_closes"].items()},
            sha256(data).hexdigest(),
        )

    def session(self, ts_open_ns: int, ts_close_ns: int) -> str:
        # Minute-aligned labels and fixed 1m/5m intervals; do not classify a
        # closing instant at a session boundary as belonging to the next bar.
        start = datetime.fromtimestamp(ts_open_ns // NS_PER_SEC, tz=UTC).astimezone(_NY)
        end = datetime.fromtimestamp(ts_close_ns // NS_PER_SEC, tz=UTC).astimezone(_NY)
        day = start.date()
        if day.year not in self.years:
            raise ValueError("US equity calendar coverage unavailable")
        normal = self.weekdays.get(_WEEKDAYS[day.weekday()])
        if day != end.date() or day in self.holidays or normal is None:
            return "CLOSED"
        rth_open, rth_close = self.early_closes.get(day, normal)
        post_end = time(17) if day in self.early_closes else time(20)
        for name, left, right in (
            ("PRE", time(4), rth_open),
            ("RTH", rth_open, rth_close),
            ("POST", rth_close, post_end),
        ):
            if left <= start.time() < end.time() <= right:
                return name
        return "CLOSED"  # no single valid session covers the whole bar


def _continuous_session(_start_ns: int, _end_ns: int) -> str:
    return "CRYPTO_24_7"


def _clean_frame(
    frame: pl.DataFrame,
    ticker: str,
    interval: str,
    *,
    fetch_ts_ns: int,
    equity_sessions: EquitySessions | None,
) -> list[PriceObservation]:
    timestamp = next((name for name in ("Datetime", "timestamp") if name in frame.columns), None)
    if timestamp is None or not isinstance(dtype := frame.schema[timestamp], pl.Datetime):
        raise ValueError("Yahoo bar opens require a timezone-aware Datetime")
    if dtype.time_zone is None:
        raise ValueError("Yahoo bar opens cannot be missing their timezone")
    if type(fetch_ts_ns) is not int or fetch_ts_ns < 0:
        raise ValueError("Yahoo fetch completion must be epoch nanoseconds")
    session: Callable[[int, int], str]
    if ticker in DEFAULT_TICKERS and equity_sessions is not None:
        venue, track, calendar = "YAHOO_US_EQUITY_AGGREGATE", "DIRECT_EQUITY_ETF", "US_RTH_EXT_V1"
        session = equity_sessions.session
    elif ticker in _SPOT_TICKERS:
        # Yahoo spot must not be joined to an Intel perpetual futures contract.
        venue, track, calendar = "YAHOO_CRYPTO_SPOT_AGGREGATE", "CRYPTO_SPOT", "UTC_24_7_V1"
        session = _continuous_session
    else:
        raise ValueError("no reviewed Yahoo ticker/venue/calendar mapping")

    close = "close" if "close" in frame.columns else "Close"
    bars = frame.select(pl.col(timestamp).dt.epoch("ns"), pl.col(close).cast(pl.Float64))
    rows: dict[int, PriceObservation] = {}
    for ts_open_ns, price in bars.iter_rows():
        if price is None or not math.isfinite(price) or price <= 0:
            continue  # missing provider values are not observations
        if ts_open_ns is None or ts_open_ns % NS_PER_MIN or not 0 <= ts_open_ns <= fetch_ts_ns:
            raise ValueError("invalid Yahoo minute bar start")
        end_ns = ts_open_ns + _INTERVALS[interval]
        row = PriceObservation(
            ticker,
            end_ns,
            price,
            YAHOO_INTRADAY_FEED,
            venue,
            track,
            calendar,
            session(ts_open_ns, end_ns),
            max(end_ns, fetch_ts_ns),
            end_ns < fetch_ts_ns,
            False,
            False,
        )
        if end_ns in rows and row != rows[end_ns]:
            raise ValueError("conflicting Yahoo bars at the same timestamp")
        rows[end_ns] = row
    if not rows:
        raise ValueError("no valid Yahoo close observations")
    return [rows[ts] for ts in sorted(rows)]


def _merge_prices(path: Path, fresh: list[PriceObservation]) -> list[PriceObservation]:
    # Keep the first *final* observation and its actual availability. Overwriting
    # a later corrected close with an earlier timestamp leaks a revised value.
    rows: dict[int, PriceObservation] = {}
    for row in [*(read_prices(path) if path.is_file() else ()), *fresh]:
        if row.ticker != fresh[0].ticker or row.feed != YAHOO_INTRADAY_FEED:
            raise ValueError("file contains prices from an incompatible ticker or feed")
        old = rows.get(row.ts_ns)
        if old is None or (old.bar_final, -old.availability_ns) < (
            row.bar_final,
            -row.availability_ns,
        ):
            rows[row.ts_ns] = row
    return [rows[ts] for ts in sorted(rows)]


async def refresh(
    tickers: list[str],
    intervals: list[str],
    output: Path,
    period: str,
    *,
    calendar_path: Path = DEFAULT_CALENDAR,
    clock_ns: Callable[[], int] = time_ns,
) -> dict[str, object]:
    if not tickers or not intervals or set(intervals) - _INTERVALS.keys():
        raise ValueError("at least one ticker and only intervals 1m/5m are required")
    if set(tickers) - (set(DEFAULT_TICKERS) | _SPOT_TICKERS):
        raise ValueError("no reviewed Yahoo ticker/venue/calendar mapping")
    sessions = EquitySessions.read(calendar_path) if set(tickers) & set(DEFAULT_TICKERS) else None
    source = yfinanceSource()
    output.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    failed: dict[str, str] = {}
    for ticker in dict.fromkeys(tickers):
        for interval in dict.fromkeys(intervals):
            key = f"{ticker}_{interval}"
            try:
                frame = await source.fetch_history(
                    ticker,
                    period=period,
                    interval=interval,
                    auto_adjust=False,
                    prepost=ticker not in _SPOT_TICKERS,
                )
                fresh = _clean_frame(
                    frame, ticker, interval, fetch_ts_ns=clock_ns(), equity_sessions=sessions
                )
                path = output / f"{key}.parquet"
                rows = _merge_prices(path, fresh)
                write_prices(path, rows)
                written.append(f"{key}:{len(rows)}")
            except Exception as exc:  # one feed failure does not hide missing coverage
                failed[key] = f"{type(exc).__name__}: {exc}"
    return {
        "ok": not failed,
        "generated_at": datetime.now(UTC).isoformat(),
        "equity_calendar_sha256": sessions.sha256 if sessions is not None else None,
        "written": written,
        "failed": failed,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tickers", default=",".join(DEFAULT_TICKERS))
    parser.add_argument("--intervals", default="1m,5m")
    parser.add_argument(
        "--period", default="5d", help="Yahoo period; 1m must remain within retention"
    )
    parser.add_argument("--calendar", type=Path, default=DEFAULT_CALENDAR)
    parser.add_argument("--output", default="data/ohlcv_intraday/pit-v1")
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)
    try:
        report = asyncio.run(
            refresh(
                [x.strip() for x in args.tickers.split(",") if x.strip()],
                [x.strip() for x in args.intervals.split(",") if x.strip()],
                Path(args.output),
                args.period,
                calendar_path=args.calendar,
            )
        )
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as exc:
        parser.exit(2, f"Yahoo PIT refresh unavailable: {exc}\n")
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
