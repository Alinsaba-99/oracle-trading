"""BL-PIN-SPY — unit tests for the CASH dataset pinning script.

Covers the pure validation logic: raw OHLC invariants and the
adjustment-vs-corporate-actions cross-check, on synthetic frames.
The network fetch path is intentionally not exercised here.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import polars as pl
import pytest

from tests.archived_scripts import import_research_script

pin_spy_cash = import_research_script("pin_spy_cash_datasets")
_fail = pin_spy_cash._fail
_validate_adjustment_consistency = pin_spy_cash._validate_adjustment_consistency
_validate_raw = pin_spy_cash._validate_raw


def _raw_frame(n: int = 10, corrupt: str | None = None) -> pl.DataFrame:
    base = datetime(2026, 1, 1)
    rows = []
    price = 100.0
    for i in range(n):
        ts = base + timedelta(days=i)
        rows.append(
            {
                "timestamp": ts,
                "session_date": ts.date(),
                "open": price - 0.5,
                "high": price + 1.0,
                "low": price - 1.0,
                "close": price,
                "adj_close": price / 1.5,
                "volume": 1_000_000.0,
            }
        )
        price += 1.0
    df = pl.DataFrame(rows)
    if corrupt == "null":
        df = df.with_columns(
            pl.when(pl.arange(0, n) == 3).then(None).otherwise(pl.col("close")).alias("close")
        )
    elif corrupt == "dup":
        df = pl.concat([df, df.head(1)])
    elif corrupt == "geometry":
        df = df.with_columns((pl.col("low") - 5).alias("high"))
    elif corrupt == "negative_volume":
        df = df.with_columns(
            pl.when(pl.arange(0, n) == 2).then(-1.0).otherwise(pl.col("volume")).alias("volume")
        )
    elif corrupt == "zero_price":
        df = df.with_columns(
            pl.when(pl.arange(0, n) == 2).then(0.0).otherwise(pl.col("open")).alias("open")
        )
    return df


def _actions_frame(ex_dates: list[date]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "ex_date": [d.isoformat() for d in ex_dates],
            "action_type": ["dividend"] * len(ex_dates),
            "amount": [0.5] * len(ex_dates),
        }
    )


class TestValidateRaw:
    def test_clean_frame_passes(self) -> None:
        _validate_raw(_raw_frame())

    def test_unsorted_fails(self) -> None:
        df = _raw_frame()
        df = df.reverse()
        with pytest.raises(SystemExit):
            _validate_raw(df)

    def test_null_fails(self) -> None:
        with pytest.raises(SystemExit):
            _validate_raw(_raw_frame(corrupt="null"))

    def test_duplicate_timestamp_fails(self) -> None:
        with pytest.raises(SystemExit):
            _validate_raw(_raw_frame(corrupt="dup"))

    def test_ohlc_geometry_violation_fails(self) -> None:
        with pytest.raises(SystemExit):
            _validate_raw(_raw_frame(corrupt="geometry"))

    def test_negative_volume_fails(self) -> None:
        with pytest.raises(SystemExit):
            _validate_raw(_raw_frame(corrupt="negative_volume"))

    def test_zero_price_fails(self) -> None:
        with pytest.raises(SystemExit):
            _validate_raw(_raw_frame(corrupt="zero_price"))


class TestAdjustmentCrossCheck:
    def test_dividend_aligned_change_passes(self, capsys: pytest.CaptureFixture[str]) -> None:
        df = _raw_frame()
        # Emulate one ex-dividend step mid-series: scale adj_close down.
        df = df.with_columns(
            pl.when(pl.col("timestamp") >= date(2026, 1, 5))
            .then(pl.col("adj_close") / 1.005)
            .otherwise(pl.col("adj_close"))
            .alias("adj_close")
        )
        _validate_adjustment_consistency(df, _actions_frame([date(2026, 1, 5)]))
        assert "all matching" in capsys.readouterr().out

    def test_unexplained_change_fails(self) -> None:
        df = _raw_frame()
        df = df.with_columns(
            pl.when(pl.col("timestamp") >= date(2026, 1, 5))
            .then(pl.col("adj_close") / 1.005)
            .otherwise(pl.col("adj_close"))
            .alias("adj_close")
        )
        with pytest.raises(SystemExit):
            _validate_adjustment_consistency(df, _actions_frame([date(2026, 1, 7)]))

    def test_dividends_without_any_ratio_change_fails(self) -> None:
        with pytest.raises(SystemExit):
            _validate_adjustment_consistency(_raw_frame(), _actions_frame([date(2026, 1, 5)]))

    def test_float_noise_below_threshold_ignored(self, capsys: pytest.CaptureFixture[str]) -> None:
        df = _raw_frame().with_columns(
            (pl.col("adj_close") * (1 + 1e-7)).alias("adj_close")  # below 1e-4 threshold
        )
        _validate_adjustment_consistency(df, _actions_frame([]))
        assert "all matching" in capsys.readouterr().out


def test_fail_helper_exits_two() -> None:
    with pytest.raises(SystemExit) as exc:
        _fail("boom")
    assert exc.value.code == 2
