"""Disciplined research loop: causality gate, IC screen, walk-forward book, gauntlet.

Four stages run in this order on DISCOVERY bytes only, and a variant that fails a
stage is recorded as a trial with that stage's verdict instead of being quietly
edited and retried:

1. :func:`assert_causal` perturbs every feature strictly after a cut bar and
   refuses a builder whose own past moved.  Generated code additionally goes
   through ``genetics/gates/ast_audit`` and ``subprocess_isolation``.
2. :func:`panel_ic` measures cross-sectional rank and linear IC on
   non-overlapping windows. The pre-registered mode gates on a moving-block
   bootstrap t and the Edge Factory haircut.
3. :func:`simulate` is the walk-forward book: causal shift, 8h funding charged
   to the position that was open when it settled, the pre-registered cost model
   and the same model at exactly twice fees and slippage.
4. :func:`evaluate` is the ADR-017 gauntlet: Deflated Sharpe against the *real*
   ``n_trials_cumulative`` of the registry, CSCV/PBO, drawdown, and the 2x stress.

Every variant that reaches a stage is appended to :class:`TrialBook`, including
the rejects.  The only honest way to deflate a Sharpe ratio is to count the
searches that failed too.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal, Self

import numpy as np
import pandas as pd
import polars as pl
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from analytics.qualification.dsr import deflated_sharpe_ratio, probability_of_backtest_overfitting
from analytics.research.crypto_dataset import (
    HOLDOUT_START,
    SURVIVORSHIP_STATUS,
    V2_SURVIVORSHIP_STATUS,
    CryptoPanel,
    HoldoutAccessError,
    load_discovery_panel,
    pit_eligibility,
)
from analytics.research.crypto_dataset_v3 import V3_NAME, V3_START, V3_SURVIVORSHIP_STATUS
from analytics.research.crypto_families import (
    FAMILIES,
    Features,
    SignalBuilder,
    build_features,
    carry_crash_mask,
)
from analytics.research.factory.ic_screen import block_bootstrap_t
from analytics.research.registry import ResearchArtifactRegistry, TestKind, Trial

HOURS_PER_YEAR: Final[float] = 8760.0
C_CANDIDATE: Final[str] = "CANDIDATE_READY_FOR_HOLDOUT"
_HEX64: Final[re.Pattern[str]] = re.compile(r"[a-f0-9]{64}")
_HEX40: Final[re.Pattern[str]] = re.compile(r"[a-f0-9]{40}")


class ResearchLoopError(RuntimeError):
    """The loop cannot run the request it was given."""


class LookaheadError(ResearchLoopError):
    """A builder's own past changed when only its future was perturbed."""


_CADENCE_HOURS: Final[dict[str, int]] = {"1h": 1, "4h": 4, "8h": 8, "1d": 24, "1w": 168}


def cadence_hours(cadence: str) -> int:
    """Rebalance cadence in hours; KeyError is a programming error, not input."""
    return _CADENCE_HOURS[cadence]


class CostModel(BaseModel):
    """One frozen, symmetric cost model: fees and slippage per unit traded."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fee_bps: float = Field(default=4.5, ge=0.0, le=100.0)
    slippage_bps: float = Field(default=1.5, ge=0.0, le=100.0)
    funding_scale: float = Field(default=1.0, ge=0.0, le=1.0)

    @property
    def round_trip_bps(self) -> float:
        return self.fee_bps + self.slippage_bps


ScreenMode = Literal["rank_ic", "linear_ic"]


class Thresholds(BaseModel):
    """Pre-registered pass/fail lines. Frozen before the first run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    screen_mode: ScreenMode = "rank_ic"
    icir_haircut_min: float = Field(default=0.05, gt=0.0)
    ic_t_min: float = Field(default=2.5, gt=0.0)
    ic_haircut_pct: float = Field(default=30.0, ge=0.0, lt=100.0)
    ic_block_len: int = Field(default=8, ge=2)
    ic_boot: int = Field(default=1000, ge=100)
    sharpe_min: float = Field(default=0.50, gt=0.0)
    sharpe_2x_min: float = Field(default=0.25, gt=0.0)
    dsr_min: float = Field(default=0.95, gt=0.0, le=1.0)
    pbo_max: float = Field(default=0.50, gt=0.0, lt=1.0)
    max_drawdown: float = Field(default=0.15, gt=0.0, lt=1.0)
    positive_years_min: int = Field(default=3, ge=1, le=6)


_LOWER_SNAKE: Final[re.Pattern[str]] = re.compile(r"[a-z][a-z0-9_]{0,30}")


FamilyName = Literal[
    "funding_carry",
    "funding_filtered_momentum",
    "funding_filtered_momentum_neutral",
    "slow_funding_carry",
    "ts_mom_cs",
    "vol_breakout_cs",
    "idio_mom_btc_neutral_cs",
    "carry_trend_filtered_cs",
    "shock_reversal",
    "regime_ensemble",
    "bounded_ga",
]


class PITUniverse(BaseModel):
    """Eligibility for the next holding bar, evaluated after the decision close."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    min_history_bars: int = Field(default=180, ge=1)
    top_k: int = Field(default=32, ge=4)
    stale_bars: int = Field(default=2, ge=1)
    zombie_halt_guard: bool = False
    liquidation_bps_per_side: float = Field(default=8.0, ge=0, le=100)


class HypothesisSpec(BaseModel):
    """One frozen hypothesis: who pays for it, on what, and at which cost."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hypothesis_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{3,40}$")
    family: FamilyName
    economic_mechanism: str = Field(min_length=80, max_length=2000)
    universe_pin_sha256: str
    bar_timeframe: Literal["1h", "4h"]
    rebalance_cadence: Literal["1h", "4h", "8h", "1d", "1w"]
    ic_horizon_hours: int = Field(ge=1, le=720)
    max_params: int = Field(default=4, ge=1, le=4)
    direction_constraint: Literal["no_sign_flip"] = "no_sign_flip"
    target_vol: float = Field(default=0.15, gt=0.0, le=1.0)
    max_gross: float = Field(default=2.0, gt=0.0, le=2.0)
    max_net: float = Field(default=1.0, gt=0.0, le=1.0)
    pit_universe: PITUniverse | None = None
    no_trade_band: float = Field(default=0.0, ge=0.0, le=0.5)
    # In relative mode no_trade_band is the coefficient k, not a notional weight.
    no_trade_band_mode: Literal["absolute", "relative_per_name"] = "absolute"
    max_net_exposure: float = Field(default=0.05, ge=0.0, le=1.0)
    cost_model_base: CostModel = Field(default_factory=CostModel)
    cost_model_2x: CostModel = Field(
        default_factory=lambda: CostModel(fee_bps=9.0, slippage_bps=3.0)
    )
    variants: tuple[Mapping[str, float], ...] = Field(min_length=1, max_length=2)
    thresholds: Thresholds = Field(default_factory=Thresholds)

    @field_validator("universe_pin_sha256")
    @classmethod
    def _pin_is_hex(cls, value: str) -> str:
        if not _HEX64.fullmatch(value):
            raise ValueError("universe_pin_sha256 must be 64 lowercase hex characters")
        return value

    @field_validator("variants")
    @classmethod
    def _variants_are_small(
        cls, value: tuple[Mapping[str, float], ...]
    ) -> tuple[Mapping[str, float], ...]:
        for variant in value:
            for name, number in variant.items():
                if not _LOWER_SNAKE.fullmatch(name):
                    raise ValueError(f"parameter name {name!r} must be lower snake case")
                if not math.isfinite(float(number)):
                    raise ValueError(f"parameter {name!r} must be finite")
        return value

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        base, stress = self.cost_model_base, self.cost_model_2x
        for name in ("fee_bps", "slippage_bps"):
            if not math.isclose(getattr(stress, name), 2.0 * getattr(base, name), abs_tol=1e-9):
                raise ValueError(f"cost_model_2x.{name} must be exactly twice the base model")
        if not math.isclose(stress.funding_scale, base.funding_scale, abs_tol=1e-12):
            raise ValueError("the 2x stress may not alter funding: it is a real rate")
        step = cadence_hours(self.rebalance_cadence)
        if step % cadence_hours(self.bar_timeframe):
            raise ValueError("rebalance cadence must be a multiple of the bar timeframe")
        if self.ic_horizon_hours < step:
            raise ValueError("ic_horizon_hours must cover at least one rebalance")
        if self.ic_horizon_hours % self.horizon_hours:
            raise ValueError("ic_horizon_hours must be a multiple of the bar timeframe")
        for variant in self.variants:
            if len(variant) > self.max_params:
                raise ValueError(
                    f"{self.hypothesis_id}: variant carries {len(variant)} params > max_params"
                )
        return self

    @property
    def relative_band(self) -> bool:
        return self.no_trade_band_mode == "relative_per_name"

    @property
    def execution_net_cap(self) -> float:
        return min(self.max_net, self.max_net_exposure) if self.relative_band else self.max_net

    @property
    def horizon_hours(self) -> int:
        return cadence_hours(self.bar_timeframe)

    @property
    def rebalance_hours(self) -> int:
        return cadence_hours(self.rebalance_cadence)


class EnsembleSpec(BaseModel):
    """One conditional, pre-registered ensemble trial; no weight search."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ensemble_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{3,40}$")
    min_legs: int = Field(default=2, ge=2)
    weighting: Literal["equal_vol_infold"] = "equal_vol_infold"
    thresholds: Thresholds = Field(default_factory=Thresholds)
    selection: Literal["best_2x_sharpe_per_stage1_family"] | None = None

    @property
    def requires_stage2(self) -> bool:
        return self.ensemble_id == "S3-ENS"


class SprintBundle(BaseModel):
    """A pre-registered set of hypotheses that share one dataset pin."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sprint_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{3,60}$")
    hypotheses: tuple[HypothesisSpec, ...] = Field(min_length=1, max_length=8)
    notes: str = ""
    holdout_commitment_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    expected_prior_alpha_trials: int | None = Field(default=None, ge=0)
    dataset: Literal["crypto-perp-v1", "crypto-perp-v2", "crypto-perp-v3"] | None = None
    cscv_min_variants: Literal[4] = 4
    rejected_ic_diagnostics: bool = False
    ensemble: EnsembleSpec | None = None

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        seen = [item.hypothesis_id for item in self.hypotheses]
        if self.ensemble is not None:
            seen.append(self.ensemble.ensemble_id)
            if len({item.bar_timeframe for item in self.hypotheses}) != 1:
                raise ValueError("ensemble legs must share the same bar timeframe")
            if self.ensemble.requires_stage2 and any(
                item.pit_universe != self.hypotheses[0].pit_universe for item in self.hypotheses
            ):
                raise ValueError("S3-ENS legs must share the same PIT universe")
        if len(seen) != len(set(seen)):
            raise ValueError("hypothesis and ensemble IDs must be unique inside one sprint")
        return self


def load_spec(path: str | Path) -> HypothesisSpec | SprintBundle:
    """Read a JSON or YAML spec, single hypothesis or sprint bundle."""
    file = Path(path)
    text = file.read_text(encoding="utf-8")
    parsed: object = json.loads(text) if file.suffix.lower() == ".json" else yaml.safe_load(text)
    if isinstance(parsed, dict) and "hypotheses" in parsed:
        return SprintBundle.model_validate(parsed)
    return HypothesisSpec.model_validate(parsed)


@dataclass(frozen=True, slots=True)
class TrialBook:
    """The one writer of trials: every evaluation lands here, rejects included."""

    registry: ResearchArtifactRegistry
    prereg_sha256: str
    hypothesis_id: str
    dataset_pin_sha256: str
    git_commit: str
    test_kind: TestKind = "alpha"

    def recorded(self) -> int:
        rows = self.registry.list_trials(self.test_kind, limit=200)
        if not rows:
            return 0
        return max(row.n_trials_cumulative for row in rows)

    def record(
        self,
        *,
        trial_id: str,
        verdict: str,
        measured: int,
        metrics: Mapping[str, float | int | None],
    ) -> Trial:
        payload: dict[str, float | int | None] = {"measured": int(measured)}
        for key, value in metrics.items():
            payload[key] = value if measured else None
        return self.registry.record_trial(
            trial_id,
            hypothesis_id=self.hypothesis_id,
            prereg_sha256=self.prereg_sha256,
            dataset_pin_sha256=self.dataset_pin_sha256,
            git_commit=self.git_commit,
            test_kind=self.test_kind,
            metrics=payload,
            verdict=verdict,
        )


def signal_matrix(
    builder: SignalBuilder, features: Features, params: Mapping[str, float]
) -> np.ndarray:
    """Builder output as a finite ``(bars, symbols)`` weight matrix."""
    raw = np.asarray(builder(features, params), dtype=np.float64)
    if raw.shape != features.close.shape:
        raise ResearchLoopError(f"weights {raw.shape} do not match bars {features.close.shape}")
    if not np.isfinite(raw).all():
        raise ResearchLoopError("weights carry NaN or inf: an unobserved print is a flat book")
    return raw if features.eligible is None else np.where(features.eligible, raw, 0.0)


def perturb_after(features: Features, cut: int, *, seed: int = 7) -> Features:
    """The same panel with every observation strictly after ``cut`` shocked."""
    rows, columns = features.close.shape
    if not 0 <= cut < rows - 1:
        raise ResearchLoopError(f"cut {cut} is outside a {rows}-bar panel")
    rng = np.random.default_rng(seed)
    shape = (rows - cut - 1, columns)
    scale = np.exp(rng.normal(0.0, 0.6, size=shape))

    def multiply(matrix: np.ndarray) -> np.ndarray:
        out = matrix.copy()
        out[cut + 1 :] = out[cut + 1 :] * scale
        return out

    def add(matrix: np.ndarray, size: float) -> np.ndarray:
        out = matrix.copy()
        out[cut + 1 :] = out[cut + 1 :] + rng.uniform(size, 2.0 * size, size=shape)
        return out

    return Features(
        ts=features.ts.copy(),
        symbols=features.symbols,
        close=multiply(features.close),
        high=multiply(features.high),
        low=multiply(features.low),
        open=multiply(features.open),
        volume=add(features.volume, 1.0e6),
        quote_volume=add(features.quote_volume, 1.0e8),
        funding=add(features.funding, 1.0e-3),
        listed=features.listed.copy(),
        bar_hours=features.bar_hours,
        funding_alignment=features.funding_alignment,
        eligible=features.eligible,
        funding_known=features.funding_known,
    )


