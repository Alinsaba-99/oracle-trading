"""Causal signal families for the G5 crypto discovery sprint.

Every builder is pure and lagged by construction: it receives feature matrices
whose row ``t`` is known at the close of bar ``t``, and returns target notional
weights to hold during bar ``t + 1``.  A builder that reads row ``t``
therefore cannot leak ``t + 1`` -- and the engine still re-tests that claim
mechanically by perturbing the future and diffing the past bit for bit.

Missing prints stay missing.  The feature builder forward-fills a last observed
price only to mark a position, and keeps the return of a gapped bar ``NaN`` so
the portfolio stage can report the unobserved share instead of booking a zero.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Protocol

import numpy as np
import pandas as pd
import polars as pl

from analytics.research.crypto_dataset import resample_klines

type Matrix = np.ndarray


class SignalBuilder(Protocol):
    """Features and frozen parameters in, unit weights out."""

    def __call__(self, features: Features, params: Mapping[str, float]) -> Matrix: ...


@dataclass(frozen=True, slots=True)
class FundingAlignment:
    total_settlements: int
    mapped_settlements: int
    unmapped_pre_bar_settlements: int
    unmapped_other_settlements: int
    mapped_absolute_rate_sum: float


@dataclass(frozen=True, slots=True)
class Features:
    """Aligned matrices: row is a decision bar, column is a symbol."""

    ts: np.ndarray
    symbols: tuple[str, ...]
    close: Matrix
    high: Matrix
    low: Matrix
    open: Matrix
    volume: Matrix
    quote_volume: Matrix
    funding: Matrix
    listed: Matrix
    bar_hours: int
    funding_alignment: FundingAlignment
    eligible: Matrix | None = None
    funding_known: Matrix | None = None

    @property
    def returns(self) -> Matrix:
        """Return ending at each bar; ``NaN`` on warm-up and on unobserved prints."""
        with np.errstate(invalid="ignore", divide="ignore"):
            return _as_matrix(self.close / _lag(self.close, 1) - 1.0)


def _as_matrix(values: object) -> Matrix:
    """One place where pandas/numpy ``Any`` becomes a real typed matrix."""
    return np.asarray(values, dtype=np.float64)


def _lag(matrix: Matrix, steps: int) -> Matrix:
    """``out[t] = matrix[t - steps]``, truthful ``NaN`` for the warm-up."""
    out = np.full_like(matrix, np.nan)
    if steps <= 0:
        raise ValueError("lag must be positive")
    if steps < matrix.shape[0]:
        out[steps:] = matrix[:-steps]
    return out


def _forward_fill(matrix: Matrix) -> Matrix:
    """Causal last-observation carry, per column."""
    frame = pd.DataFrame(matrix)
    return _as_matrix(frame.ffill().to_numpy())


def _rolling_sum(matrix: Matrix, window: int) -> Matrix:
    frame = pd.DataFrame(matrix).fillna(0.0)
    return _as_matrix(frame.rolling(window, min_periods=window).sum().to_numpy())


def _rolling_std(matrix: Matrix, window: int) -> Matrix:
    frame = pd.DataFrame(matrix)
    return _as_matrix(
        frame.rolling(window, min_periods=min(window, max(2, window // 4))).std().to_numpy()
    )


def _rolling_max(matrix: Matrix, window: int) -> Matrix:
    return _as_matrix(pd.DataFrame(matrix).rolling(window, min_periods=window).max().to_numpy())


def _rolling_mean(matrix: Matrix, window: int) -> Matrix:
    return _as_matrix(pd.DataFrame(matrix).rolling(window, min_periods=window).mean().to_numpy())


def _expanding_percentile(series: np.ndarray) -> np.ndarray:
    """Rank of today's value inside everything observed up to today (in-fold)."""
    return _as_matrix(pd.Series(series).expanding(min_periods=20).rank(pct=True).to_numpy())


