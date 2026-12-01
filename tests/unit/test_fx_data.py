"""Tests for the yfinance FX data adapter (offline — no network).

Operator-only live probe, not part of pytest: ``fetch_ohlcv("EURUSD", period="5d")``.
"""

from __future__ import annotations

import sys
from datetime import datetime
from types import ModuleType
from unittest.mock import Mock

import pandas as pd
import polars as pl
import pytest

from analytics.backtest.fx_data import (
    OHLCV_SCHEMA,
    YFINANCE_SYMBOL_MAP,
    _to_wide_ohlcv,
    fetch_ohlcv,
)


@pytest.fixture
def eurusd_prices() -> pd.DataFrame:
    # Reproduce yfinance's (Price, Ticker) MultiIndex columns.
    idx = pd.date_range("2026-07-10", periods=3, freq="D")
    cols = pd.MultiIndex.from_tuples(
        [
            ("Open", "EURUSD=X"),
            ("High", "EURUSD=X"),
            ("Low", "EURUSD=X"),
            ("Close", "EURUSD=X"),
            ("Volume", "EURUSD=X"),
        ]
    )
    return pd.DataFrame(
        [
            [1.10, 1.11, 1.09, 1.105, 0],
            [1.105, 1.12, 1.10, 1.115, 0],
            [1.115, 1.13, 1.11, 1.125, 0],
        ],
        index=idx,
        columns=cols,
    )


@pytest.fixture
def yf_download(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Replace the lazy provider import without loading yfinance or its caches."""
    download = Mock()
    provider = ModuleType("yfinance")
    provider.__dict__["download"] = download
    monkeypatch.setitem(sys.modules, "yfinance", provider)
    return download


class TestSymbolMap:
    def test_forex_pairs_mapped(self) -> None:
        assert YFINANCE_SYMBOL_MAP["EURUSD"] == "EURUSD=X"
        assert YFINANCE_SYMBOL_MAP["GBPUSD"] == "GBPUSD=X"

    def test_gold_and_indices_mapped(self) -> None:
        assert YFINANCE_SYMBOL_MAP["XAUUSD"] == "GC=F"
        assert YFINANCE_SYMBOL_MAP["NAS100"] == "^NDX"


class TestToWideOhlcv:
    def test_flattens_multiindex_like_yfinance(self, eurusd_prices: pd.DataFrame) -> None:
        wide = _to_wide_ohlcv(eurusd_prices)

        assert list(wide.columns) == list(OHLCV_SCHEMA.keys())
        assert wide.height == 3
        assert wide["close"].to_list() == [1.105, 1.115, 1.125]
        assert wide.schema["timestamp"] == pl.Datetime

    def test_empty_dataframe_returns_schema(self) -> None:
        df_pd = pd.DataFrame(columns=["Open", "Close"]).set_index(pd.DatetimeIndex([]))
        wide = _to_wide_ohlcv(df_pd)
        assert wide.is_empty()
        assert list(wide.columns) == list(OHLCV_SCHEMA.keys())


class TestFetchOhlcv:
    def test_fetch_eurusd(self, yf_download: Mock, eurusd_prices: pd.DataFrame) -> None:
        yf_download.return_value = eurusd_prices.rename_axis("Date")

        df = fetch_ohlcv("EURUSD", period="5d")

        yf_download.assert_called_once_with("EURUSD=X", period="5d", interval="1d", progress=False)
        assert list(df.columns) == list(OHLCV_SCHEMA)
        assert df["timestamp"].to_list() == [datetime(2026, 7, day) for day in (10, 11, 12)]
        assert df["close"].to_list() == [1.105, 1.115, 1.125]

    @pytest.mark.parametrize("provider_result", [None, pd.DataFrame()], ids=["none", "empty"])
    def test_fetch_empty_date_range(
        self, yf_download: Mock, provider_result: pd.DataFrame | None
    ) -> None:
        yf_download.return_value = provider_result
        start, end = datetime(2026, 7, 10), datetime(2026, 7, 12)

        df = fetch_ohlcv("GC=F", start=start, end=end, interval="1h")

        yf_download.assert_called_once_with(
            "GC=F", start=start, end=end, interval="1h", progress=False
        )
        assert df.is_empty()
        assert df.schema == OHLCV_SCHEMA