def assert_causal(
    builder: SignalBuilder, features: Features, params: Mapping[str, float], *, cut: int
) -> None:
    """Perturb bars after ``cut``; the signal at ``cut`` or before must not move.

    This is the mechanical zero-lookahead guarantee: it does not read the
    builder, it *runs* it twice and diffs the past cell by cell.
    """
    before = signal_matrix(builder, features, params)
    after = signal_matrix(builder, perturb_after(features, cut), params)
    left = before[: cut + 1].view(np.uint64)
    right = after[: cut + 1].view(np.uint64)
    if not np.array_equal(left, right):
        moved = int(np.count_nonzero(left != right))
        raise LookaheadError(
            f"signal over bars <= {cut} moved in {moved} cells when only the future changed"
        )


def audit_expression(source: str) -> dict[str, object]:
    """Static audit, then an isolated subprocess, before any generated code runs."""
    from genetics.gates.ast_audit import audit_source
    from genetics.gates.subprocess_isolation import run_isolation

    audit = audit_source(source)
    if not audit.passed:
        return {"passed": False, "stage": "ast_audit", "errors": list(audit.errors)}
    isolation = run_isolation(source)
    if not isolation.passed:
        return {
            "passed": False,
            "stage": "subprocess_isolation",
            "errors": [isolation.error or isolation.stderr],
            "exit_code": isolation.exit_code,
        }
    return {
        "passed": True,
        "stage": "ast_audit+subprocess_isolation",
        "nodes": audit.node_count,
        "class_name": audit.class_name,
    }


@dataclass(frozen=True, slots=True)
class ICReport:
    """Pre-registered fast screen verdict."""

    windows: int
    ic_mean: float | None
    ic_std: float | None
    icir: float | None
    icir_haircut: float | None
    t_block: float | None
    passes: bool
    price_ic_mean: float | None = None
    linear_ic_mean: float | None = None
    linear_ic_tstat: float | None = None
    rank_ic_mean: float | None = None
    rank_ic_tstat: float | None = None

    def metrics(self) -> dict[str, float | int | None]:
        return {
            "ic_windows": self.windows,
            "ic_mean": self.ic_mean,
            "price_ic_mean": self.price_ic_mean,
            "linear_ic_mean": self.linear_ic_mean,
            "linear_ic_tstat": self.linear_ic_tstat,
            "rank_ic_mean": self.rank_ic_mean,
            "rank_ic_tstat": self.rank_ic_tstat,
            "ic_std": self.ic_std,
            "icir": self.icir,
            "icir_haircut": self.icir_haircut,
            "ic_tstat": self.t_block,
        }


def _nan_row_mean(matrix: np.ndarray) -> np.ndarray:
    count = np.isfinite(matrix).sum(axis=1, keepdims=True)
    total = np.nansum(matrix, axis=1, keepdims=True)
    quotient: np.ndarray = np.divide(total, count, out=np.zeros_like(total), where=count > 0)
    return quotient


def _row_rank(matrix: np.ndarray) -> np.ndarray:
    """Ranks per row, centred: a constant column ranks to zero, not to a tie rank.

    Demeaning *after* ranking is what makes a flat signal score an honest zero
    IC; demeaning before and ranking the result silently invents a positive one.
    """
    ranked: np.ndarray = np.asarray(pd.DataFrame(matrix).rank(axis=1).to_numpy(), dtype=np.float64)
    centred: np.ndarray = ranked - _nan_row_mean(ranked)
    return centred


def cross_sectional_ic(
    weights: np.ndarray, forward: np.ndarray, *, mode: ScreenMode = "rank_ic", minimum: int = 4
) -> np.ndarray:
    """Spearman or weight-linear Pearson IC over the same observed pairs."""
    usable = np.isfinite(weights) & np.isfinite(forward)
    count = usable.sum(axis=1)
    left = np.where(usable, weights, np.nan)
    right = np.where(usable, forward, np.nan)
    if mode == "rank_ic":
        left, right = _row_rank(left), _row_rank(right)
    else:
        left, right = left - _nan_row_mean(left), right - _nan_row_mean(right)
    numerator = np.nansum(np.where(usable, left * right, 0.0), axis=1)
    denominator = np.sqrt(
        np.nansum(np.where(usable, left * left, 0.0), axis=1)
        * np.nansum(np.where(usable, right * right, 0.0), axis=1)
    )
    with np.errstate(invalid="ignore", divide="ignore"):
        ic = numerator / denominator
    return np.where(count >= minimum, ic, np.nan)


def forward_returns(close: np.ndarray, horizon: int) -> np.ndarray:
    """``forward[t] = close[t + horizon] / close[t] - 1``; the tail is unobserved."""
    forward = np.full_like(close, np.nan)
    forward[:-horizon] = close[horizon:] / close[:-horizon] - 1.0
    return forward


def _continuous_forward(features: Features, horizon: int) -> np.ndarray:
    """Identify forward windows with no missing slot on the shared time grid."""
    intervals = np.diff(features.ts) == np.timedelta64(features.bar_hours, "h")
    gaps = np.concatenate(([0], np.cumsum(~intervals)))
    return np.asarray(gaps[horizon:] == gaps[:-horizon], dtype=bool)


def _sharpe(series: np.ndarray, periods_per_year: float) -> float | None:
    clean = series[np.isfinite(series)]
    if clean.size < 48:
        return None
    spread = float(clean.std(ddof=1))
    if spread <= 0.0:
        return None
    return float(clean.mean() / spread * math.sqrt(periods_per_year))


def _max_drawdown(series: np.ndarray) -> float | None:
    clean = series[np.isfinite(series)]
    if clean.size < 2:
        return None
    if np.any(clean <= -1.0):
        return -1.0
    equity = np.cumprod(1.0 + clean)
    peak = np.maximum.accumulate(np.concatenate(([1.0], equity)))[1:]
    return float(np.min(equity / peak - 1.0))


@dataclass(frozen=True, slots=True)
class PITExecution:
    """Decision and observation masks aligned to realised P&L rows."""

    locked: np.ndarray
    stale: np.ndarray
    exited: np.ndarray
    price_observed: np.ndarray
    liquidation_bps: float
    zombie: np.ndarray


@dataclass(frozen=True, slots=True)
class Simulation:
    """Realised book of one variant, period expected to be one decision bar."""

    ts: np.ndarray
    net: np.ndarray
    gross: np.ndarray
    funding: np.ndarray
    costs: np.ndarray
    weights: np.ndarray
    turnover: np.ndarray
    unobserved_share: float | None
    periods_per_year: float
    btc_returns: np.ndarray | None = None
    mean_active_coins: float | None = None
    stale_liquidations: int | None = None
    universe_exit_liquidations: int | None = None
    stale_liquidation_cost: float | None = None
    universe_exit_liquidation_cost: float | None = None
    zombie_liquidations: int | None = None
    zombie_liquidation_cost: float | None = None
    exposure_cap_breach_bars: int = 0
    pit_execution: PITExecution | None = None
    zombie_audit: Mapping[str, object] | None = None
    funding_unobserved_held_bars: int | None = None
    symbols: tuple[str, ...] = ()
    positive_year_floor: str = ""

    @property
    def corr_with_btc(self) -> float | None:
        return (
            _paired_correlation(self.net, self.btc_returns)
            if self.btc_returns is not None
            else None
        )

    @property
    def mean_net_exposure(self) -> float | None:
        active = np.any(self.weights != 0.0, axis=1)
        return float(self.weights[active].sum(axis=1).mean()) if active.any() else None

    @property
    def mean_abs_net_exposure(self) -> float | None:
        active = np.any(self.weights != 0.0, axis=1)
        return float(np.abs(self.weights[active].sum(axis=1)).mean()) if active.any() else None

    @property
    def max_abs_net_exposure(self) -> float | None:
        return float(np.abs(self.weights.sum(axis=1)).max()) if self.weights.shape[0] else None

    @property
    def mean_gross_exposure(self) -> float | None:
        active = np.any(self.weights != 0.0, axis=1)
        return float(np.abs(self.weights[active]).sum(axis=1).mean()) if active.any() else None

    def sharpe(self) -> float | None:
        return _sharpe(self.net, self.periods_per_year)

    def gross_sharpe(self) -> float | None:
        return _sharpe(self.gross, self.periods_per_year)

    def max_drawdown(self) -> float | None:
        return _max_drawdown(self.net)

    def total(self) -> float | None:
        clean = self.net[np.isfinite(self.net)]
        if not clean.size:
            return None
        return float(np.prod(1.0 + clean) - 1.0)

    def turnover_daily(self) -> float | None:
        clean = self.turnover[np.isfinite(self.turnover)]
        if not clean.size:
            return None
        return float(clean.mean() * (self.periods_per_year / 365.0))

    def funding_share(self) -> float | None:
        observed = np.isfinite(self.gross) & np.isfinite(self.funding)
        funding = self.funding[observed]
        price = self.gross[observed] - funding
        absolute_pnl = float(np.sum(np.abs(price) + np.abs(funding)))
        if absolute_pnl <= 1e-12 or not math.isfinite(absolute_pnl):
            return None
        return float(funding.sum() / absolute_pnl)

    def annualized_bps(self, pnl: np.ndarray) -> float | None:
        clean = pnl[np.isfinite(pnl)]
        if not clean.size:
            return None
        return float(clean.mean() * self.periods_per_year * 1e4)

    def drag_bps(self) -> float | None:
        return self.annualized_bps(self.costs)

    def sharpe_by_year(self) -> dict[str, float | None]:
        years = self.ts.astype("datetime64[Y]").astype(int) + 1970
        result: dict[str, float | None] = {}
        for year in sorted({int(item) for item in years}):
            window = self.net[years == year]
            result[str(year)] = _sharpe(window, self.periods_per_year)
        return result

    def positive_years(self) -> int:
        return sum(
            1
            for year, value in self.sharpe_by_year().items()
            if year >= self.positive_year_floor and value is not None and value > 0.0
        )

    def flat_metrics(self, prefix: str) -> dict[str, float | int | None]:
        by_year = self.sharpe_by_year()
        return {
            f"{prefix}_bars": int(self.net.size),
            f"{prefix}_sharpe": self.sharpe(),
            f"{prefix}_gross_sharpe": self.gross_sharpe(),
            f"{prefix}_max_drawdown": self.max_drawdown(),
            f"{prefix}_total_return": self.total(),
            f"{prefix}_turnover_daily": self.turnover_daily(),
            f"{prefix}_funding_share": self.funding_share(),
            f"{prefix}_drag_bps": self.drag_bps(),
            f"{prefix}_unobserved_share": self.unobserved_share,
            f"{prefix}_corr_with_btc": self.corr_with_btc,
            f"{prefix}_mean_net_exposure": self.mean_net_exposure,
            f"{prefix}_mean_abs_net_exposure": self.mean_abs_net_exposure,
            f"{prefix}_max_abs_net_exposure": self.max_abs_net_exposure,
            f"{prefix}_exposure_cap_breach_bars": self.exposure_cap_breach_bars,
            f"{prefix}_mean_gross_exposure": self.mean_gross_exposure,
            f"{prefix}_mean_active_coins": self.mean_active_coins,
            f"{prefix}_stale_liquidations": self.stale_liquidations,
            f"{prefix}_zombie_liquidations": self.zombie_liquidations,
            f"{prefix}_zombie_liquidation_cost": self.zombie_liquidation_cost,
            **(
                {f"{prefix}_funding_unobserved_held_bars": self.funding_unobserved_held_bars}
                if self.funding_unobserved_held_bars is not None
                else {}
            ),
            f"{prefix}_universe_exit_liquidations": self.universe_exit_liquidations,
            f"{prefix}_stale_liquidation_cost": self.stale_liquidation_cost,
            f"{prefix}_universe_exit_liquidation_cost": self.universe_exit_liquidation_cost,
            **{f"{prefix}_sharpe_{year}": value for year, value in by_year.items()},
        }


def _paired_correlation(left: np.ndarray, right: np.ndarray) -> float | None:
    matched = np.isfinite(left) & np.isfinite(right)
    a, b = left[matched], right[matched]
    if a.size < 2 or np.ptp(a) == 0.0 or np.ptp(b) == 0.0:
        return None
    value = float(np.corrcoef(a, b)[0, 1])
    return value if math.isfinite(value) else None


def _held_targets(target: np.ndarray, step: int, band: float) -> np.ndarray:
    held = target.copy()
    if band == 0.0:
        # Preserve the previous path (including exact rounding and signed zeros).
        if step > 1:
            for row in range(1, target.shape[0]):
                if row % step:
                    held[row] = held[row - 1]
        return held
    previous = np.zeros(target.shape[1], dtype=target.dtype)
    for row in range(0, target.shape[0], step):
        # A flat target exits only when the current holding spans the band too.
        previous = np.where(np.abs(target[row] - previous) >= band, target[row], previous)
        held[row : row + step] = previous
    return held