def _cross_section_zscore(matrix: Matrix, *, minimum: int = 4) -> Matrix:
    """Demean each row across the symbols actually observed there.

    Demeaning is done twice on purpose: clipping to three sigma is what tames a
    fat tail, and the second demean is what keeps a clipped row dollar-neutral
    instead of quietly drifting long.  A row with fewer than ``minimum``
    observations is refused (``NaN``) rather than ranked against itself.
    """
    observed = np.isfinite(matrix)
    count = observed.sum(axis=1, keepdims=True)
    safe = np.where(observed, matrix, 0.0)
    mean = np.divide(
        safe.sum(axis=1, keepdims=True), count, out=np.zeros_like(safe), where=count > 0
    )
    centred = np.where(observed, matrix - mean, 0.0)
    variance = np.divide(
        (centred * centred).sum(axis=1, keepdims=True),
        count,
        out=np.zeros_like(safe),
        where=count > 0,
    )
    spread = np.sqrt(variance)
    z = np.divide(centred, spread, out=np.zeros_like(centred), where=spread > 0)
    clipped = np.clip(z, -3.0, 3.0)
    count2 = count
    mean2 = np.divide(
        clipped.sum(axis=1, keepdims=True), count2, out=np.zeros_like(clipped), where=count2 > 0
    )
    balanced = np.where(observed, clipped - mean2, 0.0)
    return np.where(count >= minimum, balanced, 0.0)


def _row_percentile(matrix: Matrix) -> Matrix:
    """Cross-sectional percentile rank per row, ``NaN`` kept where unobserved."""
    frame = pd.DataFrame(matrix)
    return _as_matrix(frame.rank(axis=1, pct=True, na_option="keep").to_numpy())


def _unit_gross(weights: Matrix, *, gross: float = 1.0) -> Matrix:
    """Scale each row to ``gross`` while keeping zero rows at zero."""
    weights = np.nan_to_num(weights, nan=0.0)
    magnitude = np.nansum(np.abs(weights), axis=1, keepdims=True)
    scaled = np.divide(weights, magnitude, out=np.zeros_like(weights), where=magnitude > 0.0)
    return _as_matrix(scaled * gross)


def funding_observed(
    *, stamps: np.ndarray, settlement_hours: np.ndarray, intervals: np.ndarray, bar_hours: int
) -> np.ndarray:
    """All hours in a bucket must be covered by the last observed funding cadence."""
    hours = stamps.astype("datetime64[h]").astype(np.int64)[:, None] + np.arange(bar_hours)
    if not settlement_hours.size:
        return np.zeros(stamps.size, dtype=bool)
    last = np.searchsorted(settlement_hours, hours, side="right") - 1
    index = np.maximum(last, 0)
    covered = (last >= 0) & (hours < settlement_hours[index] + intervals[index])
    return np.asarray(covered.all(axis=1))


