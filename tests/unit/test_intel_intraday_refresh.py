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


def test_refresh_merges_existing_parquet_without_duplicate_dates(tmp_path, monkeypatch) -> None:
    import asyncio
    from datetime import UTC, datetime

    import scripts.backfill_intel_intraday_yfinance as module

    output = tmp_path / "intraday"
    output.mkdir()
    existing = pl.DataFrame(
        {
            "Open": [90.0],
            "High": [91.0],
            "Low": [89.0],
            "Close": [90.5],
            "Volume": [10],
            "Date": [datetime(2026, 11, 28, 14, 30, tzinfo=UTC)],
            "Ticker": ["NVDA"],
        }
    )
    existing.write_parquet(output / "NVDA_1m.parquet")

    class FakeSource:
        async def fetch_history(self, ticker, *, period, interval):  # noqa: ARG002
            return pl.DataFrame(
                {
                    "timestamp": [
                        datetime(2026, 11, 28, 14, 30, tzinfo=UTC),
                        datetime(2026, 11, 28, 14, 31, tzinfo=UTC),
                    ],
                    "open": [100.0, 101.0],
                    "high": [101.0, 102.0],
                    "low": [99.0, 100.0],
                    "close": [100.5, 101.5],
                    "volume": [20, 30],
                }
            )

    monkeypatch.setattr(module, "yfinanceSource", lambda: FakeSource())
    report = asyncio.run(module.refresh(["NVDA"], ["1m"], output, "5d"))
    assert report["ok"] is True
    merged = pl.read_parquet(output / "NVDA_1m.parquet")
    assert merged.height == 2
    assert merged.filter(pl.col("Date").dt.minute() == 30)["Close"].item() == 100.5