def _guard_halted_bars(features: Features) -> tuple[Features, np.ndarray]:
    """A closed decision bar provides execution evidence for the next bar only."""
    if "BTCUSDT" not in features.symbols:
        raise ResearchLoopError("zombie guard requires BTCUSDT as the market activity reference")
    btc = features.symbols.index("BTCUSDT")
    active_market = features.quote_volume[:, btc, None] > 0
    zero_size = (features.quote_volume <= 0) | (features.volume <= 0)
    halted = active_market & zero_size
    funded = (features.quote_volume > 0) & (features.volume > 0) & np.isfinite(features.close)
    return replace(
        features,
        close=np.where(halted, np.nan, features.close),
        high=np.where(halted, np.nan, features.high),
        low=np.where(halted, np.nan, features.low),
        open=np.where(halted, np.nan, features.open),
        funding=np.where(funded, features.funding, 0.0),
    ), halted


def _pit_masks(features: Features, spec: PITUniverse) -> tuple[np.ndarray, np.ndarray]:
    return pit_eligibility(
        features.close,
        features.quote_volume,
        bar_hours=features.bar_hours,
        min_history_bars=spec.min_history_bars,
        top_k=spec.top_k,
        stale_bars=spec.stale_bars,
        tradable=features.funding_known,
    )


def _signal_holdings(
    target: np.ndarray,
    step: int,
    spec: HypothesisSpec,
    eligible: np.ndarray,
    forced: np.ndarray,
    long_veto: np.ndarray,
) -> np.ndarray:
    held = np.zeros_like(target)
    previous = np.zeros(target.shape[1])
    for row in range(target.shape[0]):
        # Risk exits bypass both the scheduled rebalance and the no-trade band.
        veto = eligible[row] & long_veto[row]
        previous = np.where(forced[row] | (veto & (previous > 0)), 0.0, previous)
        if row % step == 0:
            desired = np.where(veto & (target[row] > 0), 0.0, target[row])
            band = spec.no_trade_band
            if spec.relative_band:
                active = (
                    eligible[row]
                    if spec.pit_universe is not None
                    else eligible[row] & (desired != 0)
                )
                band /= max(1, int(active.sum()))
                if not np.any(desired[eligible[row]]):
                    band = 0.0  # A completely flat signal may always exit.
            update = eligible[row] & (np.abs(desired - previous) >= band)
            previous = np.where(update, desired, previous)
        held[row] = previous
    return held


_EXPOSURE_TOL: Final[float] = 1e-12


def _cap_quoted_book(
    desired: np.ndarray,
    previous: np.ndarray,
    *,
    locked: np.ndarray,
    eligible: np.ndarray,
    long_veto: np.ndarray,
    max_gross: float,
    max_net: float,
) -> np.ndarray:
    """Preserve stale lots; trim only the excess net on tradable, dominant names.

    If a fixed lot alone would breach the net cap, restore eligible hedges up
    to their intended or previously held size before reporting an infeasible row.
    """
    frozen = np.where(locked, previous, 0.0)
    remaining_gross = max(0.0, max_gross - float(np.abs(frozen).sum()))
    allowed = eligible & ~locked
    intended = np.where(allowed & ~(long_veto & (desired > 0)), desired, 0.0)
    book = intended.copy()
    gross = float(np.abs(book).sum())
    if gross > remaining_gross:
        book *= remaining_gross / gross
    net = float(frozen.sum() + book.sum())
    excess = abs(net) - max_net
    if excess > _EXPOSURE_TOL:
        side = math.copysign(1.0, net)
        overweight = side * book > 0
        mass = float(np.abs(book[overweight]).sum())
        if mass > 0:
            book[overweight] *= 1.0 - min(1.0, excess / mass)
        if excess > mass:
            hedge = np.where(
                allowed & ~((side < 0) & long_veto),
                np.maximum(np.maximum(-side * previous, -side * intended), 0),
                0,
            )
            spare = np.maximum(hedge - np.maximum(-side * book, 0), 0)
            room = min(float(spare.sum()), max(0.0, remaining_gross - float(np.abs(book).sum())))
            if room > 0:
                book -= side * spare * (min(room, excess - mass) / float(spare.sum()))
    return np.asarray(frozen + book)


def _cap_breach_count(weights: np.ndarray, *, max_gross: float, max_net: float) -> int:
    return int(
        np.count_nonzero(
            (np.abs(weights.sum(axis=1)) > max_net + _EXPOSURE_TOL)
            | (np.abs(weights).sum(axis=1) > max_gross + _EXPOSURE_TOL)
        )
    )


def _last_mark_forward(close: np.ndarray) -> np.ndarray:
    """Recognize a recovered print only when observed. Gaps keep the last mark."""
    mark = pd.DataFrame(close).ffill().to_numpy()
    forward = forward_returns(mark, 1)
    forward[:-1] = np.where(np.isfinite(close[1:]), forward[:-1], np.nan)
    return forward


_COLLAPSES: Final = {"LUNAUSDT": "2022-05", "SRMUSDT": "2022-11"}


def _zombie_audit(
    *,
    symbols: tuple[str, ...],
    decisions: np.ndarray,
    zombie: np.ndarray,
    liquidated: np.ndarray,
    liquidation_bps: float,
) -> dict[str, object]:
    audit: dict[str, object] = {}
    months = decisions.astype("datetime64[M]")
    for symbol, month in _COLLAPSES.items():
        if symbol not in symbols:
            continue
        col = symbols.index(symbol)
        window = months == np.datetime64(month, "M")
        ledger = liquidated[:, col]
        traded = ledger[window]
        marks = np.flatnonzero(zombie[:, col] & window)
        audit[symbol] = {
            "month_utc": month,
            "guarded_bars": int(marks.size),
            "first_guarded_bar_open_utc": str(decisions[marks[0]]) + "Z" if marks.size else None,
            "liquidations_full_discovery": int(np.count_nonzero(ledger)),
            "liquidations": int(np.count_nonzero(traded)),
            "liquidated_notional": float(traded.sum()),
            "cost_bps_per_side": liquidation_bps,
            "cost_nav_fraction": float(traded.sum() * liquidation_bps / 1e4),
        }
    return audit