def build_features(
    *,
    bars: pl.DataFrame,
    funding: pl.DataFrame,
    listings: Mapping[str, datetime],
    hours: int,
    regular_grid: bool = False,
    track_funding_coverage: bool = False,
) -> Features:
    """Resample to the decision grid and align everything row by row."""
    grid = resample_klines(bars, hours=hours)
    symbols = tuple(sorted(listings))
    skeleton = grid.select("ts").unique().sort("ts")
    if regular_grid and skeleton.height:
        start, end = skeleton.row(0)[0], skeleton.row(-1)[0]
        skeleton = pl.DataFrame(
            {
                "ts": pl.datetime_range(
                    start, end, f"{hours}h", time_unit="ms", time_zone="UTC", eager=True
                )
            }
        )
    stamps = skeleton["ts"].to_numpy()
    width = len(symbols)
    dimensions = (len(stamps), width)

    def block(column: str) -> Matrix:
        values = np.full(dimensions, np.nan, dtype=np.float64)
        pivot = grid.pivot(index="ts", on="symbol", values=column, aggregate_function="last")
        pivot = pivot.join(skeleton, on="ts", how="right").sort("ts")
        positions = [index for index, symbol in enumerate(symbols) if symbol in pivot.columns]
        if positions:
            names = [symbols[index] for index in positions]
            chunk = _as_matrix(pivot.select(names).to_numpy())
            values[:, positions] = chunk
        return values

    close = block("close")
    listed = np.zeros(dimensions, dtype=bool)
    for index, symbol in enumerate(symbols):
        floor = np.datetime64(listings[symbol].astimezone(UTC).replace(tzinfo=None), "ms")
        listed[:, index] = stamps >= floor

    settled = np.zeros(dimensions, dtype=np.float64)
    column_of = {symbol: index for index, symbol in enumerate(symbols)}
    row_of = {
        int(stamp): index
        for index, stamp in enumerate(stamps.astype("datetime64[ms]").astype(np.int64))
    }
    bar_limits_ms = {
        symbol: (first, last)
        for symbol, first, last in bars.group_by("symbol")
        .agg(
            pl.col("ts").min().dt.epoch("ms").alias("first"),
            pl.col("ts").max().dt.epoch("ms").alias("last"),
        )
        .iter_rows()
    }
    step_ms = hours * 3_600_000
    mapped = pre_bar = 0
    # The bucket is open-labelled. Its settlements are known at its close.
    for ts_ms, symbol, rate in funding.select(
        pl.col("ts").dt.epoch("ms"), "symbol", "rate"
    ).iter_rows():
        column = column_of.get(symbol)
        limits = bar_limits_ms.get(symbol)
        if column is None or limits is None:
            continue
        first, last = limits
        if ts_ms < first:
            pre_bar += 1
            continue
        bucket_ms = ts_ms // step_ms * step_ms
        row = row_of.get(bucket_ms)
        # The funding print is independent of a missing symbol kline on the shared grid.
        if row is not None and (regular_grid or bucket_ms <= last):
            settled[row, column] += rate
            mapped += 1

    known = np.zeros(dimensions, dtype=bool) if track_funding_coverage else None
    if known is not None:
        for (symbol,), payments in funding.group_by("symbol"):
            if symbol in column_of:
                payments = payments.sort("ts")
                known[:, column_of[symbol]] = funding_observed(
                    stamps=stamps,
                    settlement_hours=payments["ts"]
                    .to_numpy()
                    .astype("datetime64[h]")
                    .astype(np.int64),
                    intervals=payments["interval_hours"].to_numpy(),
                    bar_hours=hours,
                )

    return Features(
        ts=stamps,
        symbols=symbols,
        close=close,
        high=block("high"),
        low=block("low"),
        open=block("open"),
        volume=block("volume"),
        quote_volume=block("quote_volume"),
        funding=settled,
        listed=listed,
        bar_hours=hours,
        funding_alignment=FundingAlignment(
            total_settlements=funding.height,
            mapped_settlements=mapped,
            unmapped_pre_bar_settlements=pre_bar,
            unmapped_other_settlements=funding.height - mapped - pre_bar,
            mapped_absolute_rate_sum=float(np.abs(settled).sum()),
        ),
        funding_known=known,
    )


def _bars(hours_value: float, bar_hours: int) -> int:
    return max(1, round(hours_value / bar_hours))


def _risk_adjusted_momentum(features: Features, *, lookback: int, vol_window: int) -> Matrix:
    past = _lag(features.close, lookback)
    with np.errstate(invalid="ignore", divide="ignore"):
        move = features.close / past - 1.0
        vol = _rolling_std(features.returns, vol_window) * math.sqrt(8760.0 / features.bar_hours)
        score = np.divide(move, vol, out=np.full_like(move, np.nan), where=vol > 1e-9)
    return _as_matrix(score)


def funding_carry(features: Features, params: Mapping[str, float]) -> Matrix:
    """H1 -- long under-crowded funding, short the crowded long, dollar-neutral.

    Who loses: the leveraged long that pays an extreme rate to stay in a
    position they cannot hold without the carry turning tape-negative.
    """
    window = _bars(params.get("carry_hours", 24), features.bar_hours)
    vol_window = _bars(params.get("vol_hours", 720), features.bar_hours)
    with np.errstate(invalid="ignore", divide="ignore"):
        paid = _rolling_sum(features.funding, window)
        vol = _rolling_std(features.returns, vol_window) * math.sqrt(8760.0 / features.bar_hours)
        carry = np.divide(paid, vol, out=np.full_like(paid, np.nan), where=vol > 1e-9)
    score = -_cross_section_zscore(carry)
    return _unit_gross(np.where(features.listed, score, 0.0))


def cross_sectional_momentum(features: Features, params: Mapping[str, float]) -> Matrix:
    """H2 -- risk-adjusted momentum, long entries vetoed by crowded funding."""
    lookback = _bars(params.get("lookback_hours", 720), features.bar_hours)
    vol_window = _bars(params.get("vol_hours", 720), features.bar_hours)
    high = float(params.get("funding_hi", 0.9))
    low = float(params.get("funding_lo", 0.1))
    rank = _row_percentile(_rolling_sum(features.funding, _bars(24, features.bar_hours)))
    score = _cross_section_zscore(
        _risk_adjusted_momentum(features, lookback=lookback, vol_window=vol_window)
    )
    score = np.where((score > 0.0) & (rank > high), 0.0, score)
    score = np.where((score < 0.0) & (rank < low), 0.0, score)
    return _unit_gross(np.where(features.listed, score, 0.0))


