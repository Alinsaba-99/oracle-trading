"""Hermetic provider dispatch, normalization and parquet-cache tests."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import ccxt
import pandas as pd
import pytest
import yfinance as yf

from market.data_sources import DataFetcher


@pytest.fixture
def fetcher(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> DataFetcher:
    monkeypatch.setattr(DataFetcher, "DATA_DIR", tmp_path)
    return DataFetcher()


@pytest.fixture
def yahoo(monkeypatch: pytest.MonkeyPatch) -> Mock:
    result = pd.DataFrame(
        [[1.0, 3.0, 0.5, 2.0, 1000]],
        columns=pd.MultiIndex.from_tuples(
            [(name, "TEST") for name in ("Open", "High", "Low", "Close", "Volume")]
        ),
        index=pd.DatetimeIndex(["2026-01-05"], name="Date"),
    )
    download = Mock(return_value=result)
    monkeypatch.setattr(yf, "download", download)
    return download


@pytest.fixture
def binance(monkeypatch: pytest.MonkeyPatch) -> Mock:
    candles = Mock(return_value=[[1767571200000, 1.0, 3.0, 0.5, 2.0, 1000]])
    monkeypatch.setattr(ccxt, "binance", Mock(return_value=Mock(fetch_ohlcv=candles)))
    return candles


def test_yfinance_futures(fetcher: DataFetcher, yahoo: Mock) -> None:
    result = fetcher.yfinance_futures("ES", period="5d")
    yahoo.assert_called_once_with("ES=F", period="5d", interval="1d")
    assert result["Close"].tolist() == [2.0]
    pd.testing.assert_frame_equal(pd.read_parquet(fetcher.DATA_DIR / "ES_1d.parquet"), result)


def test_yfinance_equity(fetcher: DataFetcher, yahoo: Mock) -> None:
    result = fetcher.yfinance_equity("SPY", period="5d")
    yahoo.assert_called_once_with("SPY", period="5d", interval="1d")
    pd.testing.assert_frame_equal(pd.read_parquet(fetcher.DATA_DIR / "SPY_1d.parquet"), result)


def test_ccxt_crypto(fetcher: DataFetcher, binance: Mock) -> None:
    result = fetcher.ccxt_ohlcv("binance", "BTC/USDT", "1d", limit=10)
    binance.assert_called_once_with("BTC/USDT", timeframe="1d", limit=10)
    assert result["close"].tolist() == [2.0]
    pd.testing.assert_frame_equal(pd.read_parquet(fetcher.DATA_DIR / "BTC_USDT_1d.parquet"), result)


def test_unified_fetch_futures(fetcher: DataFetcher, yahoo: Mock) -> None:
    assert not fetcher.fetch("ES", period="5d").empty
    yahoo.assert_called_once_with("ES=F", period="5d", interval="1d")


def test_unified_fetch_crypto(fetcher: DataFetcher, binance: Mock) -> None:
    assert not fetcher.fetch("BTC/USDT").empty
    binance.assert_called_once_with("BTC/USDT", timeframe="1h", limit=500)
