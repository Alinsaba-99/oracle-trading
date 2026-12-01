"""No holdout, market trial, or persistent registry: only synthetic fixture paths."""

from __future__ import annotations

import json
import random
from collections.abc import Iterator
from dataclasses import asdict, replace
from datetime import date, timedelta
from statistics import fmean

import pytest

from analytics.research import evaluate_alpha_ablation, evaluate_veto_ablation
from analytics.research.ablation_harness import (
    SYNTHETIC_FIXTURE,
    AlphaDesign,
    Arm,
    CostPath,
    Parity,
    Session,
    VetoDesign,
    timeline_digest,
)
from analytics.research.registry import RegistryError, ResearchArtifactRegistry, TestKind
from apps.cli.main import main

_COMMON = {
    "min_sessions": 8,
    "min_observations": 8,
    "min_eligible_signals": 8,
    "min_coverage_ratio": 0.9,
    "min_clusters": 2,
    "min_effective_blocks": 2,
    "block_sessions": 2,
    "bootstrap_reps": 500,
    "one_sided_confidence": 0.95,
    "min_joint_power": 0.8,
    "seed": 42071,
}
_ALPHA = AlphaDesign.model_validate(
    {
        **_COMMON,
        "test_kind": "alpha",
        "min_base_bps": 1.0,
        "min_stress_bps": 0.0,
        "mde_base_bps": 2.5,
        "mde_stress_bps": 1.5,
    }
)
_VETO = VetoDesign.model_validate(
    {
        **_COMMON,
        "test_kind": "veto",
        "min_dd_improvement_pp": 1.0,
        "sharpe_noninferiority_margin": 0.10,
        "mde_dd_improvement_pp": 2.0,
        "mde_sharpe_delta": 0.0,
    }
)


@pytest.fixture
def registry() -> Iterator[ResearchArtifactRegistry]:
    reg = ResearchArtifactRegistry(None)
    try:
        yield reg
    finally:
        reg.close()


def _sessions() -> tuple[Session, ...]:
    start = date(2000, 1, 1)
    return tuple(
        Session(start + timedelta(days=i), ("overlap" if i in (1, 2) else f"event-{i}",), 2, 2)
        for i in range(8)
    )


