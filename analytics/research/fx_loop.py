"""Preregistered, one-shot FX/Gold DISCOVERY; no entry point for Holdout or live trading."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Final, Literal, Self

import numpy as np
from purgedcv import deflated_sharpe_ratio
from pydantic import BaseModel, ConfigDict, Field, model_validator

from analytics.research.factory.ic_screen import block_bootstrap_t
from analytics.research.fx_dataset_v1 import (
    DATA_ROOT,
    HOLDOUT_START,
    PIN_PATH,
    SYMBOLS,
    FxDatasetError,
    load_fx_discovery,
)
from analytics.research.fx_families import (
    FAMILIES,
    MAJORS,
    PER_YEAR,
    STOP_HOUR,
    Clock,
    FxFeatures,
    FxHourly,
    FxSignal,
    Mask,
    Matrix,
    daily_features,
    from_discovery,
)
from analytics.research.loop import candidate_pbo, cross_sectional_ic
from analytics.research.registry import (
    DEFAULT_REGISTRY,
    Metric,
    RegistryError,
    ResearchArtifactRegistry,
    Trial,
    _metrics,
)

SPRINT_ID: Final = "G5-FX-GOLD-DISCOVERY-SPRINT1"
BRANCH: Final = "research/g5-profit-engine-v1"
PREREG_DIR: Final = Path("docs/research/prereg")
SPEC_PATH: Final = PREREG_DIR / f"{SPRINT_ID}.spec.json"
REPORT_DIR: Final = Path("docs/reports/g5-fx")
ATTEMPT_DIR: Final = Path(".scratch") / SPRINT_ID
DSR_VARIANCE: Final = "max(ddof=1 annualized net Sharpe variance of all eight FX books, 252/T)"
PIN_SHA: Final = "6353d897855eb3f54349103357a7b69853387f90fd652b773fe0b52664e28b86"
UNIVERSE_PIN: Final = "941dbf63c8c364241ba2d36dc7af3b96baa5e2ff15037b428432347ffbc55350"
PRIOR_SHA: Final = "dd9ba94472583bc25d6358a5ee2a8d5fb3768534ec9500064a3ee94186b7e849"
YEARS: Final = tuple(range(2004, 2024))
CANDIDATE: Final = "CANDIDATE_READY_FOR_HOLDOUT"
BOOK_EPS: Final = 1e-12


class FxLoopError(RuntimeError):
    """A frozen input, portfolio clock or evidence invariant did not hold."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class FxThresholds(_Frozen):
    screen_mode: Literal["linear_ic"]
    ic_t_min: float = Field(ge=2.5)
    icir_haircut_min: float = Field(ge=0.05)
    ic_haircut_pct: float = Field(ge=30.0, lt=100.0)
    ic_block_len: Literal[8]
    ic_boot: Literal[1000]
    sharpe_min: float = Field(ge=0.50)
    sharpe_2x_min: float = Field(ge=0.25)
    max_drawdown: float = Field(gt=0.0, le=0.15)
    positive_years_min: int = Field(ge=12, le=20)
    dsr_min: float = Field(ge=0.95, le=1.0)
    pbo_max: float = Field(gt=0.0, le=0.50)


class FxPortfolio(_Frozen):
    bar_timeframe: Literal["4h"] = "4h"
    rebalance_cadence: Literal["1d"] = "1d"
    target_vol: float = Field(default=0.08, gt=0.0, le=0.08)
    vol_target_days: Literal[60] = 60
    max_single_weight: float = Field(default=0.25, gt=0.0, le=0.25)
    max_gross: float = Field(default=2.0, gt=0.0, le=2.0)
    no_trade_band: float = Field(default=0.25, ge=0.0, le=0.5)
    no_trade_band_mode: Literal["relative_per_name"] = "relative_per_name"


_TRADE_TIERS: Final = (
    ("EURUSD", "USDJPY"),
    ("GBPUSD", "AUDUSD", "USDCAD", "USDCHF"),
    ("NZDUSD", "EURGBP", "EURJPY"),
    ("AUDJPY", "GBPJPY", "XAUUSD"),
    ("XAGUSD",),
)
_METALS: Final = ("XAUUSD", "XAGUSD")


class FxCostModel(_Frozen):
    """Bps per side plus symmetric prudential financing; never a carry credit."""

    trade_bps_by_tier: tuple[float, float, float, float, float] = (1.0, 1.2, 1.5, 2.0, 3.5)
    major_swap_bps: float = Field(default=0.35, ge=0.0, le=100.0)
    cross_swap_bps: float = Field(default=0.45, ge=0.0, le=100.0)
    metal_swap_bps: float = Field(default=1.0, ge=0.0, le=100.0)
    wednesday_swap_days: Literal[3] = 3

    @model_validator(mode="after")
    def _costs_nonnegative(self) -> Self:
        if not all(0.0 <= amount <= 100.0 for amount in self.trade_bps_by_tier):
            raise ValueError("expected 0..100 trade bps per side")
        return self

    def rates(self) -> tuple[Matrix, Matrix]:
        by_name = {
            name: bps
            for tier, bps in zip(_TRADE_TIERS, self.trade_bps_by_tier, strict=True)
            for name in tier
        }
        trade = np.asarray([by_name[name] for name in SYMBOLS]) / 1e4
        swap = (
            np.asarray(
                [
                    self.major_swap_bps
                    if name in MAJORS
                    else self.metal_swap_bps
                    if name in _METALS
                    else self.cross_swap_bps
                    for name in SYMBOLS
                ]
            )
            / 1e4
        )
        return trade, swap


type FamilyName = Literal[
    "tsmom_vol_scaled", "donchian_breakout_ts", "cs_fx_mean_reversion", "metals_fx_risk_rotation"
]
_VARIANTS: Final[dict[str, tuple[FamilyName, int, dict[str, float]]]] = {
    "FX1-T1": ("tsmom_vol_scaled", 5, {"lookback_days": 60, "vol_days": 30}),
    "FX1-T2": ("tsmom_vol_scaled", 5, {"lookback_days": 120, "vol_days": 60}),
    "FX1-B1": ("donchian_breakout_ts", 5, {"lookback_days": 20, "vol_days": 30}),
    "FX1-B2": ("donchian_breakout_ts", 5, {"lookback_days": 50, "vol_days": 60}),
    "FX1-R1": ("cs_fx_mean_reversion", 2, {"lookback_days": 3, "vol_days": 20, "shock_sigma": 4.0}),
    "FX1-R2": ("cs_fx_mean_reversion", 2, {"lookback_days": 5, "vol_days": 20, "shock_sigma": 4.0}),
    "FX1-M1": (
        "metals_fx_risk_rotation",
        5,
        {"fast_vol_days": 10, "slow_vol_days": 60, "trend_days": 20},
    ),
    "FX1-M2": (
        "metals_fx_risk_rotation",
        5,
        {"fast_vol_days": 20, "slow_vol_days": 90, "trend_days": 40},
    ),
}


class FxParams(_Frozen):
    lookback_days: int | None = Field(default=None, ge=1, le=252)
    vol_days: int | None = Field(default=None, ge=2, le=252)
    shock_sigma: float | None = Field(default=None, gt=0.0)
    fast_vol_days: int | None = Field(default=None, ge=2, le=252)
    slow_vol_days: int | None = Field(default=None, ge=2, le=252)
    trend_days: int | None = Field(default=None, ge=1, le=252)

    def values(self) -> dict[str, float]:
        return {key: float(value) for key, value in self.model_dump(exclude_none=True).items()}


class FxHypothesis(_Frozen):
    hypothesis_id: str = Field(pattern=r"^FX1-[TBRM][12]$")
    family: FamilyName
    economic_mechanism: str = Field(min_length=80, max_length=2000)
    ic_horizon_trading_days: Literal[2, 5]
    variants: tuple[FxParams]  # exactly one standalone trial per hypothesis


