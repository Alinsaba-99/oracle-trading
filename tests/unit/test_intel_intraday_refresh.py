from __future__ import annotations

import polars as pl

from scripts.backfill_intel_intraday_yfinance import _clean_frame


def test_clean_frame_matches_eval_ohlcv_schema() -> None:
    frame = pl.DataFrame(
        {
            "timestamp": ["2026-11-29T14:30:00Z"],
            "open": [100.0],
            "high": [101.0],
            "low": [99.0],
            "close": [100.5],
            "volume": [123],
        }
    )
    result = _clean_frame(frame, "NVDA")
    assert result.columns == ["Open", "High", "Low", "Close", "Volume", "Date", "Ticker"]
    assert result["Ticker"].to_list() == ["NVDA"]