def _arms(days: tuple[Session, ...], kind: TestKind = "alpha") -> tuple[Arm, Arm]:
    parity = Parity(
        timeline_sha256=timeline_digest(days),
        risk_budget="fixture-risk-v1",
        fill_model_version="fixture-fill-v1",
        benchmark_id="fixture-benchmark-v1",
        cost_model_base="fixture-cost-base",
        cost_model_2x="fixture-cost-2x",
    )
    n = len(days)
    if kind == "alpha":
        c = (0.0,) * n
        t = tuple(x / 10_000 for x in (2, 8, 9, 4, 3, 5, 8, 6)[:n])
    else:
        c = (-0.08, 0.02) * (n // 2)
        t = (-0.01, 0.025) * (n // 2)
    return (
        Arm(SYNTHETIC_FIXTURE, kind, "control", parity, CostPath(c), CostPath(c)),
        Arm(SYNTHETIC_FIXTURE, kind, "treatment", parity, CostPath(t), CostPath(t)),
    )


@pytest.mark.parametrize("field", list(Parity.model_fields))
def test_rejects_any_parity_difference(registry: ResearchArtifactRegistry, field: str) -> None:
    days = _sessions()
    c, t = _arms(days)
    t = replace(
        t,
        parity=t.parity.model_copy(
            update={field: "f" * 64 if field == "timeline_sha256" else "other"}
        ),
    )
    with pytest.raises(ValueError, match="parity mismatch"):
        evaluate_alpha_ablation(
            days, c, t, design=_ALPHA, joint_power_lcb=0.9, registry=registry, trial_id="mismatch"
        )
    assert registry.list_trials("alpha") == ()


def test_both_hashes_must_bind_the_actual_timeline(registry: ResearchArtifactRegistry) -> None:
    days = _sessions()
    c, t = _arms(days)
    with pytest.raises(ValueError, match="parity mismatch"):
        evaluate_alpha_ablation(
            days[::-1],
            c,
            t,
            design=_ALPHA,
            joint_power_lcb=0.9,
            registry=registry,
            trial_id="reorder",
        )


def test_overlapping_cluster_ci_matches_seeded_joint_resampling(
    registry: ResearchArtifactRegistry,
) -> None:
    days = _sessions()
    c, t = _arms(days)
    kwargs = {"design": _ALPHA, "joint_power_lcb": 0.9, "registry": registry}
    result = evaluate_alpha_ablation(days, c, t, **kwargs, trial_id="alpha-1")
    repeat = evaluate_alpha_ablation(days, c, t, **kwargs, trial_id="alpha-2")
    assert result.estimates == repeat.estimates
    # Calendar blocks [0,1] / [2,3] must not split event spanning sessions 1–2.
    rng = random.Random(_ALPHA.seed)
    eligible_blocks = [(2, 8, 9, 4), (3, 5), (8, 6)]
    draws = sorted(
        fmean(x for block in rng.choices(eligible_blocks, k=3) for x in block)
        for _ in range(_ALPHA.bootstrap_reps)
    )
    lower = draws[24] * 0.05 + draws[25] * 0.95
    upper = draws[474] * 0.95 + draws[475] * 0.05
    estimate = result.estimates["base_delta_bps"]
    assert estimate.point == pytest.approx(5.625)
    assert estimate.lower == pytest.approx(lower)
    assert estimate.upper == pytest.approx(upper)
    assert result.n_effective_blocks == pytest.approx(8**2 / (4**2 + 2**2 + 2**2))
    assert result.verdict == "PASS"
    assert (result.n_trials_cumulative, repeat.n_trials_cumulative) == (1, 2)


def test_double_cost_overturns_apparent_alpha(registry: ResearchArtifactRegistry) -> None:
    days = _sessions()
    c, t = _arms(days)
    t = replace(t, stress_2x=CostPath((-0.0002,) * len(days)))
    result = evaluate_alpha_ablation(
        days, c, t, design=_ALPHA, joint_power_lcb=0.9, registry=registry, trial_id="stress-fails"
    )
    assert result.estimates["base_delta_bps"].lower > _ALPHA.min_base_bps
    assert result.estimates["2x_delta_bps"].upper < 0
    assert (result.verdict, result.reason) == ("FAIL", "AT_OR_BELOW_THRESHOLD:2x_delta_bps")
    rows = registry.list_trials("alpha")
    assert rows and (rows[0].trial_id, rows[0].verdict) == ("stress-fails", "FAIL")


@pytest.mark.parametrize("arm,cost", [(0, "base"), (0, "stress_2x"), (1, "base"), (1, "stress_2x")])
def test_single_hard_limit_breach_always_fails(
    registry: ResearchArtifactRegistry, arm: int, cost: str
) -> None:
    days = _sessions()
    arms = list(_arms(days))
    path = replace(getattr(arms[arm], cost), hard_limit_breaches=1)
    arms[arm] = replace(arms[arm], **{cost: path})
    result = evaluate_alpha_ablation(
        days, *arms, design=_ALPHA, joint_power_lcb=0.0, registry=registry, trial_id="hard"
    )
    assert (result.verdict, result.reason) == ("FAIL", "HARD_LIMIT_BREACH")


@pytest.mark.parametrize(
    "failure,reason",
    [
        ("coverage", "INSUFFICIENT_COVERAGE"),
        ("power", "INSUFFICIENT_PRE_RUN_POWER"),
        ("size", "INSUFFICIENT_PAIRED_SAMPLE"),
        ("partial", "INSUFFICIENT_PAIRED_SAMPLE"),
        ("one_cluster", "INSUFFICIENT_PAIRED_SAMPLE"),
        ("signals", "INSUFFICIENT_PAIRED_SAMPLE"),
    ],
)
def test_inadequate_observation_cannot_pass(
    registry: ResearchArtifactRegistry, failure: str, reason: str
) -> None:
    days = _sessions()
    if failure == "coverage":
        days = tuple(replace(day, measurable_signals=1) for day in days)
    elif failure == "size":
        days = days[:-1]
    elif failure == "one_cluster":
        days = tuple(replace(day, cluster_ids=("same-event",)) for day in days)
    elif failure == "signals":
        days = tuple(
            replace(day, eligible_signals=i % 2, measurable_signals=i % 2)
            for i, day in enumerate(days)
        )
    c, t = _arms(days)
    if failure == "partial":
        t = replace(t, base=CostPath((None, *t.base.net_returns[1:])))
    result = evaluate_alpha_ablation(
        days,
        c,
        t,
        design=_ALPHA,
        joint_power_lcb=0.79 if failure == "power" else 0.9,
        registry=registry,
        trial_id="inadequate",
    )
    assert (result.verdict, result.reason) == ("INCONCLUSIVE", reason)
    if failure == "partial":
        assert result.n_observations == 7
        assert result.estimates["base_delta_bps"].point is None


def test_no_observations_are_json_null(registry: ResearchArtifactRegistry) -> None:
    c, t = _arms(())
    result = evaluate_alpha_ablation(
        (), c, t, design=_ALPHA, joint_power_lcb=None, registry=registry, trial_id="empty"
    )
    assert result.verdict == "INCONCLUSIVE"
    assert (result.n_observations, result.coverage_ratio, result.n_effective_blocks) == (
        0,
        None,
        None,
    )
    payload = json.loads(json.dumps(asdict(result), allow_nan=False))
    assert payload["estimates"]["base_delta_bps"] == {"point": None, "lower": None, "upper": None}
    rows = registry.list_trials("alpha")
    assert rows and json.loads(rows[0].metrics_json)["2x_delta_bps_upper"] is None


def test_veto_separate_endpoints_and_kind(registry: ResearchArtifactRegistry) -> None:
    days = _sessions()
    c, t = _arms(days, "veto")
    outcome = evaluate_veto_ablation(
        days, c, t, design=_VETO, joint_power_lcb=0.9, registry=registry, trial_id="veto-pass"
    )
    assert outcome.verdict == "PASS"
    assert outcome.estimates["base_delta_maxdd_pp"].point > 1.0
    assert outcome.estimates["2x_delta_sharpe"].lower > -0.10
    # Drawdown still improves when out of the market, but Sharpe is unmeasured.
    flat = replace(t, stress_2x=CostPath((0.0,) * len(days)))
    degenerate = evaluate_veto_ablation(
        days, c, flat, design=_VETO, joint_power_lcb=0.9, registry=registry, trial_id="veto-flat"
    )
    assert degenerate.verdict == "INCONCLUSIVE"
    assert degenerate.estimates["2x_delta_sharpe"].point is None
    # First-day drawdown is included (NAV origin, not first closing NAV).
    c = replace(c, base=CostPath((-0.08, 0.02, 0.03, 0.04, 0.02, 0.01, 0.06, 0.03)))
    t = replace(t, base=CostPath((-0.01, 0.02, 0.03, 0.04, 0.02, 0.01, 0.06, 0.03)))
    first_day = evaluate_veto_ablation(
        days, c, t, design=_VETO, joint_power_lcb=0.9, registry=registry, trial_id="with-origin"
    )
    assert first_day.estimates["base_delta_maxdd_pp"].point == pytest.approx(7.0)
    with pytest.raises(ValueError, match="cannot be mixed"):
        evaluate_alpha_ablation(
            days, c, t, design=_ALPHA, joint_power_lcb=0.9, registry=registry, trial_id="mixed"
        )
    assert registry.list_trials("alpha") == ()
    rows = registry.list_trials("veto")
    assert rows and [row.n_trials_cumulative for row in rows] == [3, 2, 1]


def test_veto_drawdown_gain_does_not_override_sharpe_noninferiority(
    registry: ResearchArtifactRegistry,
) -> None:
    days = _sessions()
    c, t = _arms(days, "veto")
    c = replace(c, base=CostPath((-0.08, 0.07) * 4))
    t = replace(t, base=CostPath((-0.025, 0.005) * 4))
    result = evaluate_veto_ablation(
        days, c, t, design=_VETO, joint_power_lcb=0.9, registry=registry, trial_id="risk-tradeoff"
    )
    assert result.estimates["base_delta_maxdd_pp"].lower > 1.0
    assert result.estimates["base_delta_sharpe"].upper < -0.10
    assert (result.verdict, result.reason) == ("FAIL", "AT_OR_BELOW_THRESHOLD:base_delta_sharpe")


@pytest.mark.parametrize(
    "first,first_kind", [("AC-07-alpha", "alpha"), ("AC-07-veto", "veto"), ("EF-002", "alpha")]
)
def test_seal_id_exclusive_across_alpha_veto_and_ef002(
    registry: ResearchArtifactRegistry, first: str, first_kind: TestKind
) -> None:
    # Opaque fake digests only; no seal/open call and no holdout bytes exist.
    ids: tuple[tuple[str, TestKind], ...] = (
        ("AC-07-alpha", "alpha"),
        ("AC-07-veto", "veto"),
        ("EF-002", "alpha"),
    )
    for hypothesis, _ in ids:
        registry.register_hypothesis(hypothesis, SYNTHETIC_FIXTURE)
    kwargs = {"dataset_pin_sha256": "1" * 64, "git_commit": "0" * 40, "holdout_seal_id": "d" * 64}
    registry.register_prereg(first, first.encode(), test_kind=first_kind, **kwargs)
    for hypothesis, kind in ids:
        if hypothesis != first:
            with pytest.raises(RegistryError, match="cannot be shared"):
                registry.register_prereg(hypothesis, hypothesis.encode(), test_kind=kind, **kwargs)


def test_cli_validates_only_open_drafts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ORACLE_MODE", "research")
    monkeypatch.setattr("sys.argv", ["oracle", "research", "ac07-verify-spec"])
    with pytest.raises(SystemExit) as done:
        main()
    assert done.value.code == 0
    docs = json.loads(capsys.readouterr().out)
    assert set(docs) == {"alpha", "veto"}
    for kind, doc in docs.items():
        assert doc["status"] == "DRAFT_NOT_FROZEN"
        assert doc["criterion_status"] == "OPEN"
        assert doc["design"]["test_kind"] == kind
        assert doc["opened_at"] == "NEVER"
        assert doc["holdout_freeze_sha256"] == "UNASSIGNED"
        assert doc["market_trials"] == 0
        assert len(doc["sha256"]) == 64