class FxSprintBundle(_Frozen):
    sprint_id: Literal["G5-FX-GOLD-DISCOVERY-SPRINT1"]
    dataset: Literal["fx-gold-v1"]
    universe_pin_sha256: Literal["941dbf63c8c364241ba2d36dc7af3b96baa5e2ff15037b428432347ffbc55350"]
    discovery_pin_sha256: Literal[
        "6353d897855eb3f54349103357a7b69853387f90fd652b773fe0b52664e28b86"
    ]
    expected_prior_alpha_trials: Literal[47]
    cscv_min_variants: Literal[4]
    cscv_blocks: Literal[16]
    ensemble: None
    portfolio: FxPortfolio
    costs: FxCostModel
    thresholds: FxThresholds
    hypotheses: tuple[FxHypothesis, ...]
    notes: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _frozen_design(self) -> Self:
        if tuple(item.hypothesis_id for item in self.hypotheses) != tuple(_VARIANTS):
            raise ValueError("expected the eight ordered standalone Sprint 1 trials")
        for item in self.hypotheses:
            if (item.family, item.ic_horizon_trading_days, item.variants[0].values()) != _VARIANTS[
                item.hypothesis_id
            ]:
                raise ValueError(
                    f"{item.hypothesis_id}: changed preregistered family or parameters"
                )
        if self.costs != FxCostModel() or self.portfolio != FxPortfolio():
            raise ValueError("changed preregistered Sprint 1 portfolio or costs")
        return self


@dataclass(frozen=True, slots=True)
class FxIC:
    ic_windows: int
    linear_ic_mean: float | None
    linear_ic_tstat: float | None
    rank_ic_mean: float | None
    linear_icir_haircut: float | None
    passes: bool


def _number(value: float | None) -> float | None:
    return float(value) if value is not None and math.isfinite(value) else None


def panel_ic_fx(
    features: FxFeatures, signal: FxSignal, *, horizon: int, thresholds: FxThresholds
) -> FxIC:
    """Sample non-overlapping, observed trading-day price returns, not calendar hours."""
    if horizon < 1:
        raise ValueError("expected a positive trading-day IC horizon")
    left = np.arange(0, len(features.hours) - horizon, horizon)
    start = features.close[left]
    forward = features.close[left + horizon] / start - 1.0
    # A missing intermediate session is not the intended per-symbol horizon.
    missing = np.cumsum(~np.isfinite(features.close), axis=0)
    forward = np.where(missing[left + horizon] == missing[left], forward, np.nan)
    weights = np.where(np.isfinite(start) & ~signal.force_flat[left], signal.weights[left], np.nan)
    linear = cross_sectional_ic(weights, forward, mode="linear_ic")
    rank = cross_sectional_ic(weights, forward, mode="rank_ic")
    linear, rank = linear[np.isfinite(linear)], rank[np.isfinite(rank)]
    n = len(linear)
    mean = float(linear.mean()) if n else None
    rank_mean = float(rank.mean()) if len(rank) else None
    if n < thresholds.ic_block_len or mean is None:
        return FxIC(n, mean, None, rank_mean, None, False)
    vol = float(linear.std(ddof=1))
    haircut = mean / vol * (1.0 - thresholds.ic_haircut_pct / 100.0) if vol > BOOK_EPS else None
    tstat = _number(block_bootstrap_t(linear, thresholds.ic_block_len, thresholds.ic_boot, 42))
    passes = (
        mean > 0.0
        and haircut is not None
        and haircut > thresholds.icir_haircut_min
        and tstat is not None
        and tstat > thresholds.ic_t_min
    )
    return FxIC(n, mean, tstat, rank_mean, haircut, passes)


@dataclass(frozen=True, slots=True)
class FxMarket:
    hours: Clock
    quoted: Mask
    marks: Matrix
    features: FxFeatures
    events: Clock


