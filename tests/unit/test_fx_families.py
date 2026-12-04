"""Synthetic bars for every FX mechanism; no canonical market data."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest
from numpy.testing import assert_allclose, assert_array_equal

from analytics.research.fx_dataset_v1 import SYMBOLS, FxDiscovery
from analytics.research.fx_families import (
    FAMILIES,
    HIGH_BETA,
    SAFE,
    FxFeatures,
    FxHourly,
    cs_fx_mean_reversion,
    daily_features,
    donchian_breakout_ts,
    from_discovery,
    metals_fx_risk_rotation,
    tsmom_vol_scaled,
)

_START = datetime(2015, 1, 5, tzinfo=UTC)
_HOUR = int(_START.timestamp() // 3600)


def _fx_hours(weeks: int = 8) -> FxHourly:
    hours = _HOUR + np.arange(weeks * 168 + 1, dtype=np.int64)
    dates = (hours - 1 - _HOUR) // 24
    rng = np.random.default_rng(861)
    close = np.exp(rng.normal(0.0, 0.001, (len(hours), len(SYMBOLS))).cumsum(axis=0))
    close[(dates % 7 >= 5) & ~((dates % 7 == 6) & (hours % 24 >= 22))] = np.nan
    close[:169, 12] = np.nan  # Late listing.
    close[260:404, 3] = np.nan  # Multi-session quote gap.
    return FxHourly(hours, close, close * 1.003, close * 0.997)


@pytest.mark.parametrize(
    ("name", "params"),
    [
        ("tsmom_vol_scaled", {"lookback_days": 5.0, "vol_days": 6.0}),
        ("donchian_breakout_ts", {"lookback_days": 7.0, "vol_days": 8.0}),
        ("cs_fx_mean_reversion", {"lookback_days": 3.0, "vol_days": 6.0, "shock_sigma": 4.0}),
        (
            "metals_fx_risk_rotation",
            {"fast_vol_days": 3.0, "slow_vol_days": 8.0, "trend_days": 4.0},
        ),
    ],
)
def test_prefix_invariance_on_sparse_hourly_data(name: str, params: dict[str, float]) -> None:
    raw = _fx_hours()
    all_days = daily_features(raw, as_of_hour=int(raw.hours[-1]))
    whole = FAMILIES[name](all_days, params)
    for cutoff in (89, 168, 271, 694, 991):
        piece = FxHourly(
            raw.hours[:cutoff], raw.close[:cutoff], raw.high[:cutoff], raw.low[:cutoff]
        )
        prefix = daily_features(piece, as_of_hour=int(piece.hours[-1]))
        part = FAMILIES[name](prefix, params)
        n = len(prefix.hours)
        assert_array_equal(prefix.hours, all_days.hours[:n])
        assert_array_equal(part.weights, whole.weights[:n])
        assert_array_equal(part.force_flat, whole.force_flat[:n])
    assert np.isfinite(whole.weights).all()
    assert np.all(whole.weights[~np.isfinite(all_days.close)] == 0.0)
    gross = np.abs(whole.weights).sum(axis=1)
    assert (gross > 0.0).any()
    assert_allclose(gross[gross > 0.0], 1.0)


def test_weekend_observations_join_monday_without_extra_horizon_step() -> None:
    raw = _fx_hours(2)
    daily = daily_features(raw, as_of_hour=int(raw.hours[-1]))
    assert_array_equal((daily.hours - _HOUR) // 24, [1, 2, 3, 4, 5, 8, 9, 10, 11, 12])
    friday_end, monday_end = daily.hours[4:6]
    assert monday_end - friday_end == 72
    partial = daily_features(raw, as_of_hour=int(monday_end - 1))
    assert len(partial.hours) == 5
    assert_array_equal(partial.close[-1], daily.close[4])


def test_discovery_adapter_checks_listing_activity_and_missing_prices() -> None:
    timestamps = [_START + timedelta(hours=hour) for hour in (1, 2, 3, 5, 6)]
    bars = pl.DataFrame(
        {
            "ts": timestamps,
            "symbol": ["EURUSD"] * 5,
            "listed": [True, True, True, True, True],
            "active": [True, False, True, True, True],
            "source_hours": [1] * 5,
            "close": [1.0, 2.0, 3.0, float("nan"), 5.0],
            "high": [1.01, 2.02, 3.03, 4.04, 5.05],
            "low": [0.99, 1.98, 2.97, 3.96, 4.95],
        }
    )
    hourly = from_discovery(FxDiscovery(bars, {"EURUSD": timestamps[1]}, "1h", "0" * 64, "0" * 64))
    assert_array_equal(hourly.close[:, 0], [np.nan, np.nan, 3.0, np.nan, np.nan, 5.0])
    assert np.isnan(hourly.close[:, 1:]).all()


def _daily(close: np.ndarray) -> FxFeatures:
    return FxFeatures(
        _HOUR + 24 * np.arange(len(close), dtype=np.int64),
        close,
        close * 1.002,
        close * 0.998,
        np.zeros_like(close),
    )


def test_time_series_preserves_common_direction_and_donchian_dead_zone() -> None:
    t = np.arange(40)[:, None]
    close = np.exp(t * (0.001 + np.arange(len(SYMBOLS))[None, :] * 0.0001) + np.sin(t) * 0.0002)
    features = _daily(close)
    params = {"lookback_days": 5.0, "vol_days": 5.0}
    mom = tsmom_vol_scaled(features, params)
    assert (mom.weights[-1] > 0.0).all()
    assert mom.weights[-1].sum() == pytest.approx(1.0)
    momentum_channel = donchian_breakout_ts(features, params)
    assert (momentum_channel.weights[-1] > 0.0).all()
    widest = replace(features, high=np.full_like(close, 1.6), low=np.full_like(close, 0.6))
    assert_array_equal(donchian_breakout_ts(widest, params).weights[-1], 0.0)


def test_mean_reversion_neutral_after_five_trading_day_veto() -> None:
    rng = np.random.default_rng(370)
    prices = np.exp(rng.normal(0.0, 0.001, (50, len(SYMBOLS))).cumsum(axis=0))
    col = SYMBOLS.index("USDCHF")
    shock_row = 25
    prices[shock_row:, col] *= 1.2
    features = _daily(prices)
    features.peak_move_24h[shock_row, col] = 0.2
    signal = cs_fx_mean_reversion(
        features, {"lookback_days": 3.0, "vol_days": 20.0, "shock_sigma": 4.0}
    )
    assert_allclose(signal.weights.sum(axis=1), 0.0, atol=1e-13)
    assert_array_equal(
        np.flatnonzero(signal.force_flat[:, col]), np.arange(shock_row, shock_row + 5)
    )
    assert_array_equal(signal.weights[shock_row : shock_row + 5, col], 0.0)
    assert signal.weights[shock_row + 5, col] != 0.0
    assert np.all(np.abs(signal.weights[shock_row : shock_row + 5]).sum(axis=1) > 0.99)


def test_24h_feature_detects_intraday_retracement_with_no_forward_quotes() -> None:
    hours = _HOUR + np.arange(72, dtype=np.int64)
    price = np.ones((len(hours), len(SYMBOLS)))
    price[33, 0] = 1.2
    price[33 - 24, 1] = np.nan
    price[33, 1] = 1.2
    hourly = FxHourly(hours, price, price, price)
    features = daily_features(hourly, as_of_hour=_HOUR + 48)
    assert len(features.hours) == 2
    assert features.close[-1, 0] == 1.0
    assert features.peak_move_24h[-1, 0] == pytest.approx(0.2)
    assert features.peak_move_24h[-1, 1] == 0.0


def test_rotation_expansion_safe_versus_filtered_compression() -> None:
    t = np.arange(50)
    log_ret = 0.001 + np.where(t % 2, -0.0002, 0.0002)
    close = np.exp(
        np.cumsum(log_ret[:, None] * (1 + np.arange(len(SYMBOLS))[None, :] / 10), axis=0)
    )
    # A burst of large daily moves followed by a long, rising and quiet tape.
    close[25:28] *= np.array([1.12, 0.93, 1.08])[:, None]
    signal = metals_fx_risk_rotation(
        _daily(close), {"fast_vol_days": 3.0, "slow_vol_days": 20.0, "trend_days": 8.0}
    )
    for name, sign in SAFE.items():
        assert signal.weights[27, SYMBOLS.index(name)] * sign > 0.0
    for name in HIGH_BETA:
        assert signal.weights[27, SYMBOLS.index(name)] < 0.0
        assert signal.weights[34, SYMBOLS.index(name)] > 0.0
    assert signal.weights[34, SYMBOLS.index("XAUUSD")] == 0.0  # No short into a rising gold trend.
