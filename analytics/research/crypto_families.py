"""Causal signal families for the G5 crypto discovery sprint.

Every builder is pure and lagged by construction: it receives feature matrices
whose row ``t`` is known at the close of bar ``t``, and returns target notional
weights for the bar that *starts* at ``t``.  A builder that reads row ``t``
therefore cannot leak ``t + 1`` -- and the engine still re-tests that claim
mechanically by perturbing the future and diffing the past bit for bit.

Missing prints stay missing.  The feature builder forward-fills a last observed
price only to mark a position, and keeps the return of a gapped bar ``NaN`` so
the portfolio stage can report the unobserved share instead of booking a zero.
"""

from __future__ import annotations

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
    return _as_matrix(frame.rolling(window, min_periods=max(2, window // 4)).std().to_numpy())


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


def build_features(
    *, bars: pl.DataFrame, funding: pl.DataFrame, listings: Mapping[str, datetime], hours: int
) -> Features:
    """Resample to the decision grid and align everything row by row."""
    grid = resample_klines(bars, hours=hours)
    symbols = tuple(sorted(listings))
    skeleton = grid.select("ts").unique().sort("ts")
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
    if funding.height:
        column_of = {symbol: index for index, symbol in enumerate(symbols)}
        row_of = {int(pd.Timestamp(stamp).value): index for index, stamp in enumerate(stamps)}
        grouped = funding.group_by(["ts", "symbol"]).agg(pl.col("rate").sum())
        for stamp, symbol, rate in zip(
            grouped["ts"].to_numpy(),
            grouped["symbol"].to_numpy(),
            grouped["rate"].to_numpy(),
            strict=True,
        ):
            row = row_of.get(int(pd.Timestamp(stamp).value))
            column = column_of.get(str(symbol))
            if row is not None and column is not None:
                settled[row, column] += float(rate)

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
    )


def _trailing(features: Features, hours: int) -> Matrix:
    """Funding paid by a long over the last ``hours`` of the grid."""
    return _rolling_sum(features.funding, hours)


def _risk_adjusted_momentum(features: Features, *, lookback: int, vol_window: int) -> Matrix:
    past = _lag(features.close, lookback)
    with np.errstate(invalid="ignore", divide="ignore"):
        move = features.close / past - 1.0
        vol = _rolling_std(features.returns, vol_window) * np.sqrt(365.0)
        score = np.divide(move, vol, out=np.full_like(move, np.nan), where=vol > 1e-9)
    return _as_matrix(score)


def funding_carry(features: Features, params: Mapping[str, float]) -> Matrix:
    """H1 -- long under-crowded funding, short the crowded long, dollar-neutral.

    Who loses: the leveraged long that pays an extreme rate to stay in a
    position they cannot hold without the carry turning tape-negative.
    """
    window = int(params.get("carry_hours", 24))
    vol_window = int(params.get("vol_hours", 720))
    with np.errstate(invalid="ignore", divide="ignore"):
        paid = _rolling_sum(features.funding, window)
        vol = _rolling_std(features.returns, vol_window) * np.sqrt(365.0)
        carry = np.divide(paid, vol, out=np.full_like(paid, np.nan), where=vol > 1e-9)
    score = -_cross_section_zscore(carry)
    return _unit_gross(np.where(features.listed, score, 0.0))


def cross_sectional_momentum(features: Features, params: Mapping[str, float]) -> Matrix:
    """H2 -- risk-adjusted momentum, long entries vetoed by crowded funding."""
    lookback = int(params.get("lookback_hours", 720))
    vol_window = int(params.get("vol_hours", 720))
    high = float(params.get("funding_hi", 0.9))
    low = float(params.get("funding_lo", 0.1))
    rank = _row_percentile(_trailing(features, 24))
    score = _cross_section_zscore(
        _risk_adjusted_momentum(features, lookback=lookback, vol_window=vol_window)
    )
    score = np.where((score > 0.0) & (rank > high), 0.0, score)
    score = np.where((score < 0.0) & (rank < low), 0.0, score)
    return _unit_gross(np.where(features.listed, score, 0.0))


def shock_reversal(features: Features, params: Mapping[str, float]) -> Matrix:
    """H3 -- fade volume-confirmed liquidation shocks for a few hours."""
    sigma = float(params.get("shock_sigma", 3.0))
    vol_window = int(params.get("vol_hours", 24))
    volume_window = int(params.get("volume_hours", 168))
    volume_mult = float(params.get("volume_mult", 5.0))
    hold = int(params.get("hold_hours", 6))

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
    """H4 -- carry weighted up in calm tape, momentum cut in a vol shock.

    The regime is the *expanding* percentile of the basket's own realized
    volatility: every label at ``t`` is computed from data at or before ``t``,
    so no fit can see the sample it is applied to.
    """
    window = int(params.get("regime_hours", 720))
    calm_threshold = float(params.get("calm_threshold", 0.7))
    carry_share = float(params.get("calm_carry", 0.5))
    returns = np.nan_to_num(features.returns)
    basket = pd.Series(np.nanmean(np.where(features.listed, returns, np.nan), axis=1))
    realized = basket.rolling(window, min_periods=window // 4).std().to_numpy()
    percentile = pd.Series(realized).expanding(min_periods=window).rank(pct=True).to_numpy()
    calm = np.nan_to_num(percentile, nan=0.0) < calm_threshold

    carry = funding_carry(features, params)
    momentum = cross_sectional_momentum(features, params)
    carry_tilt = np.where(calm, carry_share, 1.0 - carry_share / 2.0)[:, None]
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
    "funding_carry": funding_carry,
    "funding_filtered_momentum": cross_sectional_momentum,
    "shock_reversal": shock_reversal,
    "regime_ensemble": regime_ensemble,
    "bounded_ga": composite,
}

__all__ = [
    "FAMILIES",
    "Features",
    "SignalBuilder",
    "build_features",
    "composite",
    "cross_sectional_momentum",
    "funding_carry",
    "regime_ensemble",
    "shock_reversal",
]