def prepare_market(hourly: FxHourly, *, as_of_hour: int) -> FxMarket:
    """Build the 4h mark clock and the sparse genuine execution events within it."""
    if not len(hourly.hours) or as_of_hour >= STOP_HOUR or hourly.hours[-1] >= STOP_HOUR:
        raise FxLoopError("expected a nonempty DISCOVERY clock before the cutoff")
    if np.any(np.diff(hourly.hours) != 1):
        raise FxLoopError("expected a continuous index, with NaN for unobserved hours")
    start = int(hourly.hours[0] // 24 * 24)
    stop = as_of_hour
    if stop - start < 4:
        raise FxLoopError("no complete 4h mark interval")
    hours = np.arange(start, stop + 1, dtype=np.int64)
    price = np.full((len(hours), len(SYMBOLS)), np.nan)
    present = (hourly.hours >= start) & (hourly.hours <= stop)
    price[hourly.hours[present] - start] = hourly.close[present]
    quoted = np.isfinite(price) & (price > 0.0)
    loc = np.maximum.accumulate(np.where(quoted, np.arange(len(hours))[:, None], -1), axis=0)
    # Carry prices only to value existing inventory. Fills still require `quoted`.
    marks = np.where(loc >= 0, price[loc, np.arange(len(SYMBOLS))], 0.0)
    features = daily_features(hourly, as_of_hour=stop)
    after = features.hours - start
    events = [np.arange(0, len(hours), 4)]
    for active in quoted.T:
        rows = np.flatnonzero(active)
        # An event index is a scheduling optimization, not a predictor. Only a
        # genuinely quoted row can execute orders still outstanding at that instant.
        offsets = np.searchsorted(rows, after, side="right")
        events.append(rows[offsets[offsets < len(rows)]])
    return FxMarket(hours, quoted, marks, features, np.unique(np.concatenate(events)))


def swap_days(epoch_hour: int, *, triple: int = 3) -> int:
    """Rollover of the *pre-trade* book, at calendar 00 UTC even on weekday holidays."""
    day = (epoch_hour // 24 + 3) % 7
    return (triple if day == 2 else 1) if epoch_hour % 24 == 0 and day < 5 else 0


def _size(raw: Matrix, scale: float, portfolio: FxPortfolio, *, neutral: bool) -> Matrix:
    sized = np.clip(raw * scale, -portfolio.max_single_weight, portfolio.max_single_weight)
    gross = float(np.abs(sized).sum())
    if gross > portfolio.max_gross:
        sized *= portfolio.max_gross / gross
    if neutral:
        long = float(np.maximum(sized, 0.0).sum())
        short = float(-np.minimum(sized, 0.0).sum())
        if long > short:
            sized[sized > 0] *= short / long
        elif short > long:
            sized[sized < 0] *= long / short
    return sized


def rebalance_fx(
    old: Matrix,
    target: Matrix,
    executable: Mask,
    force_flat: Mask,
    *,
    band: Matrix,
    portfolio: FxPortfolio,
    spread: Matrix | None = None,
) -> Matrix:
    """Absolute weight band = k / number of active names at the decision close.

    Flat targets and hard-cap reductions bypass the band. Frozen names
    cannot be cut, even when a price move drifted them beyond a cap.
    """
    difference = np.abs(target - old)
    trade = executable & (
        force_flat
        | (target == 0.0)
        | (difference >= band)
        | (np.abs(old) > portfolio.max_single_weight)
    )
    frozen = np.where(trade, 0.0, old)
    proposed = np.where(trade & ~force_flat, target, 0.0)
    proposed = np.clip(proposed, -portfolio.max_single_weight, portfolio.max_single_weight)
    # Triangle inequality bounds the fees even if caps further shrink targets.
    reserve = (
        float((np.where(trade, np.abs(old), 0.0) + np.abs(proposed)) @ spread)
        if (spread is not None)
        else 0.0
    )
    post_cost_equity = max(0.0, 1.0 - reserve)
    proposed = np.clip(
        proposed,
        -portfolio.max_single_weight * post_cost_equity,
        portfolio.max_single_weight * post_cost_equity,
    )
    available = max(0.0, portfolio.max_gross * post_cost_equity - float(np.abs(frozen).sum()))
    gross = float(np.abs(proposed).sum())
    if gross > available:
        proposed *= available / gross
    return frozen + proposed


@dataclass(frozen=True, slots=True)
class FxExecution:
    """Dimensionless initial NAV 1; shares are quote-price return proxies, not broker lots."""

    fill_rows: Clock
    units: Matrix
    spread_cash: Matrix
    swap_cash: Matrix
    turnover_cash: Matrix
    unquoted_pending_at_end: int
    gross_cap_drift_marks: int
    single_cap_drift_marks: int


def simulate_fx(
    market: FxMarket,
    signal: FxSignal,
    *,
    portfolio: FxPortfolio,
    costs: FxCostModel,
    neutral: bool = False,
) -> FxExecution:
    """Causal marks, daily sizing on base-cost NAV and real prints only.

    Target gross = 8% / trailing annualized realized base-net portfolio volatility
    times its mean trailing gross exposure. The 60 observed session returns are
    known at the decision close. Warm up at 1x; both target and fills cap leverage.
    """
    n = len(market.hours)
    if (
        signal.weights.shape != market.features.close.shape
        or signal.force_flat.shape != signal.weights.shape
        or not np.isfinite(signal.weights).all()
        or np.any(np.abs(signal.weights).sum(axis=1) > 1.0 + BOOK_EPS)
    ):
        raise FxLoopError("expected finite unit-gross daily signals")
    width = len(SYMBOLS)
    spread, rollover = costs.rates()
    spread_cash, swap_cash, turnover_cash = (np.zeros(n) for _ in range(3))
    units, last_mark, target, band = (np.zeros(width) for _ in range(4))
    pending, forced = np.zeros(width, dtype=bool), np.zeros(width, dtype=bool)
    fill_rows, inventories = [-1], [units.copy()]
    nav = last_nav = scale = 1.0
    last_gross = 0.0
    failed = False
    realized: list[float] = []
    exposure_history: list[float] = []
    index_by_hour = {int(hour): row for row, hour in enumerate(market.features.hours)}
    n_gross_drift = n_single_drift = 0
    for row in market.events:
        mark = market.marks[row]
        change = mark - last_mark
        nav += float(units @ change)
        last_mark = mark
        hour = int(market.hours[row])
        if days := swap_days(hour, triple=costs.wednesday_swap_days):
            swap_cash[row] = days * float(np.abs(units * mark) @ rollover)
            nav -= swap_cash[row]
        # A depleted book is a measured reject, not a retry. Liquidate only at
        # actual quotes on the mark/event clock; carry any remaining lots.
        failed |= nav <= 0.0
        if failed:
            target.fill(0.0)
            pending = units != 0.0
        executable = pending & market.quoted[row]
        if executable.any():
            old = units * mark
            desired = (
                rebalance_fx(
                    old / nav,
                    target,
                    executable,
                    forced,
                    band=band,
                    portfolio=portfolio,
                    spread=spread,
                )
                * nav
                if not failed
                else np.zeros_like(old)
            )
            # Divide only changed, quoted legs, with no roundoff re-trades of other lots.
            changed = executable & (np.abs(desired - old) > BOOK_EPS)
            if changed.any():
                delta = np.where(changed, np.abs(desired - old), 0.0)
                spread_cash[row] = float(delta @ spread)
                turnover_cash[row] = float(delta.sum())
                nav -= spread_cash[row]
                units[changed] = desired[changed] / mark[changed]
                fill_rows.append(int(row))
                inventories.append(units.copy())
            pending[executable] = False
        failed |= nav <= 0.0
        if hour % 4 == 0 and not failed:
            exposure = np.abs(units * mark / nav)
            n_gross_drift += int(exposure.sum() > portfolio.max_gross + BOOK_EPS)
            n_single_drift += int(exposure.max() > portfolio.max_single_weight + BOOK_EPS)
        # Same-timestamp prints can fill older orders, never orders from this close.
        decision = index_by_hour.get(hour)
        if decision is not None and not failed:
            if decision:
                realized.append(nav / last_nav - 1.0)
                exposure_history.append(last_gross)
            last_nav, last_gross = nav, float(np.abs(units * mark).sum() / nav)
            window = portfolio.vol_target_days
            if len(realized) >= window:
                annual = float(np.std(realized[-window:], ddof=1)) * math.sqrt(PER_YEAR)
                mean_gross = float(np.mean(exposure_history[-window:]))
                if annual > BOOK_EPS and mean_gross > BOOK_EPS:
                    scale = min(portfolio.max_gross, portfolio.target_vol * mean_gross / annual)
            active = np.isfinite(market.features.close[decision])
            veto = signal.force_flat[decision]
            update = active | veto
            forced[update] = veto[update]
            desired = np.where(active & ~veto, signal.weights[decision], 0.0)
            target[update] = _size(desired, scale, portfolio, neutral=neutral)[update]
            band[update] = portfolio.no_trade_band / max(1, int(active.sum()))
            pending[update] = True
    return FxExecution(
        np.asarray(fill_rows, dtype=np.int64),
        np.asarray(inventories),
        spread_cash,
        swap_cash,
        turnover_cash,
        int(pending.sum()),
        n_gross_drift,
        n_single_drift,
    )


@dataclass(frozen=True, slots=True)
class EquityPaths:
    gross: Matrix
    net: Matrix
    stress: Matrix


def equity_paths(market: FxMarket, book: FxExecution) -> EquityPaths:
    """Price each unchanged inventory with its next mark. Both costs are cash debits."""
    row = np.arange(len(market.hours))
    prior_fill = np.searchsorted(book.fill_rows, row, side="left") - 1
    price_change = np.diff(market.marks, axis=0, prepend=market.marks[:1])
    pnl = (book.units[prior_fill] * price_change).sum(axis=1)
    gross = 1.0 + np.cumsum(pnl)
    spread, swap = np.cumsum(book.spread_cash), np.cumsum(book.swap_cash)
    return EquityPaths(gross, gross - spread - swap, gross - 2.0 * spread - 1.5 * swap)


def _returns(equity: Matrix, ends: Clock) -> Matrix:
    if not len(ends):
        return equity[:0].copy()
    last = np.r_[1.0, equity[ends[:-1]]]
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(last > 0.0, np.maximum(0.0, equity[ends]) / last - 1.0, np.nan)


def _sharpe(values: Matrix) -> float | None:
    if len(values) < 48 or not np.isfinite(values).all():
        return None
    vol = float(values.std(ddof=1))
    return _number(float(values.mean()) / vol * math.sqrt(PER_YEAR)) if vol > BOOK_EPS else None


def _drawdown(equity: Matrix) -> float | None:
    if not len(equity):
        return None
    peak = np.maximum.accumulate(np.r_[1.0, equity])[1:]
    return float(np.min(np.maximum(0.0, equity) / peak - 1.0))


def _session_ends(market: FxMarket) -> Clock:
    """Complete observed sessions only, not empty weekends or partial tails."""
    return np.asarray(market.features.hours - market.hours[0], dtype=np.int64)


def _calendar_years(market: FxMarket) -> Clock:
    # PnL ending exactly at midnight belongs to the previous price interval.
    return (market.hours * 3600 - 1).astype("datetime64[s]").astype("datetime64[Y]").astype(
        np.int64
    ) + 1970


def _before_midnight_costs(market: FxMarket, book: FxExecution, equity: Matrix) -> Matrix:
    midnight = market.hours % 24 == 0
    return np.where(midnight, equity + book.spread_cash + book.swap_cash, equity)


@dataclass(frozen=True, slots=True)
class FxPerformance:
    metrics: dict[str, Metric]
    daily_net: Matrix


def performance(market: FxMarket, book: FxExecution, equity: EquityPaths) -> FxPerformance:
    """4h drawdown and non-overlapping trading-session net returns for Sharpe/DSR/PBO."""
    marks = np.flatnonzero(market.hours % 4 == 0)
    ends = _session_ends(market)
    daily_net = _returns(equity.net, ends)
    daily_stress = _returns(equity.stress, ends)
    base_at_start = np.r_[1.0, equity.net[ends[:-1]]]

    def average_cash(cash: Matrix) -> float | None:
        if not len(ends) or np.any(base_at_start <= 0.0):
            return None
        return float((np.diff(np.r_[0.0, cash.cumsum()[ends]]) / base_at_start).mean())

    spread = average_cash(book.spread_cash)
    swap = average_cash(book.swap_cash)

    year = _calendar_years(market)[marks]
    finish = np.r_[np.flatnonzero(np.diff(year)) + 1, len(marks)] - 1
    # Start each calendar year at the last 4h mark of the prior one.
    by_year = _returns(_before_midnight_costs(market, book, equity.net), marks[finish])
    positive_years = int(np.count_nonzero(np.isin(year[finish], YEARS) & (by_year > 0.0)))
    solvent = bool(np.all(equity.net > 0.0))
    stress_solvent = bool(np.all(equity.stress > 0.0))
    metrics: dict[str, Metric] = {
        "gross_sharpe": _sharpe(_returns(equity.gross, ends)),
        "net_sharpe_1x": _sharpe(daily_net) if solvent else None,
        "net_sharpe_2x": _sharpe(daily_stress) if stress_solvent else None,
        "spread_slippage_drag_bps": PER_YEAR * 1e4 * spread if spread is not None else None,
        "swap_drag_bps": PER_YEAR * 1e4 * swap if swap is not None else None,
        "spread_slippage_drag_bps_2x": 2.0 * PER_YEAR * 1e4 * spread
        if spread is not None
        else None,
        "swap_drag_bps_2x": 1.5 * PER_YEAR * 1e4 * swap if swap is not None else None,
        "turnover_per_day": average_cash(book.turnover_cash),
        "max_drawdown_1x": _drawdown(equity.net[marks]),
        "positive_years": positive_years,
        "dsr": None,
        "pbo": None,
        "net_total_1x": float(equity.net[marks[-1]] - 1.0),
        "net_total_2x": float(equity.stress[marks[-1]] - 1.0),
        "gross_cap_drift_4h_bars": book.gross_cap_drift_marks,
        "single_cap_drift_4h_bars": book.single_cap_drift_marks,
        "pending_names_at_end": book.unquoted_pending_at_end,
        "n_daily_returns": len(ends),
    }
    return FxPerformance(metrics, daily_net)


@dataclass(frozen=True, slots=True)
class FxResult:
    hypothesis: FxHypothesis
    ic: FxIC
    performance: FxPerformance
    verdict: str
    book: FxExecution
    equity: EquityPaths


def _verdict(ic: FxIC, metrics: dict[str, Metric], thresholds: FxThresholds) -> str:
    if not ic.passes:
        return "REJECTED_IC"
    stress, total = metrics["net_sharpe_2x"], metrics["net_total_2x"]
    if stress is None or stress < thresholds.sharpe_2x_min or total is None or total <= 0.0:
        return "REJECTED_COST_STRESS"
    dd, sharpe, years = (
        metrics[key] for key in ("max_drawdown_1x", "net_sharpe_1x", "positive_years")
    )
    if dd is None or dd <= -thresholds.max_drawdown:
        return "REJECTED_DRAWDOWN"
    if sharpe is None or sharpe < thresholds.sharpe_min:
        return "REJECTED_SHARPE"
    if years is None or years < thresholds.positive_years_min:
        return "REJECTED_REGIME_DECAY"
    dsr, pbo = metrics["dsr"], metrics["pbo"]
    if dsr is None:
        return "REJECTED_DSR_UNMEASURED"
    if dsr < thresholds.dsr_min:
        return "REJECTED_DSR"
    if pbo is None:
        return "REJECTED_PBO_UNMEASURED"
    return "REJECTED_PBO" if pbo >= thresholds.pbo_max else CANDIDATE


@dataclass(frozen=True, slots=True)
class _Cscv:
    variants: tuple[str, ...]
    duplicate_paths: tuple[str, ...]
    retained_sessions: int
    first_close_utc: str | None
    last_close_utc: str | None
    pbo: float | None


def _cscv(
    market: FxMarket, bundle: FxSprintBundle, eligible: Sequence[tuple[str, Matrix]]
) -> _Cscv:
    series: list[Matrix] = []
    names: list[str] = []
    duplicates: list[str] = []
    used = np.empty(0, dtype=np.int64)
    if eligible:
        common = np.flatnonzero(
            np.isfinite(np.vstack([values for _, values in eligible])).all(axis=0)
        )
        retained = len(common) - len(common) % bundle.cscv_blocks
        used = common[-retained:] if retained else common[:0]
    for name, values in eligible:
        aligned = values[used]
        if len(aligned) and any(np.array_equal(aligned, other) for other in series):
            duplicates.append(name)
        else:
            names.append(name)
            series.append(aligned)

    def stamp(index: int) -> str:
        return datetime.fromtimestamp(int(market.features.hours[index]) * 3600, UTC).isoformat()

    pbo = candidate_pbo(
        series, n_splits=bundle.cscv_blocks, minimum_variants=bundle.cscv_min_variants
    )
    return _Cscv(
        tuple(names),
        tuple(duplicates),
        len(used),
        stamp(used[0]) if len(used) else None,
        stamp(used[-1]) if len(used) else None,
        pbo,
    )


@dataclass(frozen=True, slots=True)
class FxEvaluation:
    results: tuple[FxResult, ...]
    cscv: _Cscv


def evaluate_fx(market: FxMarket, bundle: FxSprintBundle) -> FxEvaluation:
    """One book per standalone trial. Rejected IC books are diagnostics only."""
    n_trials = bundle.expected_prior_alpha_trials + len(bundle.hypotheses)
    staged = []
    for item in bundle.hypotheses:
        signal = FAMILIES[item.family](market.features, item.variants[0].values())
        ic = panel_ic_fx(
            market.features,
            signal,
            horizon=item.ic_horizon_trading_days,
            thresholds=bundle.thresholds,
        )
        book = simulate_fx(
            market,
            signal,
            portfolio=bundle.portfolio,
            costs=bundle.costs,
            neutral=item.family == "cs_fx_mean_reversion",
        )
        equity = equity_paths(market, book)
        perf = performance(market, book, equity)
        staged.append((item, ic, book, equity, perf))
    sharpes = [perf.metrics["net_sharpe_1x"] for _, _, _, _, perf in staged]
    sample_size = len(_session_ends(market))
    # FX peer Sharpe dispersion is comparable; the previous 47 crypto/historical
    # trials count as attempts, not as comparable Sharpe estimates.
    available = [float(value) for value in sharpes if value is not None]
    var_sharpe = (
        max(float(np.var(available, ddof=1)), PER_YEAR / sample_size)
        if len(available) == len(staged) and sample_size
        else None
    )
    cscv = _cscv(
        market,
        bundle,
        [(item.hypothesis_id, perf.daily_net) for item, ic, _, _, perf in staged if ic.passes],
    )
    results = []
    for item, ic, book, equity, perf in staged:
        perf.metrics["pbo"] = cscv.pbo if ic.passes else None
        perf.metrics["dsr_sharpe_variance_annual"] = var_sharpe
        if var_sharpe is not None:
            perf.metrics["dsr"] = _number(
                float(
                    deflated_sharpe_ratio(
                        perf.daily_net,
                        n_trials=n_trials,
                        var_sharpe=var_sharpe,
                        bars_per_year=PER_YEAR,
                    )
                )
            )
        results.append(
            FxResult(item, ic, perf, _verdict(ic, perf.metrics, bundle.thresholds), book, equity)
        )
    return FxEvaluation(tuple(results), cscv)


def _json(value: object) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _manifest(bundle: FxSprintBundle, item: FxHypothesis, *, commit: str, spec_sha: str) -> bytes:
    return _json(
        {
            "bl_id": "G5-FX-GOLD",
            "variant_name": item.hypothesis_id,
            "code_commit": commit,
            "parameters": {
                **item.model_dump(
                    mode="json", exclude={"economic_mechanism", "hypothesis_id"}, exclude_none=True
                ),
                **bundle.portfolio.model_dump(mode="json"),
                "cost_model_base": {"spread_slippage_multiplier": 1.0, "swap_multiplier": 1.0},
                "cost_model_2x": {"spread_slippage_multiplier": 2.0, "swap_multiplier": 1.5},
                "cost_rates": bundle.costs.model_dump(mode="json"),
            },
            "sample_window": {
                "qualification_start": "2004-01-01",
                "qualification_end": "2023-12-31",
                "holdout_start": "2024-01-01",
            },
            "pre_registered_thresholds": bundle.thresholds.model_dump(mode="json"),
            "extra": {
                "dataset": bundle.dataset,
                "dataset_pin_sha256": bundle.universe_pin_sha256,
                "discovery_pin_sha256": bundle.discovery_pin_sha256,
                "sprint_id": bundle.sprint_id,
                "sprint_spec_sha256": spec_sha,
                "n_trials_dsr": bundle.expected_prior_alpha_trials + len(bundle.hypotheses),
                "cscv_blocks": bundle.cscv_blocks,
                "cscv_min_variants": bundle.cscv_min_variants,
                "dsr_variance_estimator": DSR_VARIANCE,
                "test_kind": "alpha",
                "holdout_sha256": None,
                "holdout_commitment_sha256": None,
                "economic_mechanism": item.economic_mechanism,
                "survivorship_bias_status": (
                    "fixed ex-post 13-symbol universe; observed listing is not delisting coverage"
                ),
            },
        }
    )


def _alpha_rows(conn: sqlite3.Connection) -> tuple[Trial, ...]:
    return tuple(
        Trial(*row)
        for row in conn.execute(
            "SELECT * FROM trials WHERE test_kind='alpha' ORDER BY n_trials_cumulative"
        )
    )


def alpha_snapshot(path: Path) -> tuple[Trial, ...]:
    """Zero side-effect snapshot of a quiescent file; never ignore a populated WAL."""
    if path.is_symlink() or not path.is_file():
        raise FxLoopError("expected an existing regular registry file")
    if any(path.with_name(path.name + tail).exists() for tail in ("-wal", "-shm", "-journal")):
        raise FxLoopError("research registry is not quiescent")
    with closing(
        sqlite3.connect(path.absolute().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as conn:
        return _alpha_rows(conn)


@dataclass(frozen=True, slots=True)
class _Registration:
    hypothesis: FxHypothesis
    manifest: bytes
    metrics: dict[str, Metric]
    verdict: str


class _FxRegistry(ResearchArtifactRegistry):
    def append_sprint(
        self,
        *,
        commit: str,
        spec_sha: str,
        bundle: FxSprintBundle,
        prior: tuple[Trial, ...],
        entries: Sequence[_Registration],
    ) -> None:
        """Use the registry's WAL/foreign-key/append-only writer, one BEGIN IMMEDIATE."""
        if len(prior) != bundle.expected_prior_alpha_trials or any(
            row.n_trials_cumulative != index for index, row in enumerate(prior, 1)
        ):
            raise RegistryError("incorrect prior alpha count or noncontinuous ledger")
        if tuple(entry.hypothesis for entry in entries) != bundle.hypotheses:
            raise RegistryError("cannot register a partial or reordered sprint")
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise RegistryError("invalid registrar commit")
        stamp = datetime.now(UTC).isoformat(timespec="microseconds")
        with self._write() as conn:
            if _alpha_rows(conn) != prior:
                raise RegistryError("alpha ledger changed since preflight")
            for n, entry in enumerate(entries, len(prior) + 1):
                item = entry.hypothesis
                identity = item.hypothesis_id
                if entry.manifest != _manifest(bundle, item, commit=commit, spec_sha=spec_sha):
                    raise RegistryError("manifest does not match the frozen Sprint 1 spec")
                digest = _sha(entry.manifest)
                dataset_pin = bundle.universe_pin_sha256
                conn.execute(
                    "INSERT INTO hypotheses VALUES (?, ?, ?)",
                    (identity, item.economic_mechanism, stamp),
                )
                conn.execute(
                    "INSERT INTO preregs VALUES (?, ?, ?, ?, 'alpha', NULL, ?, ?)",
                    (digest, identity, dataset_pin, commit, entry.manifest, stamp),
                )
                conn.execute(
                    "INSERT INTO trials VALUES (?, ?, ?, ?, ?, 'alpha', ?, ?, ?, ?)",
                    (
                        f"{bundle.sprint_id}:{identity}",
                        identity,
                        digest,
                        dataset_pin,
                        commit,
                        n,
                        _metrics(entry.metrics),
                        entry.verdict,
                        stamp,
                    ),
                )


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    def line(fields: Sequence[str]) -> str:
        return "| " + " | ".join(fields) + " |"

    return "\n".join([line(headers), line(["---"] * len(headers)), *(line(row) for row in rows)])


def _fmt(value: object, digits: int = 4) -> str:
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return "—" if value is None else str(value)


_COLUMNS: Final = (
    ("hypothesis_id", "Hypothesis"),
    ("family", "Family"),
    ("ic_windows", "IC windows"),
    ("linear_ic_mean", "Linear IC"),
    ("linear_ic_tstat", "Linear IC t"),
    ("rank_ic_mean", "Rank IC"),
    ("gross_sharpe", "Gross Sharpe"),
    ("net_sharpe_1x", "Net Sharpe 1×"),
    ("net_sharpe_2x", "Net Sharpe 2×"),
    ("spread_slippage_drag_bps", "Spread+slippage bps/yr (1×)"),
    ("swap_drag_bps", "Swap bps/yr (1×)"),
    ("turnover_per_day", "Turnover/day"),
    ("max_drawdown_1x", "MaxDD 1×"),
    ("positive_years", "Positive years (/20)"),
    ("dsr", "DSR (N=55)"),
    ("pbo", "PBO"),
    ("verdict", "Verdict"),
)


def _row(result: FxResult, *, n: int, prereg: bytes) -> dict[str, object]:
    ic = asdict(result.ic)
    del ic["passes"]
    return {
        "hypothesis_id": result.hypothesis.hypothesis_id,
        "family": result.hypothesis.family,
        **ic,
        **result.performance.metrics,
        "verdict": result.verdict,
        "stage2_entered": result.ic.passes,
        "n_trials_cumulative": n,
        "prereg_sha256": _sha(prereg),
    }


def _registration(result: FxResult, manifest: bytes, *, n_dsr: int) -> _Registration:
    return _Registration(
        result.hypothesis,
        manifest,
        {
            **result.performance.metrics,
            "n_ic_windows": result.ic.ic_windows,
            "linear_ic_mean": result.ic.linear_ic_mean,
            "linear_ic_tstat": result.ic.linear_ic_tstat,
            "rank_ic_mean": result.ic.rank_ic_mean,
            "linear_icir_haircut": result.ic.linear_icir_haircut,
            "n_trials_dsr": n_dsr,
            "measured": len(result.performance.daily_net),
            "stage2_entered": int(result.ic.passes),
        },
        result.verdict,
    )


def _correlations(labels: Sequence[str], values: Sequence[Matrix]) -> str:
    rows = []
    for label, a in zip(labels, values, strict=True):
        cells = []
        for b in values:
            ok = np.isfinite(a) & np.isfinite(b)
            x, y = a[ok], b[ok]
            r = (
                _number(float(np.corrcoef(x, y)[0, 1]))
                if (len(x) >= 2 and np.ptp(x) > BOOK_EPS and np.ptp(y) > BOOK_EPS)
                else None
            )
            cells.append(_fmt(r, 3))
        rows.append([label, *cells])
    return _table(["Pearson r", *labels], rows)


_REGIMES: Final = ((2004, 2008), (2009, 2014), (2015, 2019), (2020, 2023))
_SHOCKS: Final = (
    ("GFC", "2008-10-01", "2008-11-01"),
    ("SNB / USDCHF", "2015-01-15", "2015-01-16"),
    ("Brexit", "2016-06-24", "2016-06-25"),
    ("COVID", "2020-03-01", "2020-04-01"),
)


def _epoch_day(iso: str) -> int:
    return (date.fromisoformat(iso) - date(1970, 1, 1)).days


@dataclass(frozen=True, slots=True)
class _DailyRisk:
    date: Clock
    open: Matrix
    close: Matrix
    loss: Matrix
    held_symbol_hours: Clock
    missing_held_symbol_hours: Clock


def _daily_risk(market: FxMarket, book: FxExecution, net: Matrix) -> _DailyRisk:
    """Worst 1h mark relative to that UTC day's reset NAV, not peak-to-trough."""
    start = np.flatnonzero(market.hours % 24 == 0)
    # Include the incoming mark at midnight in the old day, then reset before
    # swap/fills so their cash cost belongs to the new day.
    opening = net[start] + book.spread_cash[start] + book.swap_cash[start]
    closing_marks = np.r_[opening[1:], net[-1]]
    trough = np.minimum(np.minimum.reduceat(net, start), closing_marks)
    dates = market.hours[start] // 24
    observed_hours = np.flatnonzero(market.quoted.any(axis=1) & (market.hours > market.hours[0]))
    day = (market.hours[observed_hours] - 1) // 24 - dates[0]
    observed = np.isin(dates - dates[0], day)
    dd = np.divide(
        trough, opening, out=np.full_like(trough, np.nan), where=(opening > 0.0) & observed
    )
    previous = np.searchsorted(book.fill_rows, observed_hours, side="left") - 1
    held = book.units[previous] != 0.0
    total, missed = np.zeros(len(dates), dtype=np.int64), np.zeros(len(dates), dtype=np.int64)
    np.add.at(total, day, held.sum(axis=1))
    np.add.at(missed, day, (held & ~market.quoted[observed_hours]).sum(axis=1))
    return _DailyRisk(dates, opening, closing_marks, np.minimum(dd - 1.0, 0.0), total, missed)


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.2%}"


def _regime_rows(market: FxMarket, results: Sequence[FxResult]) -> list[list[str]]:
    marks = np.flatnonzero(market.hours % 4 == 0)
    years = _calendar_years(market)[marks]
    ends = _session_ends(market)
    daily_years = _calendar_years(market)[ends]
    rows: list[list[str]] = []
    for result in results:
        if not result.ic.passes:
            continue
        pre_cost = _before_midnight_costs(market, result.book, result.equity.net)
        for lo, hi in _REGIMES:
            rows_in = marks[(years >= lo) & (years <= hi)]
            if not len(rows_in):
                continue
            start = pre_cost[max(0, int(rows_in[0]) - 4)]
            sample = result.equity.net[rows_in].copy()
            sample[-1] = pre_cost[rows_in[-1]]
            normalized = sample / start if start > 0 else np.array([])
            daily = result.performance.daily_net[(daily_years >= lo) & (daily_years <= hi)]
            rows.append(
                [
                    result.hypothesis.hypothesis_id,
                    f"{lo}–{hi}",
                    str(len(daily)),
                    _pct(float(normalized[-1] - 1.0) if len(normalized) else None),
                    _fmt(_sharpe(daily)),
                    _pct(_drawdown(normalized)),
                ]
            )
    return rows


def _audit_body(market: FxMarket, results: Sequence[FxResult]) -> str:
    labels = [result.hypothesis.hypothesis_id for result in results]
    net = [result.performance.daily_net for result in results]
    families = list(dict.fromkeys(result.hypothesis.family for result in results))
    by_family = [
        np.mean([r.performance.daily_net for r in results if r.hypothesis.family == family], axis=0)
        for family in families
    ]
    regime = _regime_rows(market, results)
    shock, counts = [], []
    for result in results:
        risk = _daily_risk(market, result.book, result.equity.net)
        name = result.hypothesis.hypothesis_id
        stage = "2" if result.ic.passes else "IC reject; diagnostic"
        counts.append(
            [
                name,
                stage,
                str(np.isfinite(risk.loss).sum()),
                str((risk.loss <= -0.03).sum()),
                str((risk.loss <= -0.05).sum()),
                str((risk.missing_held_symbol_hours > 0).sum()),
                f"{risk.missing_held_symbol_hours.sum()} / {risk.held_symbol_hours.sum()}",
            ]
        )
        for event, start, stop in _SHOCKS:
            rows = np.flatnonzero((risk.date >= _epoch_day(start)) & (risk.date < _epoch_day(stop)))
            if not len(rows):
                continue
            first, final = risk.open[rows[0]], risk.close[rows[-1]]
            pnl = _number(float(final / first - 1.0)) if first > 0.0 else None
            observed = risk.loss[rows][np.isfinite(risk.loss[rows])]
            missed, held = (
                risk.missing_held_symbol_hours[rows].sum(),
                risk.held_symbol_hours[rows].sum(),
            )
            shock.append(
                [
                    name,
                    stage,
                    event,
                    _pct(pnl),
                    _pct(float(observed.min()) if len(observed) else None),
                    f"{missed} / {held}",
                ]
            )
    return "\n\n".join(
        [
            "## Variant correlations\n\nPearson on paired 1× net returns per session. "
            "Windows include warm-up. IC rejects are diagnostic only; `—` means undefined.",
            _correlations(labels, net),
            "## Family correlations\n\nArithmetic mean of the two standalone series per family; "
            "descriptive proxy only, not a portfolio trial and not a selection rule.",
            _correlations(families, by_family),
            "## Macro regimes — Stage 2 entrants only\n\n1× net, calendar ranges inclusive; "
            "MaxDD on 4h marks.",
            _table(["Variant", "Years", "Sessions", "PnL", "Sharpe", "MaxDD"], regime)
            if regime
            else "No Stage 2 entrants; regime metrics were not evaluated.",
            "## Prop stress — existing inventory replayed on 1h DISCOVERY closes\n\n"
            "No resizing or optimization. Cumulative net PnL and worst loss from fixed "
            "00:00 UTC equity within a reset day, including base costs. Empty quote days are "
            "excluded from breach counts. Uses closed observations and stale marks across gaps; "
            "neither intrahour extrema nor broker qualification. IC rejects are diagnostic. "
            "Missing/held counts are symbol-hours during hours with at least one quote. "
            "Loss breaches are observed counts, not proof that a stale mark avoided a breach.",
            _table(
                ["Variant", "Stage", "Shock", "PnL 1×", "Worst daily DD (1h)", "Missing/held"],
                shock,
            ),
            _table(
                [
                    "Variant",
                    "Stage",
                    "UTC days observed",
                    "Days DD ≤ −3%",
                    "Days DD ≤ −5%",
                    "Days with a missing held mark",
                    "Missing/held symbol-hours",
                ],
                counts,
            ),
            "",
        ]
    )


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(root), *args],
        check=True,
        capture_output=True,
        encoding="utf-8",
    )
    return result.stdout


def _clean_commit(root: Path) -> str:
    if (
        Path(_git(root, "rev-parse", "--show-toplevel").strip()) != root
        or _git(root, "branch", "--show-current").strip() != BRANCH
        or _git(root, "status", "--porcelain=v1", "--untracked-files=all").strip()
    ):
        raise FxLoopError(f"expected a clean repository at the root of {BRANCH}")
    commit = _git(root, "rev-parse", "HEAD").strip()
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise FxLoopError("expected the clean, committed implementation and preregistration")
    for path in (
        SPEC_PATH,
        Path("analytics/research/fx_families.py"),
        Path("analytics/research/fx_loop.py"),
        Path("tests/unit/test_fx_families.py"),
        Path("tests/unit/test_fx_loop.py"),
    ):
        _git(root, "cat-file", "-e", f"{commit}:{path.as_posix()}")
    return commit


def _load_spec(root: Path) -> tuple[FxSprintBundle, str]:
    payload = (root / SPEC_PATH).read_bytes()
    return FxSprintBundle.model_validate_json(payload), _sha(payload)


@dataclass(frozen=True, slots=True)
class _FrozenInputs:
    commit: str
    bundle: FxSprintBundle
    spec_sha: str
    prior: tuple[Trial, ...]


def _preflight(root: Path, *, expected_commit: str) -> _FrozenInputs:
    commit = _clean_commit(root)
    if commit != expected_commit:
        raise FxLoopError("HEAD differs from the approved preregistration commit")
    bundle, spec_sha = _load_spec(root)
    if (root / SPEC_PATH).is_symlink() or (
        _sha(_git(root, "show", f"{commit}:{SPEC_PATH.as_posix()}").encode()) != spec_sha
    ):
        raise FxLoopError("spec differs from committed bytes")
    path = root / DEFAULT_REGISTRY
    prior = alpha_snapshot(path)
    if (
        len(prior) != bundle.expected_prior_alpha_trials
        or any(row.n_trials_cumulative != n for n, row in enumerate(prior, 1))
        or _sha(path.read_bytes()) != PRIOR_SHA
    ):
        raise FxLoopError("registry is not the exact frozen 47-trial starting point")
    return _FrozenInputs(commit, bundle, spec_sha, prior)


@contextmanager
def _exclusive_attempt(registry: Path) -> Iterator[None]:
    if not registry.is_file() or registry.is_symlink():
        raise FxLoopError("expected the existing regular research registry")
    with registry.open("rb") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise FxLoopError("another FX attempt holds the registry lock") from exc
        yield


def _load_canonical(root: Path, bundle: FxSprintBundle) -> FxMarket:
    # The frozen runner never accepts a root/pin/cutoff override from the CLI.
    panel = load_fx_discovery(
        root=root / DATA_ROOT, pin_path=root / PIN_PATH, timeframe="1h", expected_pin_sha256=PIN_SHA
    )
    if (
        panel.discovery_digest != bundle.universe_pin_sha256
        or panel.discovery_pin_sha256 != PIN_SHA
        or panel.holdout_files_opened != 0
        or panel.sealed_rows_seen != 0
        or set(panel.listings) != set(SYMBOLS)
    ):
        raise FxDatasetError("loaded data do not match the frozen DISCOVERY inputs")
    return prepare_market(from_discovery(panel), as_of_hour=STOP_HOUR - 1)


def _report_text(report: dict[str, object], rows: Sequence[dict[str, object]]) -> str:
    return "\n\n".join(
        [
            "# FX/Gold Sprint 1 — DISCOVERY",
            f"**{report['verdict']}** · Commit `{report['git_commit']}` · "
            f"DSR N={report['n_trials_dsr']} · "
            f"Registry {report['prior_alpha_trials']} → {report['alpha_trials_after']}.",
            "Dataset `fx-gold-v1`, 2004–2023 UTC; `holdout_files_opened=0`, `sealed_rows_seen=0`. "
            "This result does not authorize Holdout access or change operational gates.",
            _table(
                [name for _, name in _COLUMNS],
                [[_fmt(row[key]) for key, _ in _COLUMNS] for row in rows],
            ),
            "IC rejects have diagnostic PnL/costs/DSR only; they do not enter Stage 2 or CSCV. "
            "CSCV uses 16 contiguous equal trading-day blocks of the common net 1× series; "
            "it drops the oldest remainder and requires at least four distinct Stage 1 paths. "
            "PBO is conditional on that screen; `—` means unmeasured.",
            f"DSR Sharpe-variance estimator: {DSR_VARIANCE}. "
            "The prior 47 attempts count toward N but do not supply comparable FX Sharpes.",
            "Costs: separately annualized spread/commission/slippage and symmetric rollover "
            "(prudential financing upper bound for this model, not a guaranteed broker bound). "
            "Stress reprices the same lots at 2× execution costs and 1.5× rollover.",
            _table(
                ["Variant", "Spread+slippage bps/yr (2×)", "Swap bps/yr (1.5×)"],
                [
                    [
                        _fmt(row["hypothesis_id"]),
                        _fmt(row["spread_slippage_drag_bps_2x"]),
                        _fmt(row["swap_drag_bps_2x"]),
                    ]
                    for row in rows
                ],
            ),
            "",
        ]
    )


@dataclass(frozen=True, slots=True)
class _OutputPaths:
    report: Path
    markdown: Path
    audit: Path
    manifests: tuple[Path, ...]


def _paths(root: Path, day: str, bundle: FxSprintBundle) -> _OutputPaths:
    if date.fromisoformat(day).isoformat() != day:
        raise FxLoopError("invalid recovery date")
    report = root / REPORT_DIR / f"sprint1-discovery-{day}.json"
    return _OutputPaths(
        report,
        report.with_suffix(".md"),
        root / REPORT_DIR / f"sprint1-audit-{day}.md",
        tuple(
            root / PREREG_DIR / f"{SPRINT_ID}.{item.hypothesis_id}.manifest.json"
            for item in bundle.hypotheses
        ),
    )


def _sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish_file(path: Path, payload: bytes) -> None:
    """Atomic, no overwrite; publication can be resumed without running research."""
    with NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(payload)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, path)
        except FileExistsError as exc:
            if not path.is_file() or path.is_symlink() or path.read_bytes() != payload:
                raise FxLoopError(f"conflicting evidence at {path}") from exc
        _sync_dir(path.parent)


