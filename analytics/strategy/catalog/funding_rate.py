"""BL-718 / D2 — Crypto Funding Extremum carry factor (MoonDev ``fund_demand_bot``).

Distilled from the MoonDev *fund_demand_bot* script.  Perpetual-future
funding rates embed a market-imbalance premium: longs pay shorts when
funding is positive (market is over-leveraged long) and shorts pay
longs when funding is negative (market is over-leveraged short).  The
extremum carry factor trades the rare tails where that premium is
unusually large, betting on mean-reversion toward 0.

Spec verbatim from the BOM:

    unita:    percentuale annualizzata
              (BUG ORIGINALE CORRETTO: i -22/+14 del bot sono % annue,
               non per-period)
    long:     funding_8h <= -0.02%   (~ -22% annuo, coda rara)
    short:    funding_8h >= +0.013%  (~ +14% annuo, coda rara)
    funding_z: z-score rolling 60d del rate 8h (feature ML preferita)
    allineamento: reindex 1h, ffill dal settlement, shift(1) — MAI
                  interpolare (D1.3)
    soglie_preregistrate: long <= -20%/ann, short >= +25%/ann,
                  poi analisi di sensibilità (no grid optimization:
                  è data-snooping vietato da ADR-017)
    dati: Binance Vision fundingRate zip mensili 2020→ ($0, no key)
          fallback CCXT fetch_funding_rate_history paginate

**Bug fix.**  The original ``fund_demand_bot`` conflated per-period
funding with annualised funding.  This module fixes the unit error: the
canonical interface operates on **per-period (8h) raw rates** and
exposes an :func:`annualize_8h` helper that multiplies by 3 × 365 to
recover the canonical academic convention.  Pre-registered thresholds
(defaults) are in annualised percent to match the BOM.

**Availability.** Compute factors on raw settlement observations before
aligning to bars. A settlement can contribute only after its availability
timestamp, and only while fresh. This catalog fix leaves the historical
Sprint 2/2b runners and their recorded results as published.

References
----------
* Binance perpetual funding documentation (Binance Vision ``fundingRate``).
* MoonDev fund_demand_bot (transcript 2026-08, trading-os/knowledge).
* Deep-research synthesis 2026-08-15 §KB-11 (on-chain & derivatives).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import numpy as np
import polars as pl

# ── Canonical constants ────────────────────────────────────────────────────

#: Number of 8h funding settlements per day.
SETTLEMENTS_PER_DAY: int = 3

#: Trading days per year used to annualize funding.
TRADING_DAYS_PER_YEAR: int = 365

#: Annualization factor for 8h funding (3 × 365).
_ANNUALIZATION: int = SETTLEMENTS_PER_DAY * TRADING_DAYS_PER_YEAR  # = 1095

#: Pre-registered long threshold (annualized percent).  Negative = longs get paid.
DEFAULT_LONG_THRESHOLD_PCT_ANNUAL: float = -20.0

#: Pre-registered short threshold (annualized percent).  Positive = shorts get paid.
DEFAULT_SHORT_THRESHOLD_PCT_ANNUAL: float = 25.0

#: Default count of settlement observations (60 days at uninterrupted 8h cadence).
DEFAULT_ZSCORE_WINDOW: int = 180


# ── Result container ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class FundingExtremumResult:
    """Output of :func:`compute_funding_extremum`.

    Attributes
    ----------
    signals
        Polars DataFrame with columns ``date, funding_8h, funding_pct_ann,
        funding_z, signal, long_entry, short_entry``.  ``signal`` is in
        ``{-1, 0, +1}`` (-1=short entry, +1=long entry).
    params
        Echo of the input parameters.
    """

    signals: pl.DataFrame
    params: FundingExtremumParams


@dataclass(frozen=True)
class FundingExtremumParams:
    """Funding Extremum parameters. ``zscore_window`` counts settlement observations."""

    long_threshold_pct_annual: float = DEFAULT_LONG_THRESHOLD_PCT_ANNUAL
    short_threshold_pct_annual: float = DEFAULT_SHORT_THRESHOLD_PCT_ANNUAL
    zscore_window: int = DEFAULT_ZSCORE_WINDOW


# ── Public API ─────────────────────────────────────────────────────────────


def annualize_8h(funding_pct_8h: np.ndarray | pl.Series | float) -> np.ndarray | float:
    """Convert an 8h funding rate (percent) to annualised percent.

    The factor is ``3 settlements/day × 365 days/year = 1095`` and is the
    fix for the bug identified in DISTILL-BOM §D2 (the original bot was
    treating ``-22`` as per-period when it was already annualised).

    Parameters
    ----------
    funding_pct_8h
        Per-8h funding rate **in percent** (e.g. ``0.013`` means 0.013%
        per 8h, NOT 0.013 as a decimal).  Array-like accepted.
    """
    factor = _ANNUALIZATION
    if isinstance(funding_pct_8h, pl.Series):
        return funding_pct_8h * factor
    arr = np.asarray(funding_pct_8h, dtype=np.float64)
    return arr * factor


def deannualize_to_8h(funding_pct_annual: np.ndarray | pl.Series | float) -> np.ndarray | float:
    """Inverse of :func:`annualize_8h` — annualised percent → per-8h percent."""
    factor = 1.0 / _ANNUALIZATION
    if isinstance(funding_pct_annual, pl.Series):
        return funding_pct_annual * factor
    return np.asarray(funding_pct_annual, dtype=np.float64) * factor


def _timestamp_ns(timestamps: pl.Series, name: str) -> np.ndarray:
    if timestamps.dtype != pl.Datetime or timestamps.null_count():
        raise ValueError(f"{name} must contain non-null datetimes")
    return timestamps.dt.epoch("ns").to_numpy()


def funding_zscore(
    funding_pct_8h: np.ndarray | pl.Series,
    *,
    settlement_timestamps: pl.Series,
    window: int | None = None,
    window_settlements: int | None = None,
    calendar_days: int | None = None,
) -> np.ndarray:
    """Compute a rolling z-score on raw 8h/4h/2h settlement observations.

    The default counts 180 settlements. ``window`` is an alias for
    ``window_settlements``. Alternatively, ``calendar_days=60`` selects the
    trailing interval (T - 60 days, T], after a full 60 days of history.
    At uninterrupted 8h cadence it contains 180 observations after warm-up.
    At variable cadence or across gaps the observation counts can differ.

    Supply the original event times for one contract. Spacing of one hour
    or less indicates input outside this catalog's supported settlement
    cadences, including hourly forward-filled copies. The current settlement
    is included in the statistic (population standard deviation). Apply
    ``align_hourly`` before using the result at a decision timestamp.
    """
    if sum(option is not None for option in (window, window_settlements, calendar_days)) > 1:
        raise ValueError("choose one of window, window_settlements or calendar_days")
    count = window_settlements if window_settlements is not None else window
    if count is None:
        count = DEFAULT_ZSCORE_WINDOW
    if count < 2:
        raise ValueError("window_settlements must be >= 2")
    if calendar_days is not None and calendar_days < 1:
        raise ValueError("calendar_days must be >= 1")

    values = np.asarray(funding_pct_8h, dtype=np.float64)
    timestamps = _timestamp_ns(settlement_timestamps, "settlement_timestamps")
    if values.ndim != 1 or len(timestamps) != len(values):
        raise ValueError("provide one settlement timestamp per funding rate")
    if np.any(np.diff(timestamps) <= 3_600_000_000_000):
        raise ValueError("settlement_timestamps must increase by more than one hour")

    out = np.full(len(values), np.nan)
    if calendar_days is None:
        ends = range(count - 1, len(values))
        starts = range(max(len(values) - count + 1, 0))
    elif len(values):
        lower_bound = timestamps - calendar_days * 86_400_000_000_000
        first = int(np.searchsorted(lower_bound, timestamps[0]))
        ends = range(first, len(values))
        starts = np.searchsorted(timestamps, lower_bound[first:], side="right")
    else:
        return out

    for start, end in zip(starts, ends, strict=True):
        sample = values[start : end + 1]
        if len(sample) < 2 or not np.isfinite(sample).all():
            continue
        centered = sample - sample[0]
        sd = float(centered.std())
        out[end] = (centered[-1] - float(centered.mean())) / sd if sd > 0 else 0.0
    return out


def extremum_signal(
    funding_pct_8h: np.ndarray | pl.Series,
    *,
    long_threshold_pct_annual: float = DEFAULT_LONG_THRESHOLD_PCT_ANNUAL,
    short_threshold_pct_annual: float = DEFAULT_SHORT_THRESHOLD_PCT_ANNUAL,
) -> np.ndarray:
    """Directional signal in ``{-1, 0, +1}`` from 8h funding rates.

    ``+1`` = longs are overcharged → contrarian long entry.
    ``-1`` = shorts are overcharged → contrarian short entry.
    ``0``  = no extremum, sit out.

    Thresholds are in **annualised percent** per the BOM §D2 pre-registered
    values (``-20%`` / ``+25%``).
    """
    arr = np.asarray(
        funding_pct_8h.to_numpy() if isinstance(funding_pct_8h, pl.Series) else funding_pct_8h,
        dtype=np.float64,
    )
    annual = arr * _ANNUALIZATION
    sig = np.zeros_like(annual, dtype=np.int8)
    sig[annual <= long_threshold_pct_annual] = 1
    sig[annual >= short_threshold_pct_annual] = -1
    return sig


def compute_funding_extremum(
    data: pl.DataFrame, params: FundingExtremumParams | None = None
) -> FundingExtremumResult:
    """Compute annualized funding, z-score and signal on raw settlements.

    Parameters
    ----------
    data
        One observation per settlement, with original event timestamps in
        ``date``. The legacy ``funding_pct_8h`` field takes rates expressed on
        an 8h basis **in percent**
        (Binance Vision convention: a value of ``0.01`` means 0.01% per 8h,
        already converted from the raw ``0.0001`` decimal fraction).
    params
        Pre-registered thresholds and z-score window.  Defaults to BOM §D2.
    """
    p = params or FundingExtremumParams()
    if not {"date", "funding_pct_8h"}.issubset(data.columns):
        raise ValueError("data must contain date and funding_pct_8h columns")
    raw = data["funding_pct_8h"].to_numpy().astype(np.float64)
    annual = annualize_8h(raw)
    z = funding_zscore(raw, settlement_timestamps=data["date"], window_settlements=p.zscore_window)
    sig = extremum_signal(
        raw,
        long_threshold_pct_annual=p.long_threshold_pct_annual,
        short_threshold_pct_annual=p.short_threshold_pct_annual,
    )
    long_entry = sig == 1
    short_entry = sig == -1
    signals = pl.DataFrame(
        {
            "date": data["date"],
            "funding_8h": raw,
            "funding_pct_ann": annual,
            "funding_z": z,
            "signal": sig,
            "long_entry": long_entry,
            "short_entry": short_entry,
        }
    )
    return FundingExtremumResult(signals=signals, params=p)


def align_hourly(
    funding_series: pl.Series,
    *,
    funding_timestamps: pl.Series,
    hourly_index: pl.Series,
    funding_interval: timedelta | pl.Series,
    availability_lag: timedelta = timedelta(0),
) -> pl.Series:
    """Align settlement values to hourly bar opens via a strict backward lookup.

    A settlement at T is first usable at a bar open strictly after
    T + availability_lag. Pass the actual lag or a conservative bound
    from the source. A zero lag assumes immediate publication at T.
    For a close-based decision, pass the timestamp when the bar closes.
    Use timezone-aware timestamps or express both inputs in naive UTC.

    A value stays fresh through T + funding_interval. Supply either a
    known constant cadence or a Polars Duration series with the cadence
    known at each settlement. Use the cadence metadata available then,
    without inferring it from future events. Missing or stale lookups
    return null. No interpolation is performed.
    """
    if funding_series.is_empty() or hourly_index.is_empty():
        raise ValueError("funding_series and hourly_index must be non-empty")
    if len(funding_timestamps) != len(funding_series):
        raise ValueError("funding_timestamps must have one timestamp per value")
    settlements = _timestamp_ns(funding_timestamps, "funding_timestamps")
    bars = _timestamp_ns(hourly_index, "hourly_index")
    if (funding_timestamps.dtype.time_zone is None) != (hourly_index.dtype.time_zone is None):
        raise ValueError("funding_timestamps and hourly_index must both be aware or both naive")
    if np.any(np.diff(settlements) <= 0) or np.any(np.diff(bars) <= 0):
        raise ValueError("funding_timestamps and hourly_index must be strictly increasing")
    if availability_lag < timedelta(0):
        raise ValueError("availability_lag must be non-negative")

    if isinstance(funding_interval, timedelta):
        freshness = np.full(len(settlements), funding_interval // timedelta(microseconds=1))
        freshness *= 1_000
    else:
        if (
            funding_interval.dtype != pl.Duration
            or funding_interval.null_count()
            or len(funding_interval) != len(settlements)
        ):
            raise ValueError("funding_interval must provide one non-null duration per settlement")
        freshness = funding_interval.dt.total_nanoseconds().to_numpy()
    if np.any(freshness <= 0):
        raise ValueError("funding_interval must be positive")

    available_at = settlements + (availability_lag // timedelta(microseconds=1)) * 1_000
    indices = np.searchsorted(available_at, bars, side="left") - 1
    matched = np.maximum(indices, 0)
    fresh = (indices >= 0) & (bars - settlements[matched] <= freshness[matched])
    lookup = pl.Series("index", np.where(fresh, matched, -1)).replace(-1, None)
    return funding_series.gather(lookup).rename("funding")


__all__ = [
    "DEFAULT_LONG_THRESHOLD_PCT_ANNUAL",
    "DEFAULT_SHORT_THRESHOLD_PCT_ANNUAL",
    "DEFAULT_ZSCORE_WINDOW",
    "SETTLEMENTS_PER_DAY",
    "TRADING_DAYS_PER_YEAR",
    "FundingExtremumParams",
    "FundingExtremumResult",
    "align_hourly",
    "annualize_8h",
    "compute_funding_extremum",
    "deannualize_to_8h",
    "extremum_signal",
    "funding_zscore",
]