def _neutralize_active(weights: Matrix, active: np.ndarray) -> Matrix:
    """Recenter only eligible symbols, then normalize gross."""
    selected = np.where(active, weights, 0.0)
    count = active.sum(axis=1, keepdims=True)
    mean = np.divide(
        selected.sum(axis=1, keepdims=True), count, out=np.zeros_like(selected), where=count > 0
    )
    centered = np.where(active, selected - mean, 0.0)
    residual = centered.sum(axis=1, keepdims=True)
    centered = centered - np.where(active, residual / np.maximum(count, 1), 0.0)
    return _unit_gross(centered)


def _veto_and_neutralize(features: Features, raw: Matrix, params: Mapping[str, float]) -> Matrix:
    high = params.get("funding_hi", 0.9)
    low = params.get("funding_lo", 0.1)
    if not 0.0 <= low < high <= 1.0:
        raise ValueError("funding veto requires 0 <= funding_lo < funding_hi <= 1")
    observed = _observed_universe(features)
    valid = observed & np.isfinite(raw)
    score = _cross_section_zscore(np.where(valid, raw, np.nan))
    window = _bars(24, features.bar_hours)
    trailing = _rolling_sum(features.funding, window)
    if features.funding_known is not None:
        complete = _rolling_sum(features.funding_known.astype(float), window) == window
        observed &= complete
        valid &= complete
        score = _cross_section_zscore(np.where(valid, raw, np.nan))
    rank = _row_percentile(np.where(observed, trailing, np.nan))
    veto = ((score > 0.0) & (rank > high)) | ((score < 0.0) & (rank < low))
    return _neutralize_active(score, valid & ~veto)


def funding_filtered_momentum_neutral(features: Features, params: Mapping[str, float]) -> Matrix:
    """Slow momentum, funding vetoed and dollar-neutral after the veto."""
    lookback = _bars(params.get("lookback_hours", 720), features.bar_hours)
    vol_window = _bars(params.get("vol_hours", 720), features.bar_hours)
    raw = _risk_adjusted_momentum(features, lookback=lookback, vol_window=vol_window)
    return _veto_and_neutralize(features, raw, params)


def slow_funding_carry(features: Features, params: Mapping[str, float]) -> Matrix:
    """Slow funding carry divided by realized volatility, strictly neutral."""
    carry_window = _bars(params.get("carry_hours", 72), features.bar_hours)
    vol_window = _bars(params.get("vol_hours", 720), features.bar_hours)
    paid = _rolling_sum(features.funding, carry_window)
    vol = _rolling_std(features.returns, vol_window) * math.sqrt(8760.0 / features.bar_hours)
    with np.errstate(invalid="ignore", divide="ignore"):
        score = -np.divide(paid, vol, out=np.full_like(paid, np.nan), where=vol > 1e-9)
    active = features.listed & np.isfinite(features.close) & np.isfinite(score)
    return _unit_gross(_cross_section_zscore(np.where(active, score, np.nan)))


def vol_breakout_cs(features: Features, params: Mapping[str, float]) -> Matrix:
    """Volatility-normalized multi-week channel position with funding veto."""
    window = _bars(params.get("lookback_hours", 336), features.bar_hours)
    vol_window = _bars(params.get("vol_hours", 720), features.bar_hours)
    ceiling = _rolling_max(features.high, window)
    floor = -_rolling_max(-features.low, window)
    width = ceiling - floor
    relative = np.divide(
        features.close - floor, width, out=np.full_like(width, np.nan), where=width > 0.0
    )
    position = np.clip(2.0 * relative - 1.0, -1.0, 1.0)
    vol = _rolling_std(features.returns, vol_window) * math.sqrt(8760.0 / features.bar_hours)
    score = np.divide(position, vol, out=np.full_like(position, np.nan), where=vol > 1e-9)
    return _veto_and_neutralize(features, score, params)


