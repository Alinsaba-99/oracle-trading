"""Synthetic coverage of the slow Sprint 3 signals and execution rules."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from analytics.research.crypto_dataset import (
    FUNDING_SCHEMA,
    KLINE_SCHEMA,
    CryptoPanel,
    pit_eligibility,
)
from analytics.research.crypto_families import (
    FAMILIES,
    Features,
    FundingAlignment,
    _btc_residuals,
    carry_crash_mask,
)
from analytics.research.loop import (
    CostModel,
    EnsembleSpec,
    FamilyName,
    FeatureCache,
    HypothesisSpec,
    ICReport,
    PITUniverse,
    Simulation,
    TrialBook,
    VariantResult,
    _cap_quoted_book,
    _ensemble_legs,
    _features_for,
    _stage_pbo,
    assert_causal,
    evaluate_orthogonal_ensemble,
    perturb_after,
    simulate_crypto,
)
from analytics.research.registry import ResearchArtifactRegistry


@pytest.fixture
def features() -> Features:
    rng = np.random.default_rng(20261202)
    rows, cols = 460, 12  # 4h; enough for beta warm-up plus 1080h of residuals.
    returns = rng.normal(0.0, 0.01, (rows, cols))
    close = 100 * np.exp(np.cumsum(returns, axis=0))
    stamps = np.datetime64("2022-01-01", "ms") + np.arange(rows) * np.timedelta64(4, "h")
    funding = rng.normal(0.0, 0.0003, (rows, cols))
    return Features(
        ts=stamps,
        symbols=("BTCUSDT", *[f"COIN{i}USDT" for i in range(cols - 1)]),
        close=close,
        high=close * 1.02,
        low=close * 0.98,
        open=close,
        volume=np.ones_like(close),
        quote_volume=np.full_like(close, 50_000_000.0),
        funding=funding,
        listed=np.ones_like(close, dtype=bool),
        bar_hours=4,
        funding_alignment=FundingAlignment(0, 0, 0, 0, 0.0),
    )


def _spec(family: FamilyName = "ts_mom_cs", *, label: str = "synthetic") -> HypothesisSpec:
    return HypothesisSpec(
        hypothesis_id=label,
        family=family,
        economic_mechanism=(
            "Synthetic fixture for testing trading rules "
            "with fabricated prices and an in-memory registry."
        ),
        universe_pin_sha256="a" * 64,
        bar_timeframe="4h",
        rebalance_cadence="1d",
        ic_horizon_hours=24,
        variants=({},),
        max_gross=1,
        no_trade_band_mode="relative_per_name",
        no_trade_band=0.30,
        pit_universe=PITUniverse(top_k=10),
    )


@pytest.mark.parametrize(
    ("family", "params"),
    [
        ("ts_mom_cs", {"lookback_hours": 720.0}),
        ("ts_mom_cs", {"lookback_hours": 1080.0}),
        ("vol_breakout_cs", {"lookback_hours": 720.0}),
        ("vol_breakout_cs", {"lookback_hours": 1080.0}),
        ("idio_mom_btc_neutral_cs", {"lookback_hours": 720.0}),
        ("idio_mom_btc_neutral_cs", {"lookback_hours": 1080.0}),
        ("carry_trend_filtered_cs", {"carry_hours": 336.0}),
        ("carry_trend_filtered_cs", {"carry_hours": 504.0}),
    ],
)
def test_all_variants_are_active_causal_and_neutral(
    features: Features, family: FamilyName, params: Mapping[str, float]
) -> None:
    eligible = np.ones_like(features.listed)
    eligible[:, 1:3] = False
    features = replace(features, eligible=eligible)
    spec = _spec(family)
    builder = FAMILIES[spec.family]
    cutoff = 454
    assert_causal(builder, features, params, cut=cutoff)
    weights = builder(features, params)
    assert np.any(weights[cutoff] != 0.0), "nonvacuous prefix before the perturbation"
    assert np.max(np.abs(weights.sum(axis=1))) <= 1e-12
    assert np.max(np.abs(weights).sum(axis=1)) <= 1.0 + 1e-12
    assert not weights[~eligible].any()
    if family == "carry_trend_filtered_cs":
        assert (weights[carry_crash_mask(features)] <= 0.0).all()
    if family == "idio_mom_btc_neutral_cs":
        assert not weights[:, 0].any()


def test_btc_residual_known_beta_and_contemporaneous_shock() -> None:
    market = np.tile([-0.02, 0.01, 0.015, -0.005], 8)
    asset = 2.5 * market + 0.001
    asset[24] += 0.08
    residual = _btc_residuals(np.column_stack([market, asset]), 0, 16)
    assert np.isnan(residual[:16, 1]).all()
    np.testing.assert_allclose(residual[16:24, 1], 0.001, atol=1e-12)
    assert residual[24, 1] == pytest.approx(0.081), "the current shock may not alter its own beta"


def test_pit_eligibility_uses_previous_closed_bar_and_deterministic_top_k() -> None:
    close = np.ones((800, 5))
    volume = np.broadcast_to([50.0, 40.0, 30.0, 30.0, 10.0], close.shape).copy()
    eligible, _ = pit_eligibility(
        close, volume, bar_hours=1, min_history_bars=720, top_k=3, stale_bars=2
    )
    assert not eligible[:720].any()
    assert eligible[720].tolist() == [True, True, True, False, False]
    volume[722, 4] = 1e9
    close[730:732, 0] = np.nan
    later, stale = pit_eligibility(
        close, volume, bar_hours=1, min_history_bars=720, top_k=3, stale_bars=2
    )
    assert later[:723].tobytes() == eligible[:723].tobytes()
    assert later[723, 4] and not later[723, 2]
    assert not stale[730, 0] and stale[731, 0]
    assert not later[732, 0], "a resumed print must rebuild its contiguous history"


def _flat(features: Features) -> Features:
    close = np.full_like(features.close, 100)
    return replace(features, close=close, funding=np.zeros_like(close))


def test_relative_band_runs_on_pit_eligible_count_not_universe_width(features: Features) -> None:
    features = _flat(features)
    spec = _spec()
    target = np.zeros_like(features.close)
    target[:, :10] = [0.10] * 5 + [-0.10] * 5
    target[216:, 0] += 0.04
    target[216:, 1] -= 0.04
    target[216:, 5] -= 0.027  # Between .30/12 and .30/10; must not trade.
    target[216:, 6] += 0.027
    sim = simulate_crypto(features=features, weights=target, spec=spec, cost=spec.cost_model_base)
    assert sim.weights[215, 0] == pytest.approx(0.1)
    assert sim.weights[216, 0] == pytest.approx(0.14)  # .04 > .30/10
    assert sim.weights[216, 1] == pytest.approx(0.06)
    assert sim.weights[216, 5] == pytest.approx(-0.1)
    assert sim.weights[217].tobytes() == sim.weights[216].tobytes()


def test_net_repair_after_band_and_suspension_keeps_frozen_lot(features: Features) -> None:
    features = _flat(features)
    spec = _spec()
    target = np.zeros_like(features.close)
    target[:, :3] = [0.5, -0.25, -0.25]
    target[216:, :3] = [0.56, -0.29, -0.27]
    close = features.close.copy()
    close[216:218, 0] = np.nan
    result = simulate_crypto(
        features=replace(features, close=close),
        weights=target,
        spec=spec,
        cost=spec.cost_model_base,
    )
    assert result.weights[215, 0] == result.weights[216, 0] == 0.5
    assert result.weights[218, 0] == 0.0
    assert result.stale_liquidations == 1
    assert result.stale_liquidation_cost == pytest.approx(0.5 * 8 / 1e4)
    assert result.exposure_cap_breach_bars == 0
    assert result.mean_abs_net_exposure is not None
    assert result.max_abs_net_exposure is not None and result.max_abs_net_exposure <= 0.05 + 1e-12


def test_post_band_repair_trims_only_overweight_side(features: Features) -> None:
    features = _flat(features)
    spec = _spec()
    target = np.zeros_like(features.close)
    target[:, :5] = [0.18, 0.27, -0.18, -0.14, -0.13]
    target[216:, :5] = [0.25, 0.27, -0.209, -0.164, -0.147]  # all offsetting deltas < .03
    spec = spec.model_copy(update={"max_gross": 2.0, "target_vol": 0.1})
    book = simulate_crypto(features=features, weights=target, spec=spec, cost=spec.cost_model_base)
    # The first rebalance scales to 2x, and the next would be net +0.14 without repair.
    assert book.weights[216, 2:5] == pytest.approx([-0.36, -0.28, -0.26])
    assert book.weights[216, :2].sum() == pytest.approx(0.95)
    assert book.weights[216].sum() == pytest.approx(0.05)


def test_net_repair_restores_quoted_hedge_after_gross_cap() -> None:
    book = _cap_quoted_book(
        np.array([0.4, -0.5, 0.5]),
        np.array([0.4, -0.3, 0.0]),
        locked=np.array([True, False, False]),
        eligible=np.array([False, True, True]),
        long_veto=np.zeros(3, dtype=bool),
        max_gross=1.0,
        max_net=0.05,
    )
    assert book == pytest.approx([0.4, -0.35, 0.0])


def test_stress_doubles_liquidation_even_with_zero_ordinary_fees(features: Features) -> None:
    features = _flat(features)
    close = features.close.copy()
    close[216:, 0] = np.nan
    target = np.zeros_like(close)
    target[:, :2] = [0.5, -0.5]
    free = CostModel(fee_bps=0, slippage_bps=0)
    spec = _spec().model_copy(update={"cost_model_base": free, "cost_model_2x": free})
    sim = simulate_crypto(
        features=replace(features, close=close), weights=target, spec=spec, cost=free, stress=True
    )
    assert sim.stale_liquidation_cost == pytest.approx(0.5 * 16 / 1e4)


def test_unhedgeable_frozen_position_is_reported(features: Features) -> None:
    features = _flat(features)
    spec = _spec()
    target = np.zeros_like(features.close)
    target[:, :2] = [0.5, -0.5]
    close = features.close.copy()
    close[216:218, 0] = np.nan
    close[215:219, 1] = np.nan  # short expires before the long
    book = simulate_crypto(
        features=replace(features, close=close),
        weights=target,
        spec=spec,
        cost=spec.cost_model_base,
    )
    assert book.weights[216, :2] == pytest.approx([0.5, 0.0])
    assert book.exposure_cap_breach_bars == 1


def test_carry_execution_veto_bypasses_rebalance_and_band(features: Features) -> None:
    spec = _spec("carry_trend_filtered_cs")
    features = _flat(features)
    close = features.close.copy()
    close[212:, 1] = 20  # intraday trend shock while long, after the initial rebalance
    targets = np.zeros_like(close)
    targets[:, :2] = [-0.5, 0.5]
    sim = simulate_crypto(
        features=replace(features, close=close),
        weights=targets,
        spec=spec,
        cost=spec.cost_model_base,
    )
    assert sim.weights[211, 1] == pytest.approx(0.5)
    assert sim.weights[212, 1] == 0
    assert sim.gross[211] == pytest.approx(-0.4)
    assert abs(sim.weights[212].sum()) <= 0.05 + 1e-12


def test_pit_book_prefix_is_invariant_through_band_and_costs(features: Features) -> None:
    spec = _spec()
    builder = FAMILIES[spec.family]
    cut = 350
    original = simulate_crypto(
        features=features, weights=builder(features, {}), spec=spec, cost=spec.cost_model_base
    )
    shocked = perturb_after(features, cut)
    changed = simulate_crypto(
        features=shocked, weights=builder(shocked, {}), spec=spec, cost=spec.cost_model_base
    )
    assert original.weights[: cut + 1].tobytes() == changed.weights[: cut + 1].tobytes()
    assert original.net[:cut].tobytes() == changed.net[:cut].tobytes()


def test_feature_cache_does_not_reuse_sparse_grid_for_pit() -> None:
    stamps = [datetime(2024, 1, 1, h, tzinfo=UTC) for h in (0, 1, 2, 3, 8, 9, 10, 11)]
    bars = pl.DataFrame(
        {
            key: stamps
            if key == "ts"
            else ["BTCUSDT"] * len(stamps)
            if key == "symbol"
            else [1.0] * len(stamps)
            for key in KLINE_SCHEMA
        },
        schema=KLINE_SCHEMA,
    )
    panel = CryptoPanel(
        bars, pl.DataFrame(schema=FUNDING_SCHEMA), {"BTCUSDT": stamps[0]}, "a" * 64, Path("fixture")
    )
    spec = _spec()
    sparse = spec.model_copy(update={"pit_universe": None})
    cache: FeatureCache = {}
    assert _features_for(panel, sparse, cache).close.shape[0] == 2
    regular = _features_for(panel, spec, cache)
    assert regular.close.shape[0] == 3 and np.isnan(regular.close[1, 0])
    assert _features_for(panel, sparse, cache).close.shape[0] == 2


def _book(values: np.ndarray) -> Simulation:
    stamps = np.datetime64("2022-01-01", "ms") + np.arange(len(values)) * np.timedelta64(4, "h")
    return Simulation(
        stamps,
        values,
        values,
        np.zeros_like(values),
        np.zeros_like(values),
        np.zeros((len(values), 1)),
        np.zeros_like(values),
        0.0,
        2190.0,
    )


def test_stage2_ensemble_filters_weak_variants_and_reuses_standalone_pbo() -> None:
    phase = 2 * np.pi * np.arange(720) / 60
    base, alternative = _book(0.001 * np.sin(phase) + 0.0002), _book(0.001 * np.cos(phase) + 0.0002)
    weak = _book(-base.net)
    drawdown = _book(np.concatenate(([-0.16], base.net[1:])))
    passing = ICReport(250, 0.04, 0.02, 2.0, 1.4, 4.0, True)

    def leg(
        family: FamilyName, name: str, a: Simulation, b: Simulation, *, ic: bool = True
    ) -> VariantResult:
        return VariantResult(
            _spec(family, label=name),
            {},
            passing if ic else replace(passing, passes=False),
            a,
            b,
            "STAGED",
            (),
            None,
            None,
        )

    st = [
        leg("ts_mom_cs", "test-a", base, base),
        leg("ts_mom_cs", "test-b", base, weak),
        leg("vol_breakout_cs", "test-c", alternative, alternative),
        leg("carry_trend_filtered_cs", "test-d", drawdown, alternative),
    ]
    rejected_ic = leg("idio_mom_btc_neutral_cs", "test-e", base, base, ic=False)
    ens = EnsembleSpec(ensemble_id="S3-ENS")
    assert list(_ensemble_legs(ens, st[:2])) == ["ts_mom_cs"]
    groups = _ensemble_legs(ens, [*st, rejected_ic])
    assert {
        family: [item.result.spec.hypothesis_id for item in legs] for family, legs in groups.items()
    } == {"ts_mom_cs": ["test-a"], "vol_breakout_cs": ["test-c"]}
    pbo = _stage_pbo(st, minimum_variants=4)
    assert pbo is not None and 0 <= pbo <= 1
    assert _stage_pbo(st[:3], minimum_variants=4) is None
    assert (
        _stage_pbo(
            [*st[:3], replace(st[3], base=_book(np.zeros_like(base.net)))], minimum_variants=4
        )
        is None
    )

    # Never access the production registry: this trial book uses SQLite :memory:.
    registry = ResearchArtifactRegistry(None)
    registry.register_hypothesis("S3-ENS", "Synthetic ensemble for unit testing")
    commit = "f" * 40
    digest = "a" * 64
    prereg = registry.register_prereg(
        "S3-ENS", b"fixture", dataset_pin_sha256=digest, git_commit=commit, test_kind="alpha"
    )
    trial_book = TrialBook(registry, prereg, "S3-ENS", digest, commit)
    skip = evaluate_orthogonal_ensemble(
        spec=ens, variants=st[:2], book=trial_book, trial_id="test-skip", standalone_pbo=pbo
    )
    assert skip["status"] == "SKIPPED_INSUFFICIENT_LEGS" and trial_book.recorded() == 0
    ran = evaluate_orthogonal_ensemble(
        spec=ens, variants=st, book=trial_book, trial_id="test-ran", standalone_pbo=pbo
    )
    row = ran["row"]
    assert isinstance(row, dict) and row["pbo"] == pbo and row["dsr_n_trials"] == 1
    assert trial_book.recorded() == 1