class _Evidence(_Frozen):
    day: str
    commit: str
    spec_sha: str
    prior_rows_sha: str
    prior_db_sha: str
    rows: tuple[dict[str, object], ...]
    audit: str
    cscv: dict[str, object]


def _finish(
    root: Path,
    saved: _Evidence,
    bundle: FxSprintBundle,
    *,
    verify_audit: Callable[[], str] | None = None,
) -> str:
    """Read-only audit verification and publication, never loads prices or writes trials."""
    registry = root / DEFAULT_REGISTRY
    sha_before_audit = _sha(registry.read_bytes())
    after = alpha_snapshot(registry)
    n_dsr = bundle.expected_prior_alpha_trials + len(bundle.hypotheses)
    prior, sprint = (
        after[: bundle.expected_prior_alpha_trials],
        after[bundle.expected_prior_alpha_trials :],
    )
    if len(after) != n_dsr or saved.prior_rows_sha != _sha(
        _json([asdict(trial) for trial in prior])
    ):
        raise FxLoopError("registry does not contain the intact starting ledger plus this sprint")
    paths = _paths(root, saved.day, bundle)
    manifests = []
    candidates, stage2 = [], []
    for trial, row, item in zip(sprint, saved.rows, bundle.hypotheses, strict=True):
        manifest = _manifest(bundle, item, commit=saved.commit, spec_sha=saved.spec_sha)
        digest = _sha(manifest)
        if (
            trial.hypothesis_id,
            trial.prereg_sha256,
            trial.git_commit,
            trial.n_trials_cumulative,
            trial.verdict,
        ) != (
            row["hypothesis_id"],
            row["prereg_sha256"],
            saved.commit,
            row["n_trials_cumulative"],
            row["verdict"],
        ) or digest != trial.prereg_sha256:
            raise FxLoopError("trial provenance disagrees with the staged evidence")
        metrics = json.loads(trial.metrics_json)
        if metrics["n_trials_dsr"] != n_dsr or any(
            row[key] != value for key, value in metrics.items() if key in row
        ):
            raise FxLoopError("trial metrics disagree with staged evidence")
        manifests.append(manifest)
        if trial.verdict == CANDIDATE:
            candidates.append(item.hypothesis_id)
        if row["stage2_entered"]:
            stage2.append(item.hypothesis_id)
    if verify_audit is not None and verify_audit() != saved.audit:
        raise FxLoopError("read-only audit differs from staged evidence")
    audit = (
        "# FX/Gold Sprint 1 — read-only DISCOVERY micro-audit\n\n"
        f"Commit `{saved.commit}`; registry SHA-256 before and after audit `{sha_before_audit}`. "
        "Zero extra trials. Tables use the existing executed inventory without loading data again "
        "or evaluating any new signal.\n\n" + saved.audit
    )
    if _sha(registry.read_bytes()) != sha_before_audit or alpha_snapshot(registry) != after:
        raise FxLoopError("registry changed during the read-only audit")
    report: dict[str, object] = {
        "sprint_id": bundle.sprint_id,
        "as_of_date_utc": saved.day,
        "dataset": bundle.dataset,
        "git_commit": saved.commit,
        "clean_worktree_at_registration": True,
        "spec_sha256": saved.spec_sha,
        "universe_pin_sha256": bundle.universe_pin_sha256,
        "discovery_pin_sha256": bundle.discovery_pin_sha256,
        "holdout_files_opened": 0,
        "sealed_rows_seen": 0,
        "symbols": list(SYMBOLS),
        "years": list(YEARS),
        "cutoff_utc": HOLDOUT_START.isoformat(),
        "n_trials_dsr": n_dsr,
        "dsr_variance_estimator": DSR_VARIANCE,
        "cscv": saved.cscv,
        "cscv_blocks": bundle.cscv_blocks,
        "cscv_min_variants": bundle.cscv_min_variants,
        "stage2_entrants": stage2,
        "prior_alpha_trials": len(prior),
        "alpha_trials_after": len(after),
        "prior_alpha_rows_identical": True,
        "registry_sha256_before": saved.prior_db_sha,
        "registry_sha256_after": sha_before_audit,
        "registry_sha256_after_audit": sha_before_audit,
        "verdict": CANDIDATE if candidates else "REJECTED_DISCOVERY",
        "candidates": candidates,
        "results": saved.rows,
    }
    markdown = _report_text(report, saved.rows)
    for path, payload in (
        *zip(paths.manifests, manifests, strict=True),
        (paths.report, _json(report)),
        (paths.markdown, markdown.encode()),
        (paths.audit, audit.encode()),
    ):
        _publish_file(path, payload)
    return markdown


