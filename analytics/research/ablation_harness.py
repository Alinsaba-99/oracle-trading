"""AC-07 paired OOS arithmetic, only for synthetic fixtures in memory.

The harness has no market-data, holdout, fill simulation or trading interface.
Its verdicts exercise the proposed decision rule; they never qualify a strategy.
"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from itertools import pairwise
from statistics import fmean
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from analytics.metrics.canonical import max_drawdown, sharpe_ratio
from analytics.research.registry import Metric, RegistryError, ResearchArtifactRegistry, TestKind
from core.domain.promotion_manifest import canonical_sha256, unique_json

SYNTHETIC_FIXTURE = "SYNTHETIC_HARNESS_FIXTURE__NOT_MARKET_DATA"
type Verdict = Literal["PASS", "FAIL", "INCONCLUSIVE"]
type Scope = Literal["SYNTHETIC_HARNESS_FIXTURE__NOT_MARKET_DATA"]
type ReturnPair = tuple[tuple[float, ...], tuple[float, ...]]
type Measure = Callable[[ReturnPair], tuple[float | None, ...]]
type Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
type Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
type PositiveInt = Annotated[int, Field(gt=0)]
type Ratio = Annotated[float, Field(gt=0, le=1, allow_inf_nan=False)]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", allow_inf_nan=False)


class Parity(_Frozen):
    timeline_sha256: Digest
    risk_budget: Label
    fill_model_version: Label
    benchmark_id: Label
    cost_model_base: Label
    cost_model_2x: Label

    @model_validator(mode="after")
    def distinct_costs(self) -> Self:
        if self.cost_model_base == self.cost_model_2x:
            raise ValueError("Base and 2x cost models must be distinct")
        return self


class _Design(_Frozen):
    min_sessions: PositiveInt
    min_observations: Annotated[int, Field(ge=2)]
    min_eligible_signals: PositiveInt
    min_coverage_ratio: Ratio
    min_clusters: PositiveInt
    min_effective_blocks: Annotated[int, Field(ge=2)]
    block_sessions: PositiveInt
    bootstrap_reps: Annotated[int, Field(ge=200, le=20_000)]
    seed: Annotated[int, Field(ge=0)]
    one_sided_confidence: Annotated[float, Field(gt=0.5, lt=1)]
    min_joint_power: Ratio


class AlphaDesign(_Design):
    test_kind: Literal["alpha"]
    min_base_bps: Annotated[float, Field(gt=0)]
    min_stress_bps: Annotated[float, Field(ge=0)]
    mde_base_bps: float
    mde_stress_bps: float

    @model_validator(mode="after")
    def alternatives(self) -> Self:
        if self.mde_base_bps <= self.min_base_bps or self.mde_stress_bps <= self.min_stress_bps:
            raise ValueError("Project alternatives must exceed the alpha null thresholds")
        return self


class VetoDesign(_Design):
    test_kind: Literal["veto"]
    min_dd_improvement_pp: Annotated[float, Field(gt=0)]
    sharpe_noninferiority_margin: Annotated[float, Field(gt=0)]
    mde_dd_improvement_pp: float
    mde_sharpe_delta: float

    @model_validator(mode="after")
    def alternatives(self) -> Self:
        if (
            self.mde_dd_improvement_pp <= self.min_dd_improvement_pp
            or self.mde_sharpe_delta <= -self.sharpe_noninferiority_margin
        ):
            raise ValueError("Project alternatives must exceed both veto null thresholds")
        return self


class OverfitDesign(_Frozen):
    min_dsr: Annotated[float, Field(ge=0.95, le=1)]
    min_psr: Annotated[float, Field(ge=0.95, le=1)]
    pbo_upper_exclusive: Annotated[float, Field(gt=0, le=0.5)]
    cscv_groups: Annotated[int, Field(ge=4, le=12, multiple_of=2)]
    min_distinct_candidates: Annotated[int, Field(ge=2)]
    cpcv_groups: Literal[6]
    cpcv_test_groups: Literal[2]
    embargo_sessions: PositiveInt
    power_simulations: Annotated[int, Field(ge=5_000)]


class DraftSpec(_Frozen):
    status: Literal["DRAFT_NOT_FROZEN"]
    criterion_status: Literal["OPEN"]
    holdout_freeze_sha256: Literal["UNASSIGNED"]
    holdout_seal_id: Literal["UNASSIGNED"]
    custodian: Literal["PENDING_HUMAN"]
    opened_at: Literal["NEVER"]
    single_open: Literal[True]
    market_trials: Literal[0]
    planned_sessions: PositiveInt
    overfit: OverfitDesign
    design: Annotated[AlphaDesign | VetoDesign, Field(discriminator="test_kind")]


def validate_draft(markdown: str, expected_kind: TestKind) -> DraftSpec:
    start, end = "<!-- AC07_SPEC_BEGIN -->\n```json\n", "\n```\n<!-- AC07_SPEC_END -->"
    lines = markdown.splitlines()
    if (
        len(lines) < 3
        or any(token not in lines[2] for token in ("DRAFT_NOT_FROZEN", "AC-07: OPEN"))
        or markdown.count(start) != 1
        or markdown.count(end) != 1
    ):
        raise ValueError("Expected one machine-readable spec in an OPEN, unfrozen draft")
    text = markdown.split(start, 1)[1].split(end, 1)[0]
    spec = DraftSpec.model_validate(unique_json(text))
    if (
        spec.design.test_kind != expected_kind
        or not spec.design.min_sessions <= spec.design.min_observations <= spec.planned_sessions
        or spec.design.min_effective_blocks * spec.design.block_sessions > spec.planned_sessions
    ):
        raise ValueError("Draft kind mismatch or inconsistent sample design")
    return spec


@dataclass(frozen=True, slots=True)
class Session:
    day: date
    cluster_ids: tuple[str, ...]
    eligible_signals: int
    measurable_signals: int


def timeline_digest(sessions: Sequence[Session]) -> str:
    return canonical_sha256([session.day.isoformat() for session in sessions])


@dataclass(frozen=True, slots=True)
class CostPath:
    net_returns: tuple[float | None, ...]
    hard_limit_breaches: int = 0


@dataclass(frozen=True, slots=True)
class Arm:
    scope: Scope
    test_kind: TestKind
    role: Literal["control", "treatment"]
    parity: Parity
    base: CostPath
    stress_2x: CostPath


@dataclass(frozen=True, slots=True)
class Estimate:
    point: float | None
    lower: float | None
    upper: float | None


@dataclass(frozen=True, slots=True)
class AblationResult:
    scope: Scope
    test_kind: TestKind
    verdict: Verdict
    reason: str
    n_sessions: int
    n_observations: int
    n_eligible_signals: int
    n_clusters: int
    n_effective_blocks: float | None
    coverage_ratio: float | None
    joint_power_lcb: float | None
    estimates: dict[str, Estimate]
    n_trials_cumulative: int


def evaluate_alpha_ablation(
    sessions: Sequence[Session],
    control: Arm,
    treatment: Arm,
    *,
    design: AlphaDesign,
    joint_power_lcb: float | None,
    registry: ResearchArtifactRegistry,
    trial_id: str,
) -> AblationResult:
    if design.test_kind != "alpha":
        raise ValueError("Alpha evaluation requires a separate alpha design")
    return _evaluate(
        sessions,
        control,
        treatment,
        design,
        joint_power_lcb,
        registry,
        trial_id,
        _alpha,
        {"base_delta_bps": design.min_base_bps, "2x_delta_bps": design.min_stress_bps},
    )


def evaluate_veto_ablation(
    sessions: Sequence[Session],
    control: Arm,
    treatment: Arm,
    *,
    design: VetoDesign,
    joint_power_lcb: float | None,
    registry: ResearchArtifactRegistry,
    trial_id: str,
) -> AblationResult:
    if design.test_kind != "veto":
        raise ValueError("Veto evaluation requires a separate veto design")
    return _evaluate(
        sessions,
        control,
        treatment,
        design,
        joint_power_lcb,
        registry,
        trial_id,
        _veto,
        {
            "base_delta_maxdd_pp": design.min_dd_improvement_pp,
            "base_delta_sharpe": -design.sharpe_noninferiority_margin,
            "2x_delta_maxdd_pp": design.min_dd_improvement_pp,
            "2x_delta_sharpe": -design.sharpe_noninferiority_margin,
        },
    )


def _alpha(pair: ReturnPair) -> tuple[float | None, ...]:
    return (10_000 * fmean(t - c for c, t in zip(*pair, strict=True)),)


def _veto(pair: ReturnPair) -> tuple[float | None, ...]:
    c, t = pair
    dd = 100 * (max_drawdown((0.0, *c)) - max_drawdown((0.0, *t)))
    sharpe = None
    if len(set(c)) >= 2 and len(set(t)) >= 2:
        delta = sharpe_ratio(t, periods_per_year=252) - sharpe_ratio(c, periods_per_year=252)
        sharpe = delta if math.isfinite(delta) else None
    return dd, sharpe


def _blocks(sessions: tuple[Session, ...], width: int) -> tuple[range, ...]:
    """Span adjacent base blocks if an event cluster crosses their boundary."""
    first_last: dict[str, tuple[int, int]] = {}
    for i, session in enumerate(sessions):
        for cluster in session.cluster_ids:
            first_last[cluster] = first_last.get(cluster, (i, i))[0], i
    # Difference array: boundary i is inside a cluster if first < i <= last.
    edges = [0] * (len(sessions) + 1)
    for first, last in first_last.values():
        edges[first + 1] += 1
        edges[last + 1] -= 1
    spans = []
    start = overlap = 0
    for i, count in enumerate(edges):
        overlap += count
        if i and (i == len(sessions) or (i % width == 0 and not overlap)):
            spans.append(range(start, i))
            start = i
    return tuple(spans)


def _quantile(values: list[float], probability: float) -> float:
    i = (len(values) - 1) * probability
    lo = math.floor(i)
    return values[lo] + (values[math.ceil(i)] - values[lo]) * (i - lo)


def _estimate(
    data: tuple[tuple[float, ...], ...],
    blocks: tuple[range, ...],
    design: _Design,
    measure: Measure,
    names: Sequence[str],
) -> dict[str, Estimate]:
    def endpoints(series: tuple[tuple[float, ...], ...]) -> tuple[float | None, ...]:
        return measure((series[0], series[1])) + measure((series[2], series[3]))

    if not data[0]:
        return dict.fromkeys(names, Estimate(None, None, None))
    points = tuple(
        point if point is not None and math.isfinite(point) else None for point in endpoints(data)
    )
    draws: list[list[float]] = [[] for _ in points]
    rng = random.Random(design.seed)
    if len(blocks) >= 2:
        for _ in range(design.bootstrap_reps):
            indices = [i for block in rng.choices(blocks, k=len(blocks)) for i in block]
            for sample, value in zip(
                draws,
                endpoints(tuple(tuple(path[i] for i in indices) for path in data)),
                strict=True,
            ):
                if value is not None and math.isfinite(value):
                    sample.append(value)
    tail = 1 - design.one_sided_confidence
    estimates = {}
    for name, point, sample in zip(names, points, draws, strict=True):
        if point is not None and len(sample) >= math.ceil(0.95 * design.bootstrap_reps):
            sample.sort()
            estimates[name] = Estimate(point, _quantile(sample, tail), _quantile(sample, 1 - tail))
        else:
            estimates[name] = Estimate(point, None, None)
    return estimates


def _validate_inputs(
    sessions: tuple[Session, ...],
    control: Arm,
    treatment: Arm,
    design: _Design,
    kind: TestKind,
    paths: tuple[CostPath, ...],
    power: float | None,
) -> None:
    if (
        (control.role, treatment.role) != ("control", "treatment")
        or control.test_kind != kind
        or treatment.test_kind != kind
    ):
        raise ValueError("Alpha and veto arms cannot be mixed or reversed")
    if control.parity != treatment.parity or control.parity.timeline_sha256 != timeline_digest(
        sessions
    ):
        raise ValueError("Comparison parity mismatch in timeline, budget, fill, benchmark or costs")
    if (
        any(a.day >= b.day for a, b in pairwise(sessions))
        or any(
            not 0 <= s.measurable_signals <= s.eligible_signals
            or type(s.eligible_signals) is not int
            or type(s.measurable_signals) is not int
            or any(not name.strip() for name in s.cluster_ids)
            or len(set(s.cluster_ids)) != len(s.cluster_ids)
            or (s.measurable_signals > 0 and not s.cluster_ids)
            for s in sessions
        )
        or any(
            len(path.net_returns) != len(sessions)
            or type(path.hard_limit_breaches) is not int
            or path.hard_limit_breaches < 0
            or any(
                r is not None and (not math.isfinite(r) or not -1 < r <= 1)
                for r in path.net_returns
            )
            for path in paths
        )
        or (power is not None and not 0 <= power <= 1)
        or design.min_observations < 2
    ):
        raise ValueError("Invalid paired observations, counts, or pre-run power input")


def _decide(
    hard: int,
    coverage: float | None,
    power: float | None,
    design: _Design,
    n: int,
    n_obs: int,
    eligible: int,
    clusters: int,
    n_eff: float,
    thresholds: dict[str, float],
    estimates: dict[str, Estimate],
) -> tuple[Verdict, str]:
    if hard:
        return "FAIL", "HARD_LIMIT_BREACH"
    if coverage is None or coverage < design.min_coverage_ratio:
        return "INCONCLUSIVE", "INSUFFICIENT_COVERAGE"
    if (
        n < design.min_sessions
        or n_obs < design.min_observations
        or eligible < design.min_eligible_signals
        or clusters < design.min_clusters
        or n_eff < design.min_effective_blocks
        or n_obs != n
    ):
        return "INCONCLUSIVE", "INSUFFICIENT_PAIRED_SAMPLE"
    if power is None or power < design.min_joint_power:
        return "INCONCLUSIVE", "INSUFFICIENT_PRE_RUN_POWER"
    for name, floor in thresholds.items():
        upper = estimates[name].upper
        if upper is not None and upper <= floor:
            return "FAIL", f"AT_OR_BELOW_THRESHOLD:{name}"
    for name, floor in thresholds.items():
        lower = estimates[name].lower
        if lower is None or lower <= floor:
            return "INCONCLUSIVE", f"THRESHOLD_NOT_CLEARED:{name}"
    return "PASS", "ALL_PAIRED_THRESHOLDS_CLEARED"


def _evaluate(
    sessions: Sequence[Session],
    control: Arm,
    treatment: Arm,
    design: AlphaDesign | VetoDesign,
    power: float | None,
    registry: ResearchArtifactRegistry,
    trial_id: str,
    measure: Measure,
    thresholds: dict[str, float],
) -> AblationResult:
    if (
        not registry.synthetic_only
        or control.scope != SYNTHETIC_FIXTURE
        or treatment.scope != SYNTHETIC_FIXTURE
    ):
        raise RegistryError("AC-07 accepts only in-memory, synthetic harness fixtures")
    days = tuple(sessions)
    kind = design.test_kind
    paths = (control.base, treatment.base, control.stress_2x, treatment.stress_2x)
    _validate_inputs(days, control, treatment, design, kind, paths, power)
    eligible = sum(s.eligible_signals for s in days)
    coverage = sum(s.measurable_signals for s in days) / eligible if eligible else None
    n_obs = sum(
        all(val is not None for val in row)
        for row in zip(*(p.net_returns for p in paths), strict=True)
    )
    clusters = len({name for s in days if s.measurable_signals for name in s.cluster_ids})
    blocks = _blocks(days, design.block_sessions)
    n_eff = len(days) ** 2 / sum(len(block) ** 2 for block in blocks) if blocks else 0.0
    hard = sum(p.hard_limit_breaches for p in paths)
    # A missing NAV invalidates the paired path. Do not splice across holes, drop
    # different sessions by arm/cost, or silently treat missing returns as cash.
    data = tuple(
        tuple(r for r in p.net_returns if r is not None) if n_obs == len(days) else ()
        for p in paths
    )
    dataset_pin = canonical_sha256(
        {
            "scope": SYNTHETIC_FIXTURE,
            "parity": control.parity.model_dump(mode="json"),
            "sessions": [{**asdict(s), "day": s.day.isoformat()} for s in days],
            "paths": [asdict(p) for p in paths],
            "fixture_power_lcb": power,
        }
    )
    manifest = json.dumps(
        {
            "scope": SYNTHETIC_FIXTURE,
            "status": "DRAFT_NOT_FROZEN",
            "holdout_seal_id": None,
            "design": design.model_dump(mode="json"),
            "dataset_pin_sha256": dataset_pin,
        },
        sort_keys=True,
        allow_nan=False,
    ).encode()
    pin = registry.ensure_synthetic_prereg(manifest, dataset_pin_sha256=dataset_pin, test_kind=kind)
    estimates = _estimate(data, blocks, design, measure, tuple(thresholds))
    verdict, reason = _decide(
        hard,
        coverage,
        power,
        design,
        len(days),
        n_obs,
        eligible,
        clusters,
        n_eff,
        thresholds,
        estimates,
    )
    metrics: dict[str, Metric] = {
        "measured": n_obs,
        "n_sessions": len(days),
        "n_eligible_signals": eligible,
        "n_clusters": clusters,
        "n_hard_limit_breaches": hard,
        "coverage_ratio": coverage if n_obs else None,
        "effective_blocks": n_eff if n_obs else None,
        "joint_power_lcb": power if n_obs else None,
    }
    for name, estimate in estimates.items():
        metrics[name] = estimate.point
        metrics[f"{name}_lower"] = estimate.lower
        metrics[f"{name}_upper"] = estimate.upper
    trial = registry.record_trial(
        trial_id,
        hypothesis_id=f"AC-07-fixture:{kind}",
        prereg_sha256=pin,
        dataset_pin_sha256=dataset_pin,
        git_commit="0" * 40,
        test_kind=kind,
        metrics=metrics,
        verdict=verdict,
    )
    return AblationResult(
        SYNTHETIC_FIXTURE,
        kind,
        verdict,
        reason,
        len(days),
        n_obs,
        eligible,
        clusters,
        n_eff if blocks else None,
        coverage,
        power,
        estimates,
        trial.n_trials_cumulative,
    )
