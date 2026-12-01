from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest
from intel_contracts.vocab import NS_PER_MIN, NS_PER_SEC
from pyarrow.parquet import read_schema, write_table

from intel_bridge.price_provenance import price_schema, read_prices
from scripts import backfill_intel_intraday_yfinance as refresh


def _ns(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp()) * NS_PER_SEC


def _frame(*bars: tuple[str, float]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "timestamp": [datetime.fromisoformat(iso) for iso, _ in bars],
            "close": [value for _, value in bars],
        }
    )


@pytest.mark.parametrize(
    ("start", "session"),
    [
        ("2026-11-27T14:29:00+00:00", "PRE"),
        ("2026-11-27T17:59:00+00:00", "RTH"),  # early close at 13:00 EST
        ("2026-11-27T18:00:00+00:00", "POST"),
        ("2026-11-27T22:00:00+00:00", "CLOSED"),
        ("2026-11-26T15:00:00+00:00", "CLOSED"),  # Thanksgiving
        ("2026-11-28T15:00:00+00:00", "CLOSED"),  # Saturday
        ("2026-03-09T13:30:00+00:00", "RTH"),  # after DST change
    ],
)
def test_effective_close_and_us_session_use_the_pinned_calendar(start: str, session: str) -> None:
    end = _ns(start) + NS_PER_MIN
    [row] = refresh._clean_frame(
        _frame((start, 100.5)),
        "NVDA",
        "1m",
        fetch_ts_ns=end + NS_PER_SEC,
        equity_sessions=refresh.EquitySessions.read(refresh.DEFAULT_CALENDAR),
    )
    assert row.ts_ns == end and row.availability_ns == end + NS_PER_SEC
    assert row.ticker == "NVDA" and row.price == 100.5
    assert row.session == session and row.bar_final
    assert row.feed == "yfinance_intraday" and not row.synthetic and not row.executable
    assert row.calendar == "US_RTH_EXT_V1" and row.venue_track == "DIRECT_EQUITY_ETF"


def test_crypto_spot_bar_is_provisional_until_after_the_effective_close() -> None:
    start = "2026-11-28T15:00:00+00:00"
    end = _ns(start) + 5 * NS_PER_MIN
    [row] = refresh._clean_frame(
        _frame((start, 100.5)), "BTC-USD", "5m", fetch_ts_ns=end, equity_sessions=None
    )
    assert row.session == "CRYPTO_24_7" and row.venue_track == "CRYPTO_SPOT"
    assert row.ts_ns == row.availability_ns == end and not row.bar_final
    assert not row.executable
    with pytest.raises(ValueError, match="not executable"):
        replace(row, executable=True)


def test_price_refresh_rejects_unzoned_times_and_uncovered_equity_year() -> None:
    sessions = refresh.EquitySessions.read(refresh.DEFAULT_CALENDAR)
    with pytest.raises(ValueError, match="timezone"):
        refresh._clean_frame(
            pl.DataFrame({"timestamp": [datetime(2026, 11, 30, 15)], "close": [100.5]}),
            "NVDA",
            "1m",
            fetch_ts_ns=_ns("2026-11-30T15:10:00+00:00"),
            equity_sessions=sessions,
        )
    with pytest.raises(ValueError, match="coverage unavailable"):
        refresh._clean_frame(
            _frame(("2029-01-02T15:00:00+00:00", 101.0)),
            "NVDA",
            "1m",
            fetch_ts_ns=_ns("2029-01-02T15:10:00+00:00"),
            equity_sessions=sessions,
        )


async def test_refresh_retains_first_final_price_and_does_not_backdate_finality(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    starts = ["2026-11-30T14:30:00+00:00", "2026-11-30T14:31:00+00:00"]
    batches = iter(
        [
            _frame((starts[0], 100.5), (starts[1], 101.5)),
            _frame((starts[0], 101.0), (starts[1], 102.0)),
        ]
    )
    stamps = [_ns(starts[1]) + 20 * NS_PER_SEC, _ns(starts[1]) + 80 * NS_PER_SEC]
    clock = iter(stamps).__next__

    class FakeSource:
        async def fetch_history(self, ticker: str, **kwargs: object) -> pl.DataFrame:
            assert ticker == "NVDA" and kwargs == {
                "period": "5d",
                "interval": "1m",
                "auto_adjust": False,
                "prepost": True,
            }
            return next(batches)

    monkeypatch.setattr(refresh, "yfinanceSource", FakeSource)
    path = tmp_path / "NVDA_1m.parquet"
    assert (await refresh.refresh(["NVDA"], ["1m"], tmp_path, "5d", clock_ns=clock))["ok"]
    first, provisional = read_prices(path)
    assert first.bar_final and not provisional.bar_final
    assert provisional.availability_ns == provisional.ts_ns
    assert (await refresh.refresh(["NVDA"], ["1m"], tmp_path, "5d", clock_ns=clock))["ok"]
    assert read_schema(path).equals(price_schema())
    preserved, final = read_prices(path)
    assert (
        preserved == first and preserved.price == 100.5 and preserved.availability_ns == stamps[0]
    )
    assert final.bar_final and final.price == 102.0 and final.availability_ns == stamps[1]
    assert final.ts_ns == provisional.ts_ns and not final.executable


@pytest.mark.parametrize(
    ("field", "bad_value", "message"),
    [
        ("feed", None, "str"),
        ("ts_ns", 1.5, "type"),
        ("availability_ns", 0, "availability"),
        ("executable", True, "not executable"),
    ],
)
def test_reader_rejects_invalid_pit_input(
    tmp_path: Path, field: str, bad_value: object, message: str
) -> None:
    import pyarrow as pa

    document = {
        "ticker": "NVDA",
        "ts_ns": 1_000,
        "price": 100.5,
        "feed": "yfinance_intraday",
        "venue": "YAHOO_US_EQUITY_AGGREGATE",
        "venue_track": "DIRECT_EQUITY_ETF",
        "calendar": "US_RTH_EXT_V1",
        "session": "RTH",
        "availability_ns": 1_010,
        "bar_final": True,
        "synthetic": False,
        "executable": False,
    }
    document[field] = bad_value
    path = tmp_path / "invalid.parquet"
    # Write independently of write_prices() to exercise the consumer-side guard.
    schema = None
    if field == "feed":
        schema = pa.schema([f.with_nullable(True) for f in price_schema()])
    write_table(pa.Table.from_pylist([document], schema=schema), path)
    with pytest.raises(ValueError, match=message):
        list(read_prices(path))


async def test_legacy_parquet_is_not_silently_relabelled_or_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def history(_ticker: str, **_kwargs: object) -> pl.DataFrame:
        return _frame(("2026-11-30T15:00:00+00:00", 101.0))

    class FakeSource:
        fetch_history = staticmethod(history)

    monkeypatch.setattr(refresh, "yfinanceSource", FakeSource)
    path = tmp_path / "NVDA_1m.parquet"
    pl.DataFrame(
        {"Date": [datetime(2026, 11, 30, 15, tzinfo=UTC)], "Close": [100.0]}
    ).write_parquet(path)
    original = path.read_bytes()
    report = await refresh.refresh(
        ["NVDA"], ["1m"], tmp_path, "5d", clock_ns=lambda: _ns("2026-11-30T15:10:00+00:00")
    )
    assert report["ok"] is False and "PIT price schema" in str(report["failed"])
    assert path.read_bytes() == original