def simulate_crypto(
    *,
    features: Features,
    weights: np.ndarray,
    spec: HypothesisSpec,
    cost: CostModel,
    stress: bool | None = None,
) -> Simulation:
    """Hold the close-of-``t`` decision through bar ``t + 1``.

    P&L is stamped with the held bar's open label and uses its close and funding.
    Volatility sizing uses only realised price returns through bar ``t``.
    """
    pit = spec.pit_universe
    zombie = np.zeros(features.close.shape, dtype=bool)
    if pit is not None and pit.zombie_halt_guard:
        features, zombie = _guard_halted_bars(features)
    horizon = features.bar_hours
    if horizon != spec.horizon_hours:
        raise ResearchLoopError("feature grid differs from the hypothesis bar timeframe")
    bars_per_year = HOURS_PER_YEAR / horizon
    continuous = _continuous_forward(features, 1)
    forward = forward_returns(features.close, 1)
    forward[:-1] = np.where(continuous[:, None], forward[:-1], np.nan)
    target = np.nan_to_num(np.asarray(weights, dtype=np.float64), nan=0.0)

    step = max(1, spec.rebalance_hours // horizon)
    observed_now = np.isfinite(features.close) & (features.close > 0)
    stale = exiting = np.zeros_like(observed_now)
    eligible = observed_now & features.listed
    if pit is not None:
        if not continuous.all():
            raise ResearchLoopError("PIT execution requires a regular grid, including missing bars")
        eligible, stale = _pit_masks(features, pit)
        eligible &= features.listed
        stale &= ~zombie
        exiting = observed_now & ~eligible
        forward = _last_mark_forward(features.close)
    is_carry = spec.family == "carry_trend_filtered_cs"
    long_veto = (
        carry_crash_mask(replace(features, eligible=eligible))
        if is_carry
        else np.zeros_like(eligible)
    )
    guarded = pit is not None or spec.relative_band or is_carry
    held = (
        _signal_holdings(target, step, spec, eligible, stale | exiting | zombie, long_veto)
        if guarded
        else _held_targets(target, step, spec.no_trade_band)
    )

    unit = np.nansum(held * forward, axis=1)
    unit[~np.isfinite(forward).any(axis=1)] = np.nan
    window = max(48, round(30 * 24 / horizon))
    realised = pd.Series(unit).rolling(window, min_periods=window // 3).std().shift(1)
    annual = realised.to_numpy() * math.sqrt(bars_per_year)
    # An observed zero-volatility window uses the cap; an unobserved warm-up stays flat.
    leverage = np.divide(
        spec.target_vol, annual, out=np.full_like(annual, spec.max_gross), where=annual > 1e-9
    )
    leverage = np.where(np.isfinite(annual), leverage, 0.0)
    if spec.relative_band:
        # Sizing happens on the same schedule as the signal, not as an
        # unbanded resizing trade on every hourly print.
        leverage = leverage[np.arange(len(leverage)) // step * step]
    scaled = held * np.clip(leverage, 0.0, spec.max_gross)[:, None]

    locked = (
        (~observed_now & ~stale & ~zombie)[:-1] if pit is not None else np.zeros_like(eligible[:-1])
    )
    if guarded:
        prior = np.zeros(scaled.shape[1])
        for row in range(max(0, scaled.shape[0] - 1)):
            wish = prior if spec.relative_band and row % step else scaled[row]
            scaled[row] = _cap_quoted_book(
                wish,
                prior,
                locked=locked[row],
                eligible=eligible[row],
                long_veto=long_veto[row],
                max_gross=spec.max_gross,
                max_net=spec.execution_net_cap,
            )
            prior = scaled[row]
    else:
        magnitude = np.abs(scaled).sum(axis=1, keepdims=True)
        scaled = np.where(
            magnitude > spec.max_gross,
            scaled / np.where(magnitude > 0.0, magnitude, 1.0) * spec.max_gross,
            scaled,
        )
        net_now = scaled.sum(axis=1, keepdims=True)
        heavy = np.abs(net_now) > spec.max_net
        with np.errstate(invalid="ignore", divide="ignore"):
            shrink = np.where(heavy, spec.max_net / np.abs(net_now), 1.0)
        scaled = scaled * np.nan_to_num(shrink, nan=1.0)

    scaled = scaled[:-1]
    previous = _previous_weights(scaled)
    turnover = np.abs(scaled - previous).sum(axis=1)
    observed = np.isfinite(forward[:-1])
    price_pnl = np.nansum(scaled * forward[:-1], axis=1)
    funding_rates = np.nan_to_num(features.funding[1:], nan=0.0)
    funding_pnl = -np.nansum(scaled * funding_rates, axis=1) * cost.funding_scale
    funding_pnl[~continuous] = np.nan
    unknown_bars = None
    if features.funding_known is not None:
        missing = ~(features.funding_known[1:] | zombie[1:])
        unobserved = np.any((scaled != 0.0) & missing, axis=1)
        funding_pnl[unobserved] = np.nan
        unknown_bars = int(unobserved.sum())
    gross = price_pnl + funding_pnl
    costs = turnover * cost.round_trip_bps / 1e4
    liquidation_metrics: dict[str, float | int] = {}
    execution = audit = None
    if pit is not None:
        if stress is None:
            stress = cost == spec.cost_model_2x and cost != spec.cost_model_base
        liquidation_rate = (
            max(cost.round_trip_bps, pit.liquidation_bps_per_side * (2.0 if stress else 1.0)) / 1e4
        )
        liquidation_metrics["mean_active_coins"] = (
            float(eligible[:-1].sum(axis=1).mean()) if eligible.shape[0] > 1 else 0.0
        )
        execution = PITExecution(
            locked, stale[:-1], exiting[:-1], observed, liquidation_rate * 1e4, zombie[:-1]
        )
        for reason, mask in (("stale", stale), ("universe_exit", exiting), ("zombie", zombie)):
            liquidated = np.where(mask[:-1], np.abs(previous), 0.0)
            liquidated_notional = liquidated.sum(axis=1)
            costs += liquidated_notional * (liquidation_rate - cost.round_trip_bps / 1e4)
            liquidation_metrics[f"{reason}_liquidations"] = int(np.count_nonzero(liquidated))
            liquidation_metrics[f"{reason}_liquidation_cost"] = float(
                liquidated_notional.sum() * liquidation_rate
            )
            if reason == "zombie" and features.funding_known is not None:
                audit = _zombie_audit(
                    symbols=features.symbols,
                    decisions=features.ts[:-1],
                    zombie=zombie[:-1],
                    liquidated=liquidated,
                    liquidation_bps=liquidation_rate * 1e4,
                )
    net = gross - costs
    exposure = np.abs(scaled).sum()
    seen = np.where(observed, np.abs(scaled), 0.0).sum()
    unobserved = float(1.0 - seen / exposure) if exposure > 0.0 else None

    return Simulation(
        ts=features.ts[1:],
        net=net,
        gross=gross,
        funding=funding_pnl,
        costs=costs,
        weights=scaled,
        turnover=turnover,
        unobserved_share=unobserved,
        periods_per_year=bars_per_year,
        btc_returns=forward[:-1, features.symbols.index("BTCUSDT")]
        if "BTCUSDT" in features.symbols
        else None,
        mean_active_coins=liquidation_metrics.get("mean_active_coins"),
        stale_liquidations=int(liquidation_metrics["stale_liquidations"])
        if liquidation_metrics
        else None,
        universe_exit_liquidations=int(liquidation_metrics["universe_exit_liquidations"])
        if liquidation_metrics
        else None,
        stale_liquidation_cost=liquidation_metrics.get("stale_liquidation_cost"),
        universe_exit_liquidation_cost=liquidation_metrics.get("universe_exit_liquidation_cost"),
        exposure_cap_breach_bars=_cap_breach_count(
            scaled, max_gross=spec.max_gross, max_net=spec.execution_net_cap
        ),
        pit_execution=execution,
        zombie_liquidations=int(liquidation_metrics["zombie_liquidations"])
        if execution is not None
        else None,
        zombie_liquidation_cost=liquidation_metrics.get("zombie_liquidation_cost"),
        zombie_audit=audit,
        funding_unobserved_held_bars=unknown_bars,
        symbols=features.symbols,
        positive_year_floor="2021" if features.funding_known is not None else "",
    )


@dataclass(frozen=True, slots=True)
class Verdict:
    """One honest sentence plus the numbers that earned it."""

    name: str
    dsr: float | None
    pbo: float | None
    positive_years: int
    reasons: tuple[str, ...]


def candidate_pbo(
    series: Sequence[np.ndarray], *, n_splits: int = 8, minimum_variants: int = 4
) -> float | None:
    """CSCV on all input variants, over their intersection of observed periods.

    A missing or degenerate input invalidates the matrix, not just its own row.
    CSCV requires at least four standalone configurations.
    """
    if len(series) < max(4, minimum_variants) or len({item.size for item in series}) != 1:
        return None
    matrix = np.vstack(series)
    matrix = matrix[:, np.isfinite(matrix).all(axis=0)]
    length = matrix.shape[1]
    trimmed = length - length % n_splits
    if trimmed < 64:
        return None
    matrix = matrix[:, -trimmed:]
    if np.any(np.ptp(matrix, axis=1) == 0.0):
        return None
    try:
        result = probability_of_backtest_overfitting(matrix, n_splits=n_splits)
    except (ValueError, FloatingPointError):
        return None
    value = result.get("pbo")
    return _number(value) if isinstance(value, (int, float)) else None


def judge(
    *,
    base: Simulation,
    stress: Simulation,
    ic: ICReport,
    thresholds: Thresholds,
    n_trials: int,
    pbo: float | None,
) -> Verdict:
    """ADR-017 gauntlet, in the order that names the *first* binding constraint."""
    if not ic.passes:
        return Verdict("REJECTED_IC", None, None, base.positive_years(), (_ic_failure(thresholds),))
    return _judge_performance(
        base=base, stress=stress, thresholds=thresholds, n_trials=n_trials, pbo=pbo
    )


def _ic_failure(thresholds: Thresholds) -> str:
    return f"{thresholds.screen_mode} below Stage 1 threshold"


def _judge_performance(
    *,
    base: Simulation,
    stress: Simulation,
    thresholds: Thresholds,
    n_trials: int,
    pbo: float | None,
) -> Verdict:
    base_sharpe = base.sharpe()
    stress_sharpe = stress.sharpe()
    dsr = _number(
        deflated_sharpe_ratio(
            base.net, n_trials=n_trials, periods_per_year=round(base.periods_per_year)
        )
    )
    pbo = _number(pbo)
    drawdown = base.max_drawdown()
    years = base.positive_years()

    if base.exposure_cap_breach_bars or stress.exposure_cap_breach_bars:
        return Verdict(
            "REJECTED_EXPOSURE_CAP", dsr, pbo, years, ("a frozen position breached a risk cap",)
        )
    if stress_sharpe is None or stress_sharpe <= 0.0:
        return Verdict("REJECTED_COST_STRESS", dsr, pbo, years, ("2x costs erase the net return",))
    if stress_sharpe < thresholds.sharpe_2x_min:
        return Verdict("REJECTED_COST_STRESS", dsr, pbo, years, ("2x net Sharpe below threshold",))
    stress_total = stress.total()
    if stress_total is None or stress_total <= 0.0:
        return Verdict("REJECTED_COST_STRESS", dsr, pbo, years, ("2x book ends below water",))
    if drawdown is None or drawdown <= -thresholds.max_drawdown:
        return Verdict("REJECTED_DRAWDOWN", dsr, pbo, years, ("drawdown above the hard limit",))
    if base_sharpe is None or base_sharpe < thresholds.sharpe_min:
        return Verdict("REJECTED_SHARPE", dsr, pbo, years, ("net Sharpe below the bar",))
    if years < thresholds.positive_years_min:
        return Verdict(
            "REJECTED_REGIME_DECAY", dsr, pbo, years, ("profitable in too few calendar years",)
        )
    if dsr is None:
        return Verdict("REJECTED_DSR_UNMEASURED", None, pbo, years, ("deflated Sharpe unmeasured",))
    if dsr < thresholds.dsr_min:
        return Verdict("REJECTED_DSR", dsr, pbo, years, ("deflated Sharpe below the bar",))
    if pbo is None:
        return Verdict(
            "REJECTED_PBO_UNMEASURED", dsr, None, years, ("search overfitting unmeasured",)
        )
    if pbo >= thresholds.pbo_max:
        return Verdict("REJECTED_PBO", dsr, pbo, years, ("PBO says the selection does not hold",))
    return Verdict(C_CANDIDATE, dsr, pbo, years, ("survived every stage on DISCOVERY only",))


@dataclass(frozen=True, slots=True)
class GaBudget:
    """A deliberately starved genetic search: at most four genes, 25 evaluations."""

    genes: int = 4
    population: int = 5
    generations: int = 4
    seed: int = 20261201

    @property
    def evaluations(self) -> int:
        return self.population * (self.generations + 1)


def genome_to_params(genome: Sequence[float]) -> dict[str, float]:
    """Decode one bounded genome into family parameters (all in [0, 1] except lookback)."""
    values = [min(1.0, max(0.0, float(gene))) for gene in genome]
    while len(values) < 4:
        values.append(0.0)
    return {
        "carry_weight": values[0],
        "momentum_weight": values[1],
        "shock_weight": values[2],
        "lookback_hours": 240.0 + 1200.0 * values[3],
    }


def run_bounded_ga_discovery(
    *, evaluate: Callable[[tuple[float, ...]], float], budget: GaBudget
) -> tuple[tuple[float, ...], float]:
    """DEAP search with a hard evaluation ceiling; every individual is counted.

    ``evaluate`` is called exactly ``budget.evaluations`` times (population times
    generations + 1), duplicates included: a duplicate genome is still a
    decision someone made, and the DSR must discount it.
    """
    import random

    from deap import algorithms, base, creator, tools

    if not 1 <= budget.genes <= 4:
        raise ResearchLoopError("the gauntlet allows at most four genes")
    if budget.population < 2 or budget.generations < 1:
        raise ResearchLoopError("a genetic search needs at least two individuals")

    suffix = f"{budget.seed}_{budget.population}_{budget.generations}"
    fitness_name = f"OracleCryptoFitness_{suffix}"
    individual_name = f"OracleCryptoIndividual_{suffix}"
    creator.create(fitness_name, base.Fitness, weights=(1.0,))
    fitness = getattr(creator, fitness_name)
    creator.create(individual_name, list, fitness=fitness)
    individual = getattr(creator, individual_name)
    random.seed(budget.seed)
    try:
        toolbox = base.Toolbox()
        toolbox.register("attr_float", random.random)
        toolbox.register(
            "individual", tools.initRepeat, individual, toolbox.attr_float, n=budget.genes
        )
        toolbox.register("population", tools.initRepeat, list, toolbox.individual)
        toolbox.register(
            "evaluate", lambda genome: (evaluate(tuple(float(gene) for gene in genome)),)
        )
        toolbox.register("mate", tools.cxBlend, alpha=0.4)
        toolbox.register("mutate", tools.mutGaussian, mu=0.0, sigma=0.25, indpb=0.5)
        toolbox.register("select", tools.selTournament, tournsize=2)
        population = toolbox.population(n=budget.population)
        hall = tools.HallOfFame(1)
        algorithms.eaSimple(
            population,
            toolbox,
            cxpb=0.5,
            mutpb=0.3,
            ngen=budget.generations,
            stats=None,
            halloffame=hall,
            verbose=False,
        )
        best = (
            tuple(float(gene) for gene in hall[0])
            if hall
            else tuple(0.25 for _ in range(budget.genes))
        )
        best_score = float(hall[0].fitness.values[0]) if hall else 0.0
        return best, best_score
    finally:
        for name in (individual_name, fitness_name):
            if hasattr(creator, name):
                delattr(creator, name)


def _number(value: float | int | None) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def head_commit(repo_root: Path) -> str:
    """The commit the sprint is pinned to; a git failure is not a valid pin."""
    import subprocess

    completed = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    head = completed.stdout.strip()
    if completed.returncode or not _HEX40.fullmatch(head):
        raise ResearchLoopError(f"cannot read the pinned commit at {repo_root}")
    return head


def _screen_ic(sampled: np.ndarray, thresholds: Thresholds, seed: int) -> ICReport:
    usable = sampled[np.isfinite(sampled)]
    windows = int(usable.size)
    if windows < 4:
        return ICReport(windows, None, None, None, None, None, False)

    mean = float(usable.mean())
    spread = float(usable.std(ddof=1))
    icir = mean / spread if spread > 0.0 else None
    block = min(thresholds.ic_block_len, windows)
    t_block = block_bootstrap_t(usable, block, thresholds.ic_boot, seed)
    t_stat = t_block if math.isfinite(t_block) else None
    haircut = icir * (1.0 - thresholds.ic_haircut_pct / 100.0) if icir is not None else None
    passes = bool(
        mean > 0.0
        and haircut is not None
        and haircut > thresholds.icir_haircut_min
        and t_stat is not None
        and t_stat > thresholds.ic_t_min
    )
    return ICReport(windows, mean, spread, icir, haircut, t_stat, passes)


def panel_ic(
    *, features: Features, weights: np.ndarray, horizon: int, thresholds: Thresholds, seed: int = 42
) -> ICReport:
    """Measure both total-return ICs; price-only IC retains the historical rank definition."""
    if not 1 <= horizon < features.close.shape[0]:
        return ICReport(0, None, None, None, None, None, False)
    price_fwd = forward_returns(features.close, horizon)
    price_fwd[:-horizon] = np.where(
        _continuous_forward(features, horizon)[:, None], price_fwd[:-horizon], np.nan
    )
    paid = np.cumsum(np.nan_to_num(features.funding, nan=0.0), axis=0)
    price = price_fwd[::horizon]
    total_fwd = price_fwd.copy()
    total_fwd[:-horizon] -= paid[horizon:] - paid[:-horizon]
    if features.funding_known is not None:
        missed = np.cumsum(~features.funding_known, axis=0)
        total_fwd[:-horizon] = np.where(
            missed[horizon:] == missed[:-horizon], total_fwd[:-horizon], np.nan
        )
    sample = weights[::horizon]
    if features.eligible is not None:
        sample = np.where(features.eligible[::horizon], sample, np.nan)
    total = total_fwd[::horizon]
    price_sample = cross_sectional_ic(sample, price)
    price_sample = price_sample[np.isfinite(price_sample)]
    rank = _screen_ic(cross_sectional_ic(sample, total), thresholds, seed)
    linear = _screen_ic(cross_sectional_ic(sample, total, mode="linear_ic"), thresholds, seed)
    return replace(
        linear if thresholds.screen_mode == "linear_ic" else rank,
        price_ic_mean=float(price_sample.mean()) if price_sample.size >= 4 else None,
        linear_ic_mean=linear.ic_mean,
        linear_ic_tstat=linear.t_block,
        rank_ic_mean=rank.ic_mean,
        rank_ic_tstat=rank.t_block,
    )


def _manifest_payload(
    spec: HypothesisSpec,
    *,
    dataset: str,
    holdout: str | None,
    commit: str,
    survivorship_status: str = SURVIVORSHIP_STATUS,
    discovery_start: str = "2022-01-01",
) -> bytes:
    """The frozen bytes a trial is bound to; registered before the first evaluation."""
    document = {
        "bl_id": "G5-CRYPTO",
        "variant_name": spec.hypothesis_id,
        "code_commit": commit,
        "parameters": {
            "family": spec.family,
            "bar_timeframe": spec.bar_timeframe,
            "rebalance_cadence": spec.rebalance_cadence,
            "ic_horizon_hours": spec.ic_horizon_hours,
            "max_params": spec.max_params,
            "direction_constraint": spec.direction_constraint,
            "target_vol": spec.target_vol,
            "max_gross": spec.max_gross,
            "max_net": spec.max_net,
            "no_trade_band": spec.no_trade_band,
            **(
                {
                    "no_trade_band_mode": spec.no_trade_band_mode,
                    "max_net_exposure": spec.max_net_exposure,
                }
                if spec.relative_band
                else {}
            ),
            **({"pit_universe": spec.pit_universe.model_dump()} if spec.pit_universe else {}),
            "cost_model_base": spec.cost_model_base.model_dump(),
            "cost_model_2x": spec.cost_model_2x.model_dump(),
            "variants": [dict(variant) for variant in spec.variants],
        },
        "sample_window": {
            "qualification_start": discovery_start,
            "qualification_end": "2025-06-30",
            "holdout_start": "2025-07-01",
        },
        "pre_registered_thresholds": spec.thresholds.model_dump(),
        "extra": {
            "dataset_pin_sha256": dataset,
            "test_kind": "alpha",
            "holdout_sha256": None,
            "holdout_commitment_sha256": holdout,
            "economic_mechanism": spec.economic_mechanism,
            "survivorship_bias_status": survivorship_status,
        },
    }
    return json.dumps(document, sort_keys=True, indent=2).encode("utf-8")


def _ensemble_manifest(
    spec: EnsembleSpec,
    *,
    preregs: Mapping[str, str],
    dataset: str,
    holdout: str | None,
    commit: str,
    discovery_start: str = "2022-01-01",
) -> bytes:
    document = {
        "bl_id": "G5-CRYPTO",
        "variant_name": spec.ensemble_id,
        "code_commit": commit,
        "parameters": {
            "min_legs": spec.min_legs,
            "weighting": spec.weighting,
            "leg_preregs": dict(preregs),
            "selection": (
                "equal within family, only Stage 1 + Stage 2 survivors; "
                "2x Sharpe >= 0.25, positive 2x total return and base MaxDD <= 15%"
                if spec.requires_stage2
                else "highest net Sharpe at 2x costs per Stage 1 passing family, tie by ID"
                if spec.selection is not None
                else "equal within each Stage 1 passing family"
            ),
            "volatility_sizing": (
                "30-day trailing base-net family volatility, lagged one bar within calendar year; "
                "flat until every estimate is available"
            ),
        },
        "sample_window": {
            "qualification_start": discovery_start,
            "qualification_end": "2025-06-30",
            "holdout_start": "2025-07-01",
        },
        "pre_registered_thresholds": spec.thresholds.model_dump(),
        "extra": {
            "dataset_pin_sha256": dataset,
            "test_kind": "alpha",
            "holdout_sha256": None,
            "holdout_commitment_sha256": holdout,
            "economic_mechanism": _ENSEMBLE_MECHANISM,
        },
    }
    return json.dumps(document, sort_keys=True, indent=2).encode("utf-8")


def recorded_trials(registry: ResearchArtifactRegistry) -> int:
    """Highest ``n_trials_cumulative`` any alpha trial has reached, 0 when empty."""
    rows = registry.list_trials("alpha", limit=200)
    if not rows:
        return 0
    return max(row.n_trials_cumulative for row in rows)


def _ensure_hypothesis(
    registry: ResearchArtifactRegistry, hypothesis_id: str, statement: str
) -> None:
    import sqlite3

    with suppress(sqlite3.IntegrityError):
        registry.register_hypothesis(hypothesis_id, statement)


def _register_prereg(
    registry: ResearchArtifactRegistry,
    *,
    hypothesis_id: str,
    mechanism: str,
    payload: bytes,
    path: Path,
    dataset: str,
    commit: str,
    repo_root: Path,
    verify_tree: bool,
) -> str:
    import sqlite3

    from analytics.research.factory.prereg import register_verified_prereg

    _ensure_hypothesis(registry, hypothesis_id, mechanism)
    digest = hashlib.sha256(payload).hexdigest()
    try:
        if verify_tree:
            return register_verified_prereg(
                registry,
                path,
                hypothesis_id=hypothesis_id,
                dataset_pin_sha256=dataset,
                test_kind="alpha",
                repo_root=repo_root,
            )
        return registry.register_prereg(
            hypothesis_id, payload, dataset_pin_sha256=dataset, git_commit=commit, test_kind="alpha"
        )
    except sqlite3.IntegrityError:
        return digest


@dataclass(frozen=True, slots=True)
class VariantResult:
    spec: HypothesisSpec
    params: Mapping[str, float]
    ic: ICReport | None
    base: Simulation | None
    stress: Simulation | None
    verdict: str
    reasons: tuple[str, ...]
    dsr: float | None
    pbo: float | None
    taker_sharpe: float | None = None

    @property
    def rejected(self) -> bool:
        return self.verdict != C_CANDIDATE


def _previous_weights(weights: np.ndarray) -> np.ndarray:
    return np.vstack([np.zeros_like(weights[:1]), weights[:-1]])


def _forced_notional(previous: np.ndarray, forced: np.ndarray) -> np.ndarray:
    return np.asarray(np.where(forced, np.abs(previous), 0.0).sum(axis=1))


def _taker_diagnostic(spec: HypothesisSpec, base: Simulation | None) -> float | None:
    taker_bps = 8.0 if spec.family == "carry_trend_filtered_cs" else 6.0
    if base is None or spec.cost_model_base.round_trip_bps >= taker_bps:
        return None
    # Sizing doesn't depend on execution costs. Reprice the exact same trades.
    costs = base.turnover * taker_bps / 1e4
    if (execution := base.pit_execution) is not None:
        forced = _forced_notional(
            _previous_weights(base.weights), execution.stale | execution.exited | execution.zombie
        )
        costs += forced * (max(execution.liquidation_bps, taker_bps) - taker_bps) / 1e4
    return _sharpe(base.gross - costs, base.periods_per_year)


def _stage_pbo(staged: Sequence[VariantResult], *, minimum_variants: int = 4) -> float | None:
    bases = [item.base for item in staged if item.base is not None]
    if len(bases) != len(staged) or len(bases) < minimum_variants or not _same_grid(bases):
        return None
    return candidate_pbo([base.net for base in bases], minimum_variants=minimum_variants)


@dataclass(frozen=True, slots=True)
class _Leg:
    result: VariantResult
    base: Simulation
    stress: Simulation


def _family_legs(variants: Sequence[VariantResult], *, passing_only: bool) -> dict[str, list[_Leg]]:
    groups: dict[str, list[_Leg]] = {}
    for item in variants:
        if item.base is None or item.stress is None:
            continue
        if passing_only and (
            item.ic is None or not item.ic.passes or item.verdict == "REJECTED_IC"
        ):
            continue
        groups.setdefault(item.spec.family, []).append(_Leg(item, item.base, item.stress))
    return groups


def _ensemble_legs(spec: EnsembleSpec, variants: Sequence[VariantResult]) -> dict[str, list[_Leg]]:
    groups = _family_legs(variants, passing_only=True)
    if spec.selection is not None:

        def rank(leg: _Leg) -> tuple[float, str]:
            sharpe = leg.stress.sharpe()
            return (-sharpe if sharpe is not None else math.inf, leg.result.spec.hypothesis_id)

        return {family: [min(legs, key=rank)] for family, legs in groups.items()}
    if not spec.requires_stage2:
        return groups

    def passes(leg: _Leg) -> bool:
        limits = leg.result.spec.thresholds
        sharpe = leg.stress.sharpe()
        total = leg.stress.total()
        drawdown = leg.base.max_drawdown()
        return (
            not (leg.base.exposure_cap_breach_bars or leg.stress.exposure_cap_breach_bars)
            and sharpe is not None
            and sharpe >= max(0.25, limits.sharpe_2x_min, spec.thresholds.sharpe_2x_min)
            and total is not None
            and total > 0.0
            and drawdown is not None
            and drawdown >= -min(0.15, limits.max_drawdown, spec.thresholds.max_drawdown)
        )

    return {
        family: survivors
        for family, legs in groups.items()
        if (survivors := [leg for leg in legs if passes(leg)])
    }


def _family_nets(groups: Mapping[str, Sequence[_Leg]]) -> dict[str, np.ndarray]:
    return {
        family: np.mean([leg.base.net for leg in legs], axis=0) for family, legs in groups.items()
    }


def _correlation_matrix(nets: Mapping[str, np.ndarray]) -> dict[str, dict[str, float | None]]:
    return {
        key: {other: _paired_correlation(left, right) for other, right in nets.items()}
        for key, left in nets.items()
    }


def _same_grid(books: Sequence[Simulation]) -> bool:
    return all(
        book.periods_per_year == books[0].periods_per_year and np.array_equal(book.ts, books[0].ts)
        for book in books[1:]
    )


def _equal_vol_infold(nets: np.ndarray, ts: np.ndarray, periods_per_year: float) -> np.ndarray:
    """Allocate within calendar-year folds, using only earlier returns in that fold."""
    years = ts.astype("datetime64[Y]")
    window = max(48, round(30 * periods_per_year / 365))
    inverse = np.zeros_like(nets)
    for year in np.unique(years):
        fold = years == year
        vol = pd.DataFrame(nets[fold]).rolling(window, min_periods=window // 3).std().shift(1)
        sigma = vol.to_numpy()
        inverse[fold] = np.divide(1.0, sigma, out=np.zeros_like(sigma), where=sigma > 1e-9)
    valid = (inverse > 0).all(axis=1, keepdims=True)
    allocation: np.ndarray = np.divide(
        inverse, inverse.sum(axis=1, keepdims=True), out=np.zeros_like(nets), where=valid
    )
    return allocation


def _respect_locked_sleeves(allocation: np.ndarray, books: Sequence[Simulation]) -> np.ndarray:
    """Hold family allocations constant if any held lot cannot be resized."""
    frozen = np.zeros(allocation.shape[0], dtype=bool)
    for sim in books:
        if (execution := sim.pit_execution) is not None:
            frozen |= np.any(execution.locked & (_previous_weights(sim.weights) != 0.0), axis=1)
    result = allocation.copy()
    for row in np.flatnonzero(frozen):
        if row > 0:
            result[row] = result[row - 1]
    return result


def _combine_sleeves(
    groups: Mapping[str, Sequence[_Leg]], allocation: np.ndarray, *, stress: bool
) -> Simulation:
    first = next(iter(groups.values()))[0].base
    weights = np.zeros_like(first.weights)
    gross, funding, turnover, costs = (np.zeros_like(first.net) for _ in range(4))
    stale_count = exit_count = zombie_count = 0
    stale_cost = exit_cost = zombie_cost = exposure = observed_exposure = 0.0
    has_pit = False
    gross_cap = net_cap = 0.0
    zombie_audit: dict[str, object] = {}
    for col, legs in enumerate(groups.values()):
        share = allocation[:, col] / len(legs)
        for leg in legs:
            sim = leg.stress if stress else leg.base
            spec = leg.result.spec
            rate = spec.cost_model_2x if stress else spec.cost_model_base
            sleeve = share[:, None] * sim.weights
            previous = _previous_weights(sleeve)
            traded = np.abs(sleeve - previous).sum(axis=1)
            # Charge allocation changes and forced venue exits; no internal crossing.
            turnover += traded
            costs += traded * rate.round_trip_bps / 1e4
            if (execution := sim.pit_execution) is not None:
                has_pit = True
                stale = _forced_notional(previous, execution.stale)
                exited = _forced_notional(previous, execution.exited)
                zombie = _forced_notional(previous, execution.zombie)
                zombie_count += int(np.count_nonzero(execution.zombie & (previous != 0)))
                zombie_cost += float(zombie.sum() * execution.liquidation_bps / 1e4)
                if sim.zombie_audit is not None:
                    decisions = sim.ts - np.timedelta64(
                        round(HOURS_PER_YEAR / sim.periods_per_year), "h"
                    )
                    zombie_audit[spec.hypothesis_id] = _zombie_audit(
                        symbols=sim.symbols,
                        decisions=decisions,
                        zombie=execution.zombie,
                        liquidated=np.where(execution.zombie, np.abs(previous), 0.0),
                        liquidation_bps=execution.liquidation_bps,
                    )
                costs += (
                    (stale + exited + zombie)
                    * (execution.liquidation_bps - rate.round_trip_bps)
                    / 1e4
                )
                stale_count += int(np.count_nonzero(execution.stale & (previous != 0)))
                exit_count += int(np.count_nonzero(execution.exited & (previous != 0)))
                stale_cost += float(stale.sum() * execution.liquidation_bps / 1e4)
                exit_cost += float(exited.sum() * execution.liquidation_bps / 1e4)
                exposure += float(np.abs(sleeve).sum())
                observed_exposure += float(
                    np.where(execution.price_observed, np.abs(sleeve), 0).sum()
                )
            gross_cap = max(gross_cap, spec.max_gross)
            net_cap = max(net_cap, spec.execution_net_cap)
            weights += sleeve
            gross += np.where(share > 0, share * sim.gross, 0.0)
            funding += np.where(share > 0, share * sim.funding, 0.0)
    return replace(
        first,
        net=gross - costs,
        gross=gross,
        funding=funding,
        costs=costs,
        weights=weights,
        turnover=turnover,
        unobserved_share=1.0 - observed_exposure / exposure if has_pit and exposure else None,
        stale_liquidations=stale_count if has_pit else None,
        universe_exit_liquidations=exit_count if has_pit else None,
        stale_liquidation_cost=stale_cost if has_pit else None,
        universe_exit_liquidation_cost=exit_cost if has_pit else None,
        exposure_cap_breach_bars=_cap_breach_count(weights, max_gross=gross_cap, max_net=net_cap)
        if has_pit
        else 0,
        pit_execution=None,
        zombie_liquidations=zombie_count if has_pit else None,
        zombie_liquidation_cost=zombie_cost if has_pit else None,
        zombie_audit={"sleeves": zombie_audit} if zombie_audit else None,
        funding_unobserved_held_bars=int((~np.isfinite(funding)).sum())
        if first.funding_unobserved_held_bars is not None
        else None,
    )


_ENSEMBLE_MECHANISM: Final[str] = (
    "Different cross-sectional signals may diversify one another. Apply the fixed eligibility "
    "rule to discovery legs and size them only on lagged trailing volatility."
)


def evaluate_orthogonal_ensemble(
    *,
    spec: EnsembleSpec,
    variants: Sequence[VariantResult],
    book: TrialBook,
    trial_id: str,
    standalone_pbo: float | None = None,
) -> dict[str, object]:
    """One trial if enough distinct families pass; no CSCV over the selected legs."""
    groups = _ensemble_legs(spec, variants)
    if len(groups) < spec.min_legs:
        return {
            "ensemble_id": spec.ensemble_id,
            "status": "SKIPPED_INSUFFICIENT_LEGS",
            "eligible_families": list(groups),
            "min_legs": spec.min_legs,
        }
    books = [sim for legs in groups.values() for leg in legs for sim in (leg.base, leg.stress)]
    if not _same_grid(books) or any(sim.weights.shape != books[0].weights.shape for sim in books):
        raise ResearchLoopError("ensemble legs must share one timestamp and symbol grid")
    nets = _family_nets(groups)
    allocation = _equal_vol_infold(
        np.column_stack(list(nets.values())), books[0].ts, books[0].periods_per_year
    )
    allocation = _respect_locked_sleeves(allocation, books)
    base = _combine_sleeves(groups, allocation, stress=False)
    stress = _combine_sleeves(groups, allocation, stress=True)
    n_trials = book.recorded() + 1
    pbo = (
        standalone_pbo
        if spec.requires_stage2 or spec.selection is not None
        else _stage_pbo([leg.result for legs in groups.values() for leg in legs])
    )
    verdict = _judge_performance(
        base=base, stress=stress, thresholds=spec.thresholds, n_trials=n_trials, pbo=pbo
    )
    metrics = {
        **base.flat_metrics("base"),
        **stress.flat_metrics("stress"),
        "n_trials_used": n_trials,
        "dsr": _number(verdict.dsr),
        "pbo": _number(verdict.pbo),
    }
    trial = book.record(
        trial_id=trial_id, verdict=verdict.name, measured=int(base.net.size), metrics=metrics
    )
    return {
        "ensemble_id": spec.ensemble_id,
        "status": "RAN",
        "weighting": spec.weighting,
        "min_legs": spec.min_legs,
        "legs": {
            family: [leg.result.spec.hypothesis_id for leg in legs]
            for family, legs in groups.items()
        },
        "leg_correlations": _correlation_matrix(nets),
        "row": {
            "hypothesis_id": spec.ensemble_id,
            "family": "orthogonal_ensemble",
            "variant": {},
            **_performance_row(base=base, stress=stress),
            "n_trials_cumulative": trial.n_trials_cumulative,
            "dsr_n_trials": n_trials if verdict.dsr is not None else None,
            "screen_mode": None,
            "ic_horizon_hours": None,
            **_ic_row(None),
            "net_sharpe_taker_diag": None,
            "performance_diagnostic_only": False,
            "verdict": verdict.name,
            "reasons": list(verdict.reasons),
            "dsr": _number(verdict.dsr),
            "pbo": _number(verdict.pbo),
        },
    }


type FeatureCache = dict[tuple[int, bool], Features]


def _features_for(panel: CryptoPanel, spec: HypothesisSpec, cache: FeatureCache) -> Features:
    hours, regular = spec.horizon_hours, spec.pit_universe is not None
    key = (hours, regular)
    if key not in cache:
        cache[key] = build_features(
            bars=panel.bars,
            funding=panel.funding,
            listings=panel.listings,
            hours=hours,
            regular_grid=regular,
            track_funding_coverage=panel.dataset == V3_NAME,
        )
    features = cache[key]
    if spec.pit_universe is not None:
        if spec.pit_universe.zombie_halt_guard:
            features, _ = _guard_halted_bars(features)
        eligible, _ = _pit_masks(features, spec.pit_universe)
        return replace(features, eligible=eligible & features.listed)
    return features


CONTRACT: Final[str] = "oracle.g5.crypto.discovery-sprint.v1"


def _clean(value: object) -> object:
    """JSON-safe view: a non-finite number is missing evidence, so it becomes null."""
    if isinstance(value, Mapping):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_clean(item) for item in value]
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, float | np.floating):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str | int | bool) or value is None:
        return value
    return str(value)


def run_sprint(
    *,
    bundle: SprintBundle,
    registry: ResearchArtifactRegistry,
    panel: CryptoPanel,
    dataset_digest: str,
    holdout_digest: str | None,
    git_commit: str,
    repo_root: Path = Path(),
    prereg_dir: Path = Path("docs/research/prereg"),
    verify_tree: bool = True,
    ga: GaBudget | None = None,
    seed: int = 42,
    families: Mapping[str, SignalBuilder] | None = None,
) -> dict[str, object]:
    """Evaluate every pre-registered variant once, on DISCOVERY bytes only.

    ``families`` exists so a test can hand in a known-non-causal builder and watch
    the gate refuse it; production callers leave it at :data:`FAMILIES`.
    """
    if bundle.dataset is not None and bundle.dataset != panel.dataset:
        raise ResearchLoopError("the spec dataset differs from the loaded pin")
    is_v2 = panel.dataset == "crypto-perp-v2"
    is_v3 = panel.dataset == V3_NAME
    if is_v3 and (holdout_digest is not None or bundle.holdout_commitment_sha256 is not None):
        raise HoldoutAccessError("v3 does not have a holdout partition or seal")
    if ga is not None and (bundle.ensemble is not None or is_v2 or is_v3):
        raise ResearchLoopError("ensemble and v2/v3 sprints require --no-ga")
    if (is_v2 or is_v3) and any(
        spec.pit_universe is None or not spec.pit_universe.zombie_halt_guard
        for spec in bundle.hypotheses
    ):
        raise ResearchLoopError("v2/v3 requires a frozen PIT universe and zombie guard")
    if panel.discovery_digest != dataset_digest:
        raise ResearchLoopError("the panel digest does not match the pinned dataset digest")
    if (
        bundle.holdout_commitment_sha256 is not None
        and bundle.holdout_commitment_sha256 != holdout_digest
    ):
        raise ResearchLoopError("the spec commitment differs from the pin metadata")
    prior_trials = recorded_trials(registry)
    if (
        bundle.expected_prior_alpha_trials is not None
        and prior_trials != bundle.expected_prior_alpha_trials
    ):
        raise ResearchLoopError(
            f"expected {bundle.expected_prior_alpha_trials} prior alpha trials, got {prior_trials}"
        )
    sealed_rows = panel.bars.filter(pl.col("ts") >= pl.lit(HOLDOUT_START)).height
    sealed_events = panel.funding.filter(pl.col("ts") >= pl.lit(HOLDOUT_START)).height
    if sealed_rows or sealed_events:
        raise HoldoutAccessError("the panel handed to the sprint carries sealed rows")

    survivorship_status = (
        V3_SURVIVORSHIP_STATUS
        if is_v3
        else V2_SURVIVORSHIP_STATUS
        if is_v2
        else SURVIVORSHIP_STATUS
    )
    discovery_start = V3_START.isoformat() if is_v3 else "2022-01-01"
    if is_v3 and verify_tree:
        from analytics.research.factory.prereg import verify_clean_tree

        verify_clean_tree(git_commit, repo_root)
    preregs: dict[str, str] = {}
    for spec in bundle.hypotheses:
        if spec.universe_pin_sha256 != dataset_digest:
            raise ResearchLoopError(
                f"{spec.hypothesis_id}: spec pin is not the dataset digest it is run on"
            )
        payload = _manifest_payload(
            spec,
            dataset=dataset_digest,
            holdout=holdout_digest,
            commit=git_commit,
            survivorship_status=survivorship_status,
            discovery_start=discovery_start,
        )
        path = prereg_dir / f"{bundle.sprint_id}.{spec.hypothesis_id}.manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        preregs[spec.hypothesis_id] = _register_prereg(
            registry,
            hypothesis_id=spec.hypothesis_id,
            mechanism=spec.economic_mechanism,
            payload=payload,
            path=path,
            dataset=dataset_digest,
            commit=git_commit,
            repo_root=repo_root,
            verify_tree=verify_tree,
        )

    ensemble_book = None
    ensemble_spec = bundle.ensemble
    if ensemble_spec is not None:
        ensemble_id = ensemble_spec.ensemble_id
        payload = _ensemble_manifest(
            ensemble_spec,
            preregs=preregs,
            dataset=dataset_digest,
            holdout=holdout_digest,
            commit=git_commit,
            discovery_start=discovery_start,
        )
        path = prereg_dir / f"{bundle.sprint_id}.{ensemble_id}.manifest.json"
        path.write_bytes(payload)
        digest = _register_prereg(
            registry,
            hypothesis_id=ensemble_id,
            mechanism=_ENSEMBLE_MECHANISM,
            payload=payload,
            path=path,
            dataset=dataset_digest,
            commit=git_commit,
            repo_root=repo_root,
            verify_tree=verify_tree,
        )
        preregs[ensemble_id] = digest
        ensemble_book = TrialBook(registry, digest, ensemble_id, dataset_digest, git_commit)

    cache: FeatureCache = {}
    results: list[VariantResult] = []
    for spec in bundle.hypotheses:
        features = _features_for(panel, spec, cache)
        builder = (families or FAMILIES)[spec.family]
        for variant in spec.variants:
            params = {name: float(value) for name, value in variant.items()}
            cut = max(8, int(features.close.shape[0] * 3 // 5))
            try:
                assert_causal(builder, features, params, cut=cut)
            except LookaheadError as err:
                results.append(
                    VariantResult(
                        spec,
                        params,
                        None,
                        None,
                        None,
                        "REJECTED_CAUSALITY",
                        (str(err),),
                        None,
                        None,
                    )
                )
                continue
            signal = signal_matrix(builder, features, params)
            ic = panel_ic(
                features=features,
                weights=signal,
                horizon=max(1, spec.ic_horizon_hours // spec.horizon_hours),
                thresholds=spec.thresholds,
                seed=seed,
            )
            base = stress = None
            if ic.passes or bundle.rejected_ic_diagnostics:
                base = simulate_crypto(
                    features=features, weights=signal, spec=spec, cost=spec.cost_model_base
                )
                stress = simulate_crypto(
                    features=features,
                    weights=signal,
                    spec=spec,
                    cost=spec.cost_model_2x,
                    stress=True,
                )
            screen_verdict = "STAGED" if ic.passes else "REJECTED_IC"
            reasons = () if ic.passes else (_ic_failure(spec.thresholds),)
            results.append(
                VariantResult(
                    spec,
                    params,
                    ic,
                    base,
                    stress,
                    screen_verdict,
                    reasons,
                    None,
                    None,
                    _taker_diagnostic(spec, base),
                )
            )

    staged = [item for item in results if item.verdict == "STAGED"]
    pbo = _stage_pbo(staged, minimum_variants=bundle.cscv_min_variants)
    ga_spec = bundle.hypotheses[0] if bundle.hypotheses else None
    stress_values = [_number(item.stress.sharpe()) for item in staged if item.stress is not None]
    best_family_stress = max([value for value in stress_values if value is not None], default=None)
    planned = len(results)
    if ga is not None and staged and ga_spec is not None:
        planned += ga.evaluations + 1
    if (
        ensemble_spec is not None
        and len(_ensemble_legs(ensemble_spec, staged)) >= ensemble_spec.min_legs
    ):
        planned += 1
    total = prior_trials + planned

    final: list[VariantResult] = []
    for item in results:
        if item.verdict != "STAGED" or item.base is None or item.stress is None or item.ic is None:
            final.append(item)
            continue
        verdict = judge(
            base=item.base,
            stress=item.stress,
            ic=item.ic,
            thresholds=item.spec.thresholds,
            n_trials=total,
            pbo=pbo,
        )
        final.append(
            replace(
                item,
                verdict=verdict.name,
                reasons=verdict.reasons,
                dsr=verdict.dsr,
                pbo=verdict.pbo,
            )
        )

    rows: list[dict[str, object]] = []
    for index, item in enumerate(final, start=1):
        book = TrialBook(
            registry=registry,
            prereg_sha256=preregs[item.spec.hypothesis_id],
            hypothesis_id=item.spec.hypothesis_id,
            dataset_pin_sha256=dataset_digest,
            git_commit=git_commit,
        )
        metrics: dict[str, float | int | None] = {
            "n_trials_used": total,
            "base_sharpe": None,
            "base_gross_sharpe": None,
            "base_max_drawdown": None,
            "base_total_return": None,
            "base_turnover_daily": None,
            "base_funding_share": None,
            "base_drag_bps": None,
            "base_unobserved_share": None,
            "stress_sharpe": None,
            "stress_total_return": None,
            "stress_max_drawdown": None,
            "ic_mean": None,
            "price_ic_mean": None,
            "ic_tstat": None,
            "icir_haircut": None,
            "rank_ic_mean": None,
            "rank_ic_tstat": None,
            "linear_ic_mean": None,
            "linear_ic_tstat": None,
            "base_corr_with_btc": None,
            "base_mean_net_exposure": None,
            "base_mean_gross_exposure": None,
            "net_sharpe_taker_diag": _number(item.taker_sharpe),
            "dsr": None,
            "pbo": None,
        }
        measured = 0
        if item.base is not None:
            measured = int(item.base.net.size)
            metrics.update(item.base.flat_metrics("base"))
        elif item.ic is not None:
            measured = int(item.ic.windows)
        if item.stress is not None:
            metrics.update(item.stress.flat_metrics("stress"))
        if item.ic is not None:
            metrics.update(item.ic.metrics())
        metrics["pbo"] = _number(item.pbo)
        metrics["dsr"] = _number(item.dsr)
        trial = book.record(
            trial_id=f"{bundle.sprint_id}.{item.spec.hypothesis_id}.{index}",
            verdict=item.verdict,
            measured=measured,
            metrics=metrics,
        )
        rows.append(_row(item, trial.n_trials_cumulative, total=total))

    ensemble_block = None
    if ensemble_spec is not None and ensemble_book is not None:
        ensemble_block = evaluate_orthogonal_ensemble(
            spec=ensemble_spec,
            variants=staged,
            book=ensemble_book,
            trial_id=f"{bundle.sprint_id}.{ensemble_spec.ensemble_id}",
            standalone_pbo=pbo,
        )
        ensemble_row = ensemble_block.pop("row", None)
        if isinstance(ensemble_row, dict):
            rows.append(ensemble_row)
        if recorded_trials(registry) != total:
            raise ResearchLoopError(
                "actual cumulative alpha trials differ from the ensemble budget"
            )

    ga_block: dict[str, object] | None = None
    if ga is not None and not staged:
        ga_block = {
            "status": "SKIPPED_NO_BASE_SIGNAL",
            "reason": "no base variant cleared its pre-registered Stage 1 IC screen",
            "budget": {
                "genes": ga.genes,
                "population": ga.population,
                "generations": ga.generations,
                "evaluations": ga.evaluations,
            },
            "evaluations_recorded": 0,
        }
    elif ga is not None and staged and ga_spec is not None:
        ga_block = _run_ga(
            ga=ga,
            base_spec=ga_spec,
            panel=panel,
            registry=registry,
            preregs=preregs,
            cache=cache,
            dataset=dataset_digest,
            holdout=holdout_digest,
            commit=git_commit,
            repo_root=repo_root,
            prereg_dir=prereg_dir,
            verify_tree=verify_tree,
            total=total,
            pbo=pbo,
            family_best_2x=best_family_stress,
            families=families,
            seed=seed,
        )
        ga_row = ga_block.get("row")
        if not isinstance(ga_row, dict):
            raise ResearchLoopError("the genetic search returned no readable row")
        rows.append(ga_row)
        del ga_block["row"]

    sprint_verdict = (
        C_CANDIDATE if any(row["verdict"] == C_CANDIDATE for row in rows) else "REJECTED"
    )
    report: dict[str, object] = {
        "contract": CONTRACT,
        "metric_definitions": {
            "funding_pnl_share": "sum(funding PnL) / sum(abs(price PnL) + abs(funding PnL))",
            "fee_slippage_drag_bps": "annualized mean fee + slippage, in bps",
            "net_sharpe_taker_diag": "same maker trades at 8 bps/side for S3 carry (legacy: 6)",
            "corr_with_btc": "pairwise Pearson of net PnL and BTCUSDT close-to-close return",
            "mean_exposure": "time mean of signed or gross portfolio notional on active bars",
        },
        "sprint_id": bundle.sprint_id,
        "generated_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git_commit,
        "dataset": {
            "name": panel.dataset,
            "digest": dataset_digest,
            "holdout_commitment": holdout_digest,
            "survivorship_bias_status": survivorship_status,
            "symbols": list(panel.listings),
            "bars": int(panel.bars.height),
            "settlements": int(panel.funding.height),
            "max_bar_utc": _latest_bar(panel),
            "sealed_rows_seen": sealed_rows + sealed_events,
            "funding_alignment": {
                (f"{hours}h-pit" if regular else f"{hours}h"): asdict(f.funding_alignment)
                for (hours, regular), f in cache.items()
            },
        },
        "prior_alpha_trials": prior_trials,
        "ga_enabled": ga is not None,
        "n_trials_cumulative": recorded_trials(registry),
        "n_trials_used_for_dsr": total,
        "pbo": _number(pbo),
        "cscv_min_variants": bundle.cscv_min_variants,
        "standalone_stage2_count": len(staged),
        "sprint_verdict": sprint_verdict,
        "prereg": dict(preregs),
        "hypotheses": rows,
    }
    if is_v3:
        report["zombie_guard_collapse_audit"] = {
            str(row["hypothesis_id"]): {
                "base": row.pop("zombie_audit_base", None),
                "stress": row.pop("zombie_audit_2x", None),
            }
            for row in rows
        }
    if ga_block is not None:
        report["bounded_ga"] = ga_block
    if ensemble_block is not None:
        report["ensemble"] = ensemble_block
    simulated = _family_legs(results, passing_only=False)
    if len(simulated) >= 2 and _same_grid(
        [leg.base for legs in simulated.values() for leg in legs]
    ):
        report["diagnostic_family_correlations"] = _correlation_matrix(_family_nets(simulated))
    cleaned = _clean(report)
    if not isinstance(cleaned, dict):
        raise ResearchLoopError("the report is not a mapping")
    return {str(key): value for key, value in cleaned.items()}


def _performance_row(*, base: Simulation | None, stress: Simulation | None) -> dict[str, object]:
    by_year: dict[str, float | None] = {}
    if base is not None:
        for year, value in base.sharpe_by_year().items():
            by_year[f"{year}-H1" if year == "2025" else year] = _number(value)
    return {
        "gross_sharpe": _number(base.gross_sharpe()) if base is not None else None,
        "net_sharpe_base": _number(base.sharpe()) if base is not None else None,
        "net_sharpe_2x": _number(stress.sharpe()) if stress is not None else None,
        "max_drawdown": _number(base.max_drawdown()) if base is not None else None,
        "turnover_daily": _number(base.turnover_daily()) if base is not None else None,
        "funding_pnl_share": _number(base.funding_share()) if base is not None else None,
        "fee_slippage_drag_bps": _number(base.drag_bps()) if base is not None else None,
        "fee_slippage_drag_bps_2x": _number(stress.drag_bps()) if stress is not None else None,
        "annualized_funding_pnl_bps": _number(base.annualized_bps(base.funding))
        if base is not None
        else None,
        "annualized_price_pnl_bps": _number(base.annualized_bps(base.gross - base.funding))
        if base is not None
        else None,
        "net_total_return": _number(base.total()) if base is not None else None,
        "unobserved_share": _number(base.unobserved_share) if base is not None else None,
        "sharpe_by_year": by_year,
        "corr_with_btc": base.corr_with_btc if base is not None else None,
        "mean_net_exposure": base.mean_net_exposure if base is not None else None,
        "mean_abs_net_exposure": base.mean_abs_net_exposure if base is not None else None,
        "max_abs_net_exposure": base.max_abs_net_exposure if base is not None else None,
        "exposure_cap_breach_bars": base.exposure_cap_breach_bars if base is not None else None,
        "mean_gross_exposure": base.mean_gross_exposure if base is not None else None,
        "mean_active_coins": base.mean_active_coins if base is not None else None,
        "stale_liquidations": base.stale_liquidations if base is not None else None,
        "zombie_liquidations": base.zombie_liquidations if base is not None else None,
        "zombie_liquidations_2x": stress.zombie_liquidations if stress is not None else None,
        "zombie_liquidation_cost": base.zombie_liquidation_cost if base is not None else None,
        **(
            {
                "zombie_audit_base": base.zombie_audit,
                "zombie_audit_2x": stress.zombie_audit if stress is not None else None,
                "funding_unobserved_held_bars": base.funding_unobserved_held_bars,
            }
            if base is not None and base.funding_unobserved_held_bars is not None
            else {}
        ),
        "zombie_liquidation_cost_2x": stress.zombie_liquidation_cost
        if stress is not None
        else None,
        "universe_exit_liquidations": base.universe_exit_liquidations if base is not None else None,
        "stale_liquidation_cost": base.stale_liquidation_cost if base is not None else None,
        "universe_exit_liquidation_cost": base.universe_exit_liquidation_cost
        if base is not None
        else None,
    }


def _ic_row(ic: ICReport | None) -> dict[str, float | int | None]:
    if ic is not None:
        return ic.metrics()
    return dict.fromkeys(ICReport(0, None, None, None, None, None, False).metrics())


def _row(item: VariantResult, n_trials: int, *, total: int) -> dict[str, object]:
    return {
        "hypothesis_id": item.spec.hypothesis_id,
        "family": item.spec.family,
        "variant": dict(item.params),
        "screen_mode": item.spec.thresholds.screen_mode,
        "ic_horizon_hours": item.spec.ic_horizon_hours,
        **_ic_row(item.ic),
        **_performance_row(base=item.base, stress=item.stress),
        "net_sharpe_taker_diag": _number(item.taker_sharpe),
        "performance_diagnostic_only": item.verdict == "REJECTED_IC" and item.base is not None,
        "n_trials_cumulative": n_trials,
        "dsr": _number(item.dsr),
        "dsr_n_trials": total if item.dsr is not None else None,
        "pbo": _number(item.pbo),
        "verdict": item.verdict,
        "reasons": list(item.reasons),
    }


def _run_ga(
    *,
    ga: GaBudget,
    base_spec: HypothesisSpec,
    panel: CryptoPanel,
    registry: ResearchArtifactRegistry,
    preregs: dict[str, str],
    cache: FeatureCache,
    dataset: str,
    holdout: str | None,
    commit: str,
    repo_root: Path,
    prereg_dir: Path,
    verify_tree: bool,
    total: int,
    pbo: float | None,
    family_best_2x: float | None,
    seed: int,
    families: Mapping[str, SignalBuilder] | None = None,
) -> dict[str, object]:
    """Only reachable when a base family cleared Stage 1: a GA over noise is a coin flip."""
    ga_spec = base_spec.model_copy(
        update={
            "hypothesis_id": f"{base_spec.hypothesis_id}-ga",
            "family": "bounded_ga",
            "max_params": ga.genes,
            "variants": ({},),
        }
    )
    payload = _manifest_payload(ga_spec, dataset=dataset, holdout=holdout, commit=commit)
    path = prereg_dir / f"{ga_spec.hypothesis_id}.manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    digest = _register_prereg(
        registry,
        hypothesis_id=ga_spec.hypothesis_id,
        mechanism=ga_spec.economic_mechanism,
        payload=payload,
        path=path,
        dataset=dataset,
        commit=commit,
        repo_root=repo_root,
        verify_tree=verify_tree,
    )
    preregs[ga_spec.hypothesis_id] = digest

    features = _features_for(panel, ga_spec, cache)
    builder = (families or FAMILIES)[ga_spec.family]
    assert_causal(
        builder,
        features,
        genome_to_params((0.4, 0.4, 0.2, 0.5)),
        cut=max(8, int(features.close.shape[0] * 3 // 5)),
    )

    book = TrialBook(
        registry=registry,
        prereg_sha256=digest,
        hypothesis_id=ga_spec.hypothesis_id,
        dataset_pin_sha256=dataset,
        git_commit=commit,
    )
    seen: list[tuple[float, ...]] = []

    def evaluate(genome: tuple[float, ...]) -> float:
        params = genome_to_params(genome)
        signal = signal_matrix(builder, features, params)
        base = simulate_crypto(
            features=features, weights=signal, spec=ga_spec, cost=ga_spec.cost_model_base
        )
        stress = simulate_crypto(
            features=features, weights=signal, spec=ga_spec, cost=ga_spec.cost_model_2x
        )
        double = stress.sharpe()
        score = double if double is not None and math.isfinite(double) else -1.0
        seen.append(genome)
        metrics: dict[str, float | int | None] = {
            "n_trials_used": total,
            "ga_score": score,
            "ga_index": len(seen),
        }
        metrics.update(base.flat_metrics("base"))
        metrics.update(stress.flat_metrics("stress"))
        book.record(
            trial_id=f"{ga_spec.hypothesis_id}.{len(seen)}",
            verdict="GA_INDIVIDUAL",
            measured=int(base.net.size),
            metrics=metrics,
        )
        return score

    genome, fitness = run_bounded_ga_discovery(evaluate=evaluate, budget=ga)
    if len(seen) > ga.evaluations:
        # DEAP re-evaluates only individuals whose fitness is invalid, so the real
        # count is usually below the ceiling -- never above it.
        raise ResearchLoopError("the genetic search breached its own evaluation budget")

    params = genome_to_params(genome)
    signal = signal_matrix(builder, features, params)
    base = simulate_crypto(
        features=features, weights=signal, spec=ga_spec, cost=ga_spec.cost_model_base
    )
    stress = simulate_crypto(
        features=features, weights=signal, spec=ga_spec, cost=ga_spec.cost_model_2x
    )
    ic = panel_ic(
        features=features,
        weights=signal,
        horizon=max(1, ga_spec.ic_horizon_hours // ga_spec.horizon_hours),
        thresholds=ga_spec.thresholds,
        seed=seed,
    )
    judged = judge(
        base=base, stress=stress, ic=ic, thresholds=ga_spec.thresholds, n_trials=total, pbo=pbo
    )
    verdict = judged.name
    reasons = judged.reasons
    double = stress.sharpe()
    improves = bool(
        double is not None and family_best_2x is not None and double >= 1.1 * family_best_2x
    )
    if verdict == C_CANDIDATE and not improves:
        verdict = "REJECTED_GA_NO_IMPROVEMENT"
        reasons = ("the search did not beat its own best family at 2x costs",)
    elif improves:
        reasons = (*reasons, "improves on the best family at 2x costs")

    trial = book.record(
        trial_id=f"{ga_spec.hypothesis_id}.best",
        verdict=verdict,
        measured=int(base.net.size),
        metrics=_ga_metrics(
            base=base,
            stress=stress,
            ic=ic,
            dsr=judged.dsr,
            pbo=judged.pbo,
            total=total,
            fitness=fitness,
            evaluations=len(seen),
        ),
    )
    row = _row(
        VariantResult(
            ga_spec,
            params,
            ic,
            base,
            stress,
            verdict,
            reasons,
            judged.dsr,
            judged.pbo,
            _taker_diagnostic(ga_spec, base),
        ),
        trial.n_trials_cumulative,
        total=total,
    )
    return {
        "status": "RAN",
        "budget": {
            "genes": ga.genes,
            "population": ga.population,
            "generations": ga.generations,
            "evaluations": ga.evaluations,
        },
        "evaluations_recorded": len(seen),
        "best_genome": list(genome),
        "best_params": params,
        "improves_at_2x": improves,
        "row": row,
    }


def _ga_metrics(
    *,
    base: Simulation,
    stress: Simulation,
    ic: ICReport,
    dsr: float | None,
    pbo: float | None,
    total: int,
    fitness: float,
    evaluations: int,
) -> dict[str, float | int | None]:
    metrics: dict[str, float | int | None] = {
        "n_trials_used": total,
        "ga_fitness": fitness,
        "ga_evaluations": evaluations,
        "base_sharpe": base.sharpe(),
        "stress_sharpe": stress.sharpe(),
        "dsr": dsr,
        "pbo": pbo,
    }
    metrics.update(base.flat_metrics("base"))
    metrics.update(stress.flat_metrics("stress"))
    metrics.update(ic.metrics())
    return metrics


def _latest_bar(panel: CryptoPanel) -> str:
    latest = panel.bars["ts"].max()
    if not isinstance(latest, datetime):
        raise ResearchLoopError("the panel carries no usable bar timestamp")
    return latest.isoformat()


def _cell(value: object, *, digits: int = 3) -> str:
    """A table cell that says ``-`` for unmeasured instead of inventing a zero."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def render_markdown(report: Mapping[str, object]) -> str:
    """The human half of the pair; every number here is in the JSON beside it."""
    dataset = report.get("dataset")
    dataset = dataset if isinstance(dataset, Mapping) else {}
    alignments = dataset.get("funding_alignment")
    alignments = alignments if isinstance(alignments, Mapping) else {}
    raw_symbols = dataset.get("symbols")
    symbol_count = len(raw_symbols) if isinstance(raw_symbols, list) else None
    lines = [
        f"# G5 crypto discovery sprint - {_cell(report.get('sprint_id'))}",
        "",
        f"Contract: `{_cell(report.get('contract'))}`  ",
        f"Generated (UTC): {_cell(report.get('generated_utc'))}  ",
        f"Code commit: `{_cell(report.get('git_commit'))}`",
        "",
        "## Dataset",
        "",
        "| field | value |",
        "|---|---|",
        f"| discovery digest | `{_cell(dataset.get('digest'))}` |",
        f"| holdout commitment | `{_cell(dataset.get('holdout_commitment'))}` |",
        f"| survivorship | {_cell(dataset.get('survivorship_bias_status'))} |",
        f"| symbols | {_cell(symbol_count)} |",
        f"| bars | {_cell(dataset.get('bars'))} |",
        f"| settlements | {_cell(dataset.get('settlements'))} |",
        *(
            f"| mapped settlements ({grid}) | {_cell(values.get('mapped_settlements'))} |"
            f"\n| pre-bar settlements ({grid}) | "
            f"{_cell(values.get('unmapped_pre_bar_settlements'))} |"
            for grid, values in alignments.items()
            if isinstance(values, Mapping)
        ),
        f"| last discovery bar (UTC) | {_cell(dataset.get('max_bar_utc'))} |",
        f"| sealed rows seen by this run | {_cell(dataset.get('sealed_rows_seen'))} |",
        "",
        "## Hypotheses",
        "",
        "Funding share = `sum(funding PnL) / sum(abs(price PnL) + abs(funding PnL))`. "
        "Fee drag includes slippage and is annualized.",
        "Performance figures on a `REJECTED_IC` row are diagnostic only.",
        "",
        "| hypothesis | variant | Net Sharpe 1x | Net Sharpe 2x | Taker diag |"
        " MaxDD | 2022 | 2023 | 2024 | 2025-H1 | Corr BTC | Mean net exp | Mean abs net |"
        " Max abs net | Mean gross exp | Funding share | Fee drag bps | Turnover/day |"
        " DSR | DSR trials | PBO | verdict |",
        "|" + "---|" * 22,
    ]
    hypotheses = report.get("hypotheses")
    for row in hypotheses if isinstance(hypotheses, list) else []:
        if not isinstance(row, Mapping):
            continue
        by_year = row.get("sharpe_by_year")
        by_year = by_year if isinstance(by_year, Mapping) else {}
        cells = [
            row.get("hypothesis_id"),
            row.get("variant"),
            row.get("net_sharpe_base"),
            row.get("net_sharpe_2x"),
            row.get("net_sharpe_taker_diag"),
            row.get("max_drawdown"),
            by_year.get("2022"),
            by_year.get("2023"),
            by_year.get("2024"),
            by_year.get("2025-H1"),
            row.get("corr_with_btc"),
            row.get("mean_net_exposure"),
            row.get("mean_abs_net_exposure"),
            row.get("max_abs_net_exposure"),
            row.get("mean_gross_exposure"),
            row.get("funding_pnl_share"),
            row.get("fee_slippage_drag_bps"),
            row.get("turnover_daily"),
            row.get("dsr"),
            row.get("dsr_n_trials"),
            row.get("pbo"),
            row.get("verdict"),
        ]
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    lines.extend(
        [
            "",
            "## Stage 1 IC",
            "",
            "| hypothesis | mode | horizon (h) | IC selected | IC t selected | ICIR haircut |"
            " Linear IC | Linear IC t | Rank IC | Rank IC t | Price rank IC |",
            "|" + "---|" * 11,
        ]
    )
    for row in hypotheses if isinstance(hypotheses, list) else []:
        if isinstance(row, Mapping):
            fields = (
                "hypothesis_id",
                "screen_mode",
                "ic_horizon_hours",
                "ic_mean",
                "ic_tstat",
                "icir_haircut",
                "linear_ic_mean",
                "linear_ic_tstat",
                "rank_ic_mean",
                "rank_ic_tstat",
                "price_ic_mean",
            )
            lines.append("| " + " | ".join(_cell(row.get(key)) for key in fields) + " |")
    ga = report.get("bounded_ga")
    if isinstance(ga, Mapping) and ga.get("status") == "SKIPPED_NO_BASE_SIGNAL":
        lines.extend(["", "Bounded GA: `SKIPPED_NO_BASE_SIGNAL`."])
    ensemble = report.get("ensemble")
    if isinstance(ensemble, Mapping):
        lines.extend(["", f"Ensemble: `{_cell(ensemble.get('status'))}`."])
        lines.extend(_correlation_lines("Eligible ensemble legs", ensemble.get("leg_correlations")))
    lines.extend(
        _correlation_lines(
            "Diagnostic family correlations (equal variant average, including IC rejects)",
            report.get("diagnostic_family_correlations"),
        )
    )
    lines.extend(_diagnosis_lines(report))
    return "\n".join(lines) + "\n"


def _correlation_lines(title: str, matrix: object) -> list[str]:
    if not isinstance(matrix, Mapping) or not matrix:
        return []
    names = list(matrix)
    lines = [
        "",
        f"## {title}",
        "",
        "| family | " + " | ".join(names) + " |",
        "|" + "---|" * (len(names) + 1),
    ]
    for name, values in matrix.items():
        if isinstance(values, Mapping):
            lines.append(
                f"| {name} | " + " | ".join(_cell(values.get(key)) for key in names) + " |"
            )
    return lines


_NEXT_STEPS: Final[dict[str, str]] = {
    "REJECTED_IC": (
        "identify whether price or future funding drives the failed IC screen. "
        "Use diagnostic returns to prioritize new signal evidence or lower execution costs"
    ),
    "REJECTED_COST_STRESS": (
        "separate gross edge from fee and slippage drag; validate passive execution on "
        "observed fills before relying on a maker cost assumption"
    ),
    "REJECTED_SHARPE": (
        "the direction was not the problem, the size was: add a volatility-conditioned "
        "position size instead of a new family"
    ),
    "REJECTED_DRAWDOWN": (
        "cap the book with a regime cut and a drawdown brake before spending a new trial"
    ),
    "REJECTED_REGIME_DECAY": (
        "test whether the edge is a 2022 bear-only artifact by conditioning on the yearly "
        "regime label instead of averaging it away"
    ),
    "REJECTED_DSR": (
        "evidence is too weak for the cumulative search; broaden independent observations "
        "before spending another trial, without resetting the registry"
    ),
    "REJECTED_PBO": (
        "the selection does not survive CSCV: prefer fewer, pre-committed variants over a "
        "wider sweep"
    ),
}


def _diagnosis_lines(report: Mapping[str, object]) -> list[str]:
    hypotheses = report.get("hypotheses")
    rows = (
        [row for row in hypotheses if isinstance(row, Mapping)]
        if isinstance(hypotheses, list)
        else []
    )
    counts: dict[str, int] = {}
    for row in rows:
        verdict = row.get("verdict")
        if isinstance(verdict, str):
            counts[verdict] = counts.get(verdict, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    dataset = report.get("dataset")
    sealed_rows = dataset.get("sealed_rows_seen") if isinstance(dataset, Mapping) else None
    proposals = [_NEXT_STEPS[name] for name, _count in ranked if name in _NEXT_STEPS][:2]
    lines = [
        "",
        "## Sintesi",
        "",
        f"- varianti valutate: {len(rows)}",
        f"- verdetto sprint: {_cell(report.get('sprint_verdict'))}",
        f"- n_trials_cumulative: {_cell(report.get('n_trials_cumulative'))}",
        f"- n_trials usato dal DSR: {_cell(report.get('n_trials_used_for_dsr'))}",
        f"- PBO dello sprint: {_cell(report.get('pbo'))}",
        f"- righe sigillate lette da questo run: {_cell(sealed_rows)}",
        "",
        "## Piste per una preregistrazione successiva",
        "",
    ]
    for number, proposal in enumerate(proposals, start=1):
        lines.append(f"{number}. {proposal}")
    if not proposals:
        lines.append("Consultare i motivi per variante; nessuna promozione implicita.")
    return lines


def write_reports(
    report: Mapping[str, object], report_dir: Path, *, stem: str
) -> tuple[Path, Path]:
    """Write the JSON first: the markdown is a view, never the source of truth."""
    report_dir.mkdir(parents=True, exist_ok=True)
    json_path = report_dir / f"{stem}.json"
    md_path = report_dir / f"{stem}.md"
    json_path.write_text(
        json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8"
    )
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


def handle_discovery_run(args: argparse.Namespace) -> int:
    """``oracle research discovery-run --spec ...``: one frozen sprint, DISCOVERY only."""
    from analytics.research.crypto_dataset import DATA_ROOT, PIN_PATH, DatasetError, load_pin

    spec_path = Path(args.spec)
    try:
        loaded = load_spec(spec_path)
        bundle = (
            loaded
            if isinstance(loaded, SprintBundle)
            else SprintBundle(sprint_id=loaded.hypothesis_id, hypotheses=(loaded,))
        )
    except (OSError, ValueError) as err:
        print(f"Cannot read spec {spec_path}: {err}", file=sys.stderr)
        return 2

    pin_path = Path(args.pin) if args.pin else PIN_PATH
    data_root = Path(args.data_root) if args.data_root else DATA_ROOT
    repo_root = Path(args.repo_root)
    registry_path = Path(args.registry)
    prereg_dir = Path(args.prereg_dir)
    report_dir = Path(args.report_dir)
    stem = (
        str(args.stem) if args.stem else f"sprint1-discovery-{datetime.now(UTC).date().isoformat()}"
    )
    try:
        if bundle.dataset == V3_NAME:
            from analytics.research.factory.prereg import verify_clean_tree

            if args.no_tree_verify:
                raise DatasetError("v3 requires tree verification")
            verify_clean_tree(head_commit(repo_root), repo_root)
            for path in (spec_path, pin_path):
                relative = path.resolve().relative_to(repo_root.resolve()).as_posix()
                commit_bytes = subprocess.run(
                    ["git", "show", f"HEAD:{relative}"],
                    cwd=repo_root,
                    capture_output=True,
                    check=False,
                )
                if commit_bytes.returncode or commit_bytes.stdout != path.read_bytes():
                    raise DatasetError(f"v3 requires committed input bytes: {relative}")
            if any((report_dir / f"{stem}.{suffix}").exists() for suffix in ("json", "md")):
                raise DatasetError("v3 refuses to replace an existing report")
        pin = load_pin(pin_path=pin_path)
        discovery = pin.get("discovery")
        holdout = pin.get("holdout")
        if not isinstance(discovery, dict):
            raise DatasetError(f"{pin_path}: pin has no discovery block")
        dataset_digest = str(discovery.get("digest"))
        holdout_digest = str(holdout.get("digest")) if isinstance(holdout, dict) else None
        panel = load_discovery_panel(root=data_root, pin_path=pin_path)
    except (DatasetError, ValueError, OSError) as err:
        print(f"crypto dataset unavailable: {err}", file=sys.stderr)
        return 1

    registry = ResearchArtifactRegistry(registry_path)
    try:
        report = run_sprint(
            bundle=bundle,
            registry=registry,
            panel=panel,
            dataset_digest=dataset_digest,
            holdout_digest=holdout_digest,
            git_commit=head_commit(repo_root),
            repo_root=repo_root,
            prereg_dir=prereg_dir,
            verify_tree=not bool(args.no_tree_verify),
            ga=None if args.no_ga else GaBudget(),
        )
    except (ResearchLoopError, HoldoutAccessError) as err:
        print(f"discovery run refused: {err}", file=sys.stderr)
        return 1
    finally:
        registry.close()

    json_path, md_path = write_reports(report, report_dir, stem=stem)
    print(
        json.dumps(
            {
                "sprint_id": report.get("sprint_id"),
                "sprint_verdict": report.get("sprint_verdict"),
                "n_trials_cumulative": report.get("n_trials_cumulative"),
                "n_trials_used_for_dsr": report.get("n_trials_used_for_dsr"),
                "pbo": report.get("pbo"),
                "json": str(json_path),
                "markdown": str(md_path),
            },
            sort_keys=True,
        )
    )
    return 0


def handle_discovery_summary(args: argparse.Namespace) -> int:
    """``oracle research discovery-summary``: read the registry, never the dataset."""
    registry_path = Path(args.registry)
    registry = ResearchArtifactRegistry(registry_path)
    try:
        rows = registry.list_trials("alpha", limit=int(args.limit))
    finally:
        registry.close()
    payload = {
        "registry": str(registry_path),
        "trials": None
        if rows is None
        else [
            {
                "trial_id": row.trial_id,
                "hypothesis_id": row.hypothesis_id,
                "n_trials_cumulative": row.n_trials_cumulative,
                "verdict": row.verdict,
                "recorded_at": row.recorded_at,
                "metrics": json.loads(row.metrics_json),
            }
            for row in rows
        ],
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


__all__ = [
    "CONTRACT",
    "CostModel",
    "EnsembleSpec",
    "FamilyName",
    "GaBudget",
    "HypothesisSpec",
    "ICReport",
    "LookaheadError",
    "ResearchLoopError",
    "Simulation",
    "SprintBundle",
    "Thresholds",
    "TrialBook",
    "Verdict",
    "assert_causal",
    "audit_expression",
    "candidate_pbo",
    "cross_sectional_ic",
    "evaluate_orthogonal_ensemble",
    "genome_to_params",
    "head_commit",
    "judge",
    "load_spec",
    "panel_ic",
    "perturb_after",
    "recorded_trials",
    "render_markdown",
    "run_bounded_ga_discovery",
    "run_sprint",
    "signal_matrix",
    "simulate_crypto",
    "write_reports",
]
