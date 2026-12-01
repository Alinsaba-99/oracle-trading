"""Generate small, isolated fixtures in the ingestion lake's Parquet layout."""

from __future__ import annotations

from datetime import datetime, timedelta
from math import sin
from pathlib import Path

import polars as pl


def daily_bars(n: int, *, start: datetime) -> pl.DataFrame:
    """Deterministic rising/falling ES-like OHLCV, independent of any data file."""
    close = [4000.0 + 0.10 * i + 20.0 * sin(i / 9) + 5.0 * sin(i / 2.7) for i in range(n)]
    return pl.DataFrame(
        {
            "timestamp": [start + timedelta(days=i) for i in range(n)],
            "open": [c - 1.0 for c in close],
            "high": [c + 3.0 for c in close],
            "low": [c - 3.0 for c in close],
            "close": close,
            "volume": [1000.0 + (i % 23) * 20.0 for i in range(n)],
        }
    )


def write_normalized_partitions(
    lake_root: Path,
    bars: pl.DataFrame,
    *,
    symbol: str,
    timeframe: str = "1d",
    source: str = "synthetic-fixture",
) -> None:
    """Write monthly partitions with the same columns and UTC-naive time as ingestion."""
    base = lake_root / "normalized" / f"symbol={symbol}" / f"tf={timeframe}"
    frame = bars.with_columns(
        pl.col("timestamp").dt.replace_time_zone(None),
        pl.lit(symbol).alias("symbol"),
        pl.lit(source).alias("source"),
        pl.lit(timeframe).alias("timeframe"),
    )
    for (year, month), partition in frame.group_by(
        pl.col("timestamp").dt.year(), pl.col("timestamp").dt.month().alias("month")
    ):
        year_dir = base / f"year={year}"
        year_dir.mkdir(parents=True, exist_ok=True)
        partition.write_parquet(year_dir / f"month={month:02d}.parquet")