def _observed_universe(features: Features) -> Matrix:
    observed = features.listed & np.isfinite(features.close)
    return np.asarray(observed if features.eligible is None else observed & features.eligible)


def ts_mom_cs(features: Features, params: Mapping[str, float]) -> Matrix:
    """Cross-sectional volatility-scaled 30/45-day momentum."""
    lookback = _bars(params.get("lookback_hours", 720.0), features.bar_hours)
    vol_window = _bars(params.get("vol_hours", 720.0), features.bar_hours)
    raw = _risk_adjusted_momentum(features, lookback=lookback, vol_window=vol_window)
    valid = _observed_universe(features) & np.isfinite(raw)
    return _unit_gross(_cross_section_zscore(np.where(valid, raw, np.nan)))


def _btc_residuals(returns: Matrix, btc_column: int, window: int) -> Matrix:
    """Residual ending at t using beta fitted only on closed returns through t-1."""
    btc = returns[:, btc_column]
    market = pd.Series(btc)
    market_var = market.rolling(window).var(ddof=0).shift(1).to_numpy()[:, None]
    covariance = pd.DataFrame(returns).rolling(window).cov(market, ddof=0).shift(1).to_numpy()
    beta = np.divide(
        covariance, market_var, out=np.full_like(covariance, np.nan), where=market_var > 1e-12
    )
    return np.asarray(returns - beta * btc[:, None])


def idio_mom_btc_neutral_cs(features: Features, params: Mapping[str, float]) -> Matrix:
    """Rank vol-scaled idiosyncratic returns, without a BTC leg in the target."""
    if "BTCUSDT" not in features.symbols:
        return np.zeros_like(features.close)
    btc_column = features.symbols.index("BTCUSDT")
    window = _bars(params.get("beta_hours", 720.0), features.bar_hours)
    residual = _btc_residuals(features.returns, btc_column, window)
    lookback = _bars(params.get("lookback_hours", 720.0), features.bar_hours)
    residual_move = pd.DataFrame(residual).rolling(lookback, min_periods=lookback).sum().to_numpy()
    scale = _rolling_std(residual, lookback)
    score = np.divide(
        residual_move, scale, out=np.full_like(residual_move, np.nan), where=scale > 1e-12
    )
    score[:, btc_column] = np.nan
    active = _observed_universe(features) & np.isfinite(score)
    ranks = _row_percentile(np.where(active, score, np.nan))
    return _unit_gross(_cross_section_zscore(ranks))


def carry_crash_mask(features: Features) -> Matrix:
    """No longs in the worst 720h momentum quartile or without an observed trend."""
    trend = features.close / _lag(features.close, _bars(720.0, features.bar_hours)) - 1.0
    ranks = _row_percentile(np.where(_observed_universe(features), trend, np.nan))
    return np.asarray(~np.isfinite(ranks) | (ranks <= 0.25))


def carry_trend_filtered_cs(features: Features, params: Mapping[str, float]) -> Matrix:
    """Slow funding carry; balance the surviving long and short books separately."""
    carry_window = _bars(params.get("carry_hours", 336.0), features.bar_hours)
    vol_window = _bars(params.get("vol_hours", 720.0), features.bar_hours)
    paid = _rolling_sum(features.funding, carry_window)
    volatility = _rolling_std(features.returns, vol_window)
    score = np.divide(-paid, volatility, out=np.full_like(paid, np.nan), where=volatility > 1e-12)
    centered = _cross_section_zscore(np.where(_observed_universe(features), score, np.nan))
    long = np.where(carry_crash_mask(features), 0.0, np.maximum(centered, 0.0))
    short = np.minimum(centered, 0.0)
    long_sum = long.sum(axis=1, keepdims=True)
    short_sum = -short.sum(axis=1, keepdims=True)
    both = (long_sum > 0.0) & (short_sum > 0.0)
    # Scale the sides separately: recentering could resurrect a vetoed long.
    return np.asarray(
        np.divide(long, 2 * long_sum, out=np.zeros_like(long), where=both)
        + np.divide(short, 2 * short_sum, out=np.zeros_like(short), where=both)
    )