def publish_sprint1(root: Path, *, expected_commit: str) -> str:
    """Recover files for an already registered run. There is no evaluation fallback."""
    root = root.resolve(strict=True)
    with _exclusive_attempt(root / DEFAULT_REGISTRY):
        saved = _Evidence.model_validate_json((root / ATTEMPT_DIR / "evidence.json").read_bytes())
        bundle, spec_sha = _load_spec(root)
        if expected_commit != saved.commit or saved.spec_sha != spec_sha:
            raise FxLoopError("recovery does not match the pinned commit and spec")
        return _finish(root, saved, bundle)


def run_sprint1(root: Path, *, expected_commit: str) -> str:
    """One committed DISCOVERY run, one transaction, no retry or Holdout call."""
    root = root.resolve(strict=True)
    registry = root / DEFAULT_REGISTRY
    attempt = root / ATTEMPT_DIR
    with _exclusive_attempt(registry):
        if attempt.exists() or attempt.is_symlink():
            raise FxLoopError("Sprint 1 attempt already consumed; do not reevaluate")
        inputs = _preflight(root, expected_commit=expected_commit)
        bundle, commit = inputs.bundle, inputs.commit
        today = datetime.now(UTC).date().isoformat()
        paths = _paths(root, today, bundle)
        if any(
            path.exists() or path.is_symlink() or not path.parent.is_dir()
            for path in (*paths.manifests, paths.report, paths.markdown, paths.audit)
        ):
            raise FxLoopError("missing evidence directory or existing Sprint 1 evidence")
        manifests = [
            _manifest(bundle, item, commit=commit, spec_sha=inputs.spec_sha)
            for item in bundle.hypotheses
        ]
        if (
            attempt.parent.is_symlink()
            or not _git(root, "check-ignore", "--", str(ATTEMPT_DIR / "attempt.json")).strip()
        ):
            raise FxLoopError("expected private scratch directory excluded from Git")
        attempt.mkdir(
            mode=0o700, parents=True
        )  # Durable, exclusive attempt flag before market I/O.
        _sync_dir(attempt.parent)
        _publish_file(
            attempt / "attempt.json",
            _json(
                {
                    "code_commit": commit,
                    "spec_sha256": inputs.spec_sha,
                    "created_utc": datetime.now(UTC).isoformat(),
                    "registry_sha256": PRIOR_SHA,
                }
            ),
        )
        market = _load_canonical(root, bundle)
        evaluation = evaluate_fx(market, bundle)
        results = evaluation.results
        n_dsr = len(inputs.prior) + len(results)
        entries = [
            _registration(result, manifest, n_dsr=n_dsr)
            for result, manifest in zip(results, manifests, strict=True)
        ]
        rows = tuple(
            _row(result, n=n, prereg=manifest)
            for n, (result, manifest) in enumerate(
                zip(results, manifests, strict=True), start=len(inputs.prior) + 1
            )
        )
        audit = _audit_body(market, results)
        saved = _Evidence(
            day=today,
            commit=commit,
            spec_sha=inputs.spec_sha,
            prior_rows_sha=_sha(_json([asdict(row) for row in inputs.prior])),
            prior_db_sha=PRIOR_SHA,
            rows=rows,
            audit=audit,
            cscv=asdict(evaluation.cscv),
        )
        _publish_file(attempt / "evidence.json", saved.model_dump_json().encode())
        if _clean_commit(root) != commit or _sha(registry.read_bytes()) != PRIOR_SHA:
            raise FxLoopError("the commit or registry changed since preflight")
        _FxRegistry(registry).append_sprint(
            commit=commit,
            spec_sha=inputs.spec_sha,
            bundle=bundle,
            prior=inputs.prior,
            entries=entries,
        )
        return _finish(root, saved, bundle, verify_audit=lambda: _audit_body(market, results))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("validate-spec", "preflight", "run", "publish"))
    parser.add_argument("--commit", help="exact committed preregistration SHA-1")
    args = parser.parse_args(argv)
    root = Path.cwd()
    if args.action == "validate-spec":
        bundle, sha = _load_spec(root)
        print(f"{bundle.sprint_id}: {len(bundle.hypotheses)} standalone trials, spec SHA-256 {sha}")
    else:
        commit = args.commit
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            parser.error("--commit must be the exact preregistered 40-hex git commit")
        if args.action == "preflight":
            frozen = _preflight(root, expected_commit=commit)
            print(
                f"Clean {frozen.commit}; {len(frozen.prior)} alpha trials; no market data opened."
            )
        elif args.action == "publish":
            print(publish_sprint1(root, expected_commit=commit))
        else:
            print(run_sprint1(root, expected_commit=commit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
