"""Pure FX/Gold signals on closed, observed UTC trading sessions (no imputed prices)."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from typing import Final, Protocol

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from analytics.research.fx_dataset_v1 import (
    DISCOVERY_START,
    HOLDOUT_START,
    SYMBOLS,
    FxDiscovery,
    FxHoldoutAccessError,
)

type Matrix = NDArray[np.float64]
type Mask = NDArray[np.bool_]
type Clock = NDArray[np.int64]

PER_YEAR: Final = 252
MAJORS: Final = SYMBOLS[:7]
SAFE: Final = {"XAUUSD": 1.0, "USDJPY": -1.0, "USDCHF": -1.0}
HIGH_BETA: Final = ("AUDUSD", "NZDUSD", "AUDJPY", "GBPJPY", "XAGUSD")
_DOLLAR: Final = (-1.0, -1.0, 1.0, -1.0, 1.0, 1.0, -1.0)  # MAJORS order
START_HOUR: Final = int(DISCOVERY_START.timestamp() // 3600)
STOP_HOUR: Final = int(HOLDOUT_START.timestamp() // 3600)


@dataclass(frozen=True, slots=True)
class FxHourly:
    """Aligned UTC epoch hours, where finite prices are listed and active observations."""

    hours: Clock
    close: Matrix
    high: Matrix
    low: Matrix


def from_discovery(panel: FxDiscovery) -> FxHourly:
    """Adapt the pinned loader's 1h close-labelled, sparse rows, not parquet paths."""
    if panel.timeframe != "1h":
        raise ValueError("FX signals require the DISCOVERY 1h availability clock")
    bars = panel.bars
    ts = bars["ts"]
    minimum, maximum = ts.min(), ts.max()
    if (
        panel.holdout_files_opened != 0
        or panel.sealed_rows_seen != 0
        or (isinstance(maximum, datetime) and maximum >= HOLDOUT_START)
    ):
        raise FxHoldoutAccessError("sealed input is not a DISCOVERY panel")
    if not isinstance(minimum, datetime) or minimum < DISCOVERY_START or ts.null_count():
        raise ValueError("expected nonempty DISCOVERY bars")
    if bars.filter(~bars["symbol"].is_in(SYMBOLS)).height:
        raise ValueError("noncanonical FX symbol")
    if bars["source_hours"].null_count() or (bars["source_hours"] != 1).any():
        raise ValueError("expected raw 1h source observations")
    stamps = np.asarray(ts.dt.epoch("s").to_numpy(), dtype=np.int64)
    if np.any(stamps % 3600):
        raise ValueError("expected exact hourly closes")
    first, last = int(stamps.min() // 3600), int(stamps.max() // 3600)
    hours = np.arange(first, last + 1, dtype=np.int64)
    close, high, low = (np.full((hours.size, len(SYMBOLS)), np.nan) for _ in range(3))
    # Build the grid from listed_at and active_at semantics in bulk: there is no
    # price, even for marks, from a pre-listing or nonpositive-volume row.
    for col, symbol in enumerate(SYMBOLS):
        listing = panel.listings.get(symbol)
        if listing is None:
            continue
        part = bars.filter((bars["symbol"] == symbol) & bars["listed"] & bars["active"])
        part = part.filter(part["ts"] >= listing)
        indices = part["ts"].dt.epoch("s").to_numpy() // 3600 - first
        if np.unique(indices).size != indices.size:
            raise ValueError(f"duplicate active observation: {symbol}")
        c, h, low_values = part.select("close", "high", "low").to_numpy().T
        ok = np.isfinite(c) & np.isfinite(h) & np.isfinite(low_values)
        ok &= (low_values > 0.0) & (low_values <= c) & (c <= h)
        close[indices[ok], col] = c[ok]
        high[indices[ok], col] = h[ok]
        low[indices[ok], col] = low_values[ok]
    return FxHourly(hours, close, high, low)


def trading_dates(hours: Clock) -> Clock:
    """Date of the UTC interval ending at ``hours``; fold weekend prints into Monday."""
    dates = (hours - 1) // 24
    weekday = (dates + 3) % 7  # 1970-01-01 was Thursday.
    return np.where(weekday >= 5, dates + 7 - weekday, dates)


@dataclass(frozen=True, slots=True)
class FxFeatures:
    hours: Clock  # scheduled 00:00 UTC close of each observed weekday session
    close: Matrix
    high: Matrix
    low: Matrix
    peak_move_24h: Matrix


def _last_observed(prices: Matrix) -> Matrix:
    loc = np.where(np.isfinite(prices), np.arange(len(prices))[:, None], -1).max(axis=0)
    return np.where(loc >= 0, prices[loc, np.arange(prices.shape[1])], np.nan)


def daily_features(hourly: FxHourly, *, as_of_hour: int) -> FxFeatures:
    """Only release complete scheduled buckets. Weekends never add a lookback row.

    Friday ends at Saturday 00:00; reopening prints join the Monday session,
    which ends Tuesday 00:00. A session with no active quote is not a trading day.
    The shock feature uses exact 24-hour endpoints (no weekend bridging).
    """
    use = int(np.searchsorted(hourly.hours, as_of_hour, side="right"))
    dates = trading_dates(hourly.hours[:use])
    if not use:
        empty = hourly.close[:0].copy()
        return FxFeatures(dates, empty, empty.copy(), empty.copy(), empty.copy())
    boundaries = np.r_[0, np.flatnonzero(np.diff(dates)) + 1, use]
    price = hourly.close[:use]
    move = np.full_like(price, np.nan)
    move[24:] = np.abs(price[24:] / price[:-24] - 1.0)
    times: list[int] = []
    closes: list[Matrix] = []
    highs: list[Matrix] = []
    lows: list[Matrix] = []
    shocks: list[Matrix] = []
    for start, end in pairwise(boundaries):
        close_hour = (int(dates[start]) + 1) * 24
        if close_hour > as_of_hour:
            break
        c = _last_observed(price[start:end])
        if not np.isfinite(c).any():
            continue
        times.append(close_hour)
        closes.append(c)
        highs.append(
            np.max(np.where(np.isfinite(price[start:end]), hourly.high[start:end], -np.inf), axis=0)
        )
        lows.append(
            np.min(np.where(np.isfinite(price[start:end]), hourly.low[start:end], np.inf), axis=0)
        )
        shocks.append(
            np.max(np.where(np.isfinite(move[start:end]), move[start:end], -np.inf), axis=0)
        )

    def stack(rows: list[Matrix]) -> Matrix:
        result = np.stack(rows) if rows else np.empty_like(price[:0])
        return np.where(np.isfinite(result), result, np.nan)

    return FxFeatures(
        np.asarray(times, dtype=np.int64), stack(closes), stack(highs), stack(lows), stack(shocks)
    )


@dataclass(frozen=True, slots=True)
class FxSignal:
    weights: Matrix
    force_flat: Mask  # a protective exit may bypass the no-trade band, not liquidity


class SignalBuilder(Protocol):
    def __call__(self, features: FxFeatures, params: Mapping[str, float], /) -> FxSignal: ...


def _days(params: Mapping[str, float], name: str, minimum: int = 1) -> int:
    value = params[name]
    if not math.isfinite(value) or int(value) != value or not minimum <= value <= 252:
        raise ValueError(f"{name} must be an integer in [{minimum}, 252]")
    return int(value)


def _rolling_moves(features: FxFeatures, days: int, *, logs: bool = False) -> Matrix:
    out = np.full_like(features.close, np.nan)
    for col, values in enumerate(features.close.T):
        valid = np.flatnonzero(np.isfinite(values) & (values > 0.0))
        gross = values[valid[days:]] / values[valid[:-days]]
        out[valid[days:], col] = np.log(gross) if logs else gross - 1.0
    return out


def _daily_vol(features: FxFeatures, days: int, *, lag: bool = False) -> Matrix:
    """Full per-name windows in observed sessions; a resumed print includes its gap move."""
    returns = _rolling_moves(features, 1)
    out = np.full_like(returns, np.nan)
    for col, values in enumerate(returns.T):
        valid = np.flatnonzero(np.isfinite(values))
        vol = pd.Series(values[valid]).rolling(days, min_periods=days).std()
        out[valid, col] = vol.to_numpy()
    if lag:
        # Last estimate on/before yesterday, even if today's close is missing.
        return np.asarray(pd.DataFrame(out).ffill().shift(1).to_numpy(), dtype=np.float64)
    return out


def _divide(value: Matrix, scale: Matrix) -> Matrix:
    return np.divide(value, scale, out=np.full_like(value, np.nan), where=scale > 1e-12)


def _unit(raw: Matrix, active: Mask, veto: Mask | None = None) -> FxSignal:
    observed = np.where(active & np.isfinite(raw), raw, 0.0)
    gross = np.abs(observed).sum(axis=1, keepdims=True)
    weights = np.divide(observed, gross, out=np.zeros_like(observed), where=gross > 1e-12)
    return FxSignal(weights, np.zeros_like(active) if veto is None else veto)


def tsmom_vol_scaled(features: FxFeatures, params: Mapping[str, float]) -> FxSignal:
    """Directional trend, compressed and inverse-volatility-sized, not neutralized."""
    move = _rolling_moves(features, _days(params, "lookback_days"))
    vol = _daily_vol(features, _days(params, "vol_days", 2)) * math.sqrt(PER_YEAR)
    return _unit(_divide(np.tanh(_divide(move, vol) / 2.0), vol), np.isfinite(features.close))


def donchian_breakout_ts(features: FxFeatures, params: Mapping[str, float]) -> FxSignal:
    """Location inside a trailing (inclusive) high/low channel, with a central dead zone."""
    days = _days(params, "lookback_days", 2)
    relative = np.full_like(features.close, np.nan)
    for col, values in enumerate(features.close.T):
        valid = np.flatnonzero(np.isfinite(values))
        high = pd.Series(features.high[valid, col]).rolling(days, min_periods=days).max().to_numpy()
        low = pd.Series(features.low[valid, col]).rolling(days, min_periods=days).min().to_numpy()
        relative[valid, col] = 2.0 * _divide(values[valid] - low, high - low) - 1.0
    position = np.clip(relative, -1.0, 1.0)
    position[np.abs(position) < 0.25] = 0.0
    vol = _daily_vol(features, _days(params, "vol_days", 2)) * math.sqrt(PER_YEAR)
    return _unit(_divide(position, vol), np.isfinite(features.close))


def cs_fx_mean_reversion(features: FxFeatures, params: Mapping[str, float]) -> FxSignal:
    """Fade relative winners, except a shocked symbol, then neutralize surviving weights."""
    vol_days = _days(params, "vol_days", 2)
    vol = _daily_vol(features, vol_days)
    lagged = _daily_vol(features, vol_days, lag=True)
    sigma = params["shock_sigma"]
    if not math.isfinite(sigma) or sigma <= 0.0:
        raise ValueError("shock_sigma must be positive and finite")
    shocks = np.isfinite(lagged) & (features.peak_move_24h > np.maximum(1e-12, sigma * lagged))
    veto = shocks.copy()
    # At the shock session close, the decision is already for the NEXT session.
    # Veto that next holding session and the following four, retriggering on new shocks.
    for lag in range(1, 5):
        veto[lag:] |= shocks[:-lag]
    raw = -_divide(_rolling_moves(features, _days(params, "lookback_days")), vol)
    usable = ~veto & np.isfinite(raw) & np.isfinite(features.close)
    count = usable.sum(axis=1, keepdims=True)
    mean = np.where(usable, raw, 0.0).sum(axis=1, keepdims=True) / np.maximum(count, 1)
    return _unit(raw - mean, usable & (count >= 2), veto)


def metals_fx_risk_rotation(features: FxFeatures, params: Mapping[str, float]) -> FxSignal:
    """Seven-major volatility regime and gold relative to USD/high-beta trend.

    Expansion always uses the registered safe/anti-beta signs. Gold's relative
    momentum tilts the weight of the safe sleeve, never its direction. In calm
    conditions each reversed leg must also agree with its own trend.
    """
    fast = _days(params, "fast_vol_days", 2)
    slow = _days(params, "slow_vol_days", 2)
    if fast >= slow:
        raise ValueError("fast_vol_days must precede slow_vol_days")
    days = _days(params, "trend_days")
    majors = [SYMBOLS.index(name) for name in MAJORS]
    high_beta = [SYMBOLS.index(name) for name in HIGH_BETA]
    gold = SYMBOLS.index("XAUUSD")
    short_vol = _daily_vol(features, fast)[:, majors].mean(axis=1)
    long_vol = _daily_vol(features, slow)[:, majors].mean(axis=1)
    ratio = _divide(short_vol, long_vol)
    trend = _rolling_moves(features, days, logs=True)
    dollar = (trend[:, majors] * np.asarray(_DOLLAR)).mean(axis=1)
    beta = trend[:, high_beta].mean(axis=1)
    relative = trend[:, gold] - 0.5 * (dollar + beta)
    gold_risk = _daily_vol(features, slow)[:, gold] * math.sqrt(days)
    tilt = 1.0 + 0.5 * np.tanh(_divide(relative, gold_risk))
    ready = np.isfinite(ratio) & np.isfinite(tilt)
    risk_off = ratio > 1.0
    raw = np.zeros_like(features.close)
    for name, sign in (*SAFE.items(), *((name, -1.0) for name in HIGH_BETA)):
        col = SYMBOLS.index(name)
        size = tilt if name in SAFE else 1.0
        reverse_size = 1.0 / tilt if name in SAFE else 1.0
        agrees = -sign * trend[:, col] > 0.0
        raw[:, col] = np.where(risk_off, sign * size, np.where(agrees, -sign * reverse_size, 0.0))
    return _unit(raw, ready[:, None] & np.isfinite(features.close))


FAMILIES: Final[dict[str, SignalBuilder]] = {
    "tsmom_vol_scaled": tsmom_vol_scaled,
    "donchian_breakout_ts": donchian_breakout_ts,
    "cs_fx_mean_reversion": cs_fx_mean_reversion,
    "metals_fx_risk_rotation": metals_fx_risk_rotation,
}