def shock_reversal(features: Features, params: Mapping[str, float]) -> Matrix:
    """H3 -- fade volume-confirmed liquidation shocks for a few hours."""
    sigma = float(params.get("shock_sigma", 3.0))
    vol_window = _bars(params.get("vol_hours", 24), features.bar_hours)
    volume_window = _bars(params.get("volume_hours", 168), features.bar_hours)
    volume_mult = float(params.get("volume_mult", 5.0))
    hold = _bars(params.get("hold_hours", 6), features.bar_hours)

    returns = np.nan_to_num(features.returns)
    vol = _rolling_std(np.nan_to_num(features.returns), vol_window)
    typical = (
        pd.DataFrame(features.volume)
        .rolling(volume_window, min_periods=volume_window)
        .median()
        .to_numpy()
    )
    large = np.abs(returns) > sigma * vol
    loud = features.volume > volume_mult * typical
    fade = np.where(large & loud, -np.sign(returns), 0.0)
    held = pd.DataFrame(fade).rolling(hold, min_periods=1).mean().to_numpy()
    return _unit_gross(np.nan_to_num(held) * np.where(features.listed, 1.0, 0.0))


def regime_ensemble(features: Features, params: Mapping[str, float]) -> Matrix:
    """H4 -- favor carry in calm tape and momentum in a vol shock.

    The regime is the *expanding* percentile of the basket's own realized
    volatility: every label at ``t`` is computed from data at or before ``t``,
    so no fit can see the sample it is applied to.
    """
    window = _bars(params.get("regime_hours", 720), features.bar_hours)
    calm_threshold = float(params.get("calm_threshold", 0.7))
    calm_carry = float(params.get("calm_carry", 0.7))
    if not 0.5 < calm_carry <= 1.0:
        raise ValueError("calm_carry must be in (0.5, 1.0]")
    returns = np.nan_to_num(features.returns)
    basket = pd.Series(np.nanmean(np.where(features.listed, returns, np.nan), axis=1))
    realized = basket.rolling(window, min_periods=max(1, window // 4)).std().to_numpy()
    percentile = pd.Series(realized).expanding(min_periods=window).rank(pct=True).to_numpy()
    calm = np.nan_to_num(percentile, nan=0.0) < calm_threshold

    carry = funding_carry(features, params)
    momentum = cross_sectional_momentum(features, params)
    carry_tilt = np.where(calm, calm_carry, 1.0 - calm_carry)[:, None]
    blend = carry_tilt * carry + (1.0 - carry_tilt) * momentum
    return _unit_gross(blend)


def composite(features: Features, params: Mapping[str, float]) -> Matrix:
    """H5 -- the bounded GA genome: three weights, no more than four genes."""
    parts = (
        (max(0.0, float(params.get("carry_weight", 0.4))), funding_carry(features, params)),
        (
            max(0.0, float(params.get("momentum_weight", 0.4))),
            cross_sectional_momentum(features, params),
        ),
        (max(0.0, float(params.get("shock_weight", 0.2))), shock_reversal(features, params)),
    )
    total = sum(weight for weight, _ in parts)
    if total <= 0.0:
        return _unit_gross(np.zeros_like(features.close))
    blended = np.zeros_like(features.close)
    for weight, matrix in parts:
        blended += weight * matrix
    return _unit_gross(blended / total)


FAMILIES: Final[dict[str, SignalBuilder]] = {
    "ts_mom_cs": ts_mom_cs,
    "idio_mom_btc_neutral_cs": idio_mom_btc_neutral_cs,
    "carry_trend_filtered_cs": carry_trend_filtered_cs,
    "funding_carry": funding_carry,
    "funding_filtered_momentum": cross_sectional_momentum,
    "funding_filtered_momentum_neutral": funding_filtered_momentum_neutral,
    "slow_funding_carry": slow_funding_carry,
    "vol_breakout_cs": vol_breakout_cs,
    "shock_reversal": shock_reversal,
    "regime_ensemble": regime_ensemble,
    "bounded_ga": composite,
}

__all__ = [
    "FAMILIES",
    "Features",
    "SignalBuilder",
    "build_features",
    "carry_crash_mask",
    "carry_trend_filtered_cs",
    "composite",
    "cross_sectional_momentum",
    "funding_carry",
    "funding_filtered_momentum_neutral",
    "idio_mom_btc_neutral_cs",
    "regime_ensemble",
    "shock_reversal",
    "slow_funding_carry",
    "ts_mom_cs",
    "vol_breakout_cs",
]
