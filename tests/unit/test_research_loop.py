"""Mechanical tests for the disciplined discovery loop (Wave 3 gates).

The four properties that must never regress:

1. a builder that peeks one bar ahead is refused, bit for bit;
2. every attempt is a trial -- a failed screen still increments
   ``n_trials_cumulative`` and a larger counter still deflates the DSR;
3. a book that is profitable at base costs and negative at 2x costs is
   ``REJECTED_COST_STRESS``, not quietly reported as a candidate;
4. no path of the loop can carry a bar at or after the sealed boundary.

The panel here is synthetic and in-memory: no network, no ``data/``, no holdout.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from analytics.qualification.dsr import deflated_sharpe_ratio
from analytics.research import crypto_families
from analytics.research.crypto_dataset import (
    FUNDING_SCHEMA,
    HOLDOUT_START,
    KLINE_SCHEMA,
    CryptoPanel,
    HoldoutAccessError,
)
from analytics.research.crypto_families import FAMILIES, Features, build_features
from analytics.research.loop import (
    CostModel,
    GaBudget,
    HypothesisSpec,
    ICReport,
    LookaheadError,
    Simulation,
    SprintBundle,
    Thresholds,
    assert_causal,
    judge,
    panel_ic,
    recorded_trials,
    run_sprint,
    simulate_crypto,
)
from analytics.research.registry import ResearchArtifactRegistry

DIGEST = "a" * 64
COMMIT = "0" * 40
SYMBOLS = ("A0USDT", "A1USDT", "A2USDT", "A3USDT", "A4USDT", "A5USDT", "A6USDT", "A7USDT")
START = datetime(2022, 1, 1, tzinfo=UTC)


def _panel(*, bars: int = 3000, drift: float = 0.0002, sealed: bool = False) -> CryptoPanel:
    """A trending cross-section: each symbol keeps its own persistent drift."""
    rng = np.random.default_rng(11)
    stamps = [START + timedelta(hours=step) for step in range(bars)]
    frames = []
    settlements = []
    for index, symbol in enumerate(SYMBOLS):
        steps = rng.normal(drift * (index - 3.5), 0.001, bars)
        close = 100.0 * np.exp(np.cumsum(steps))
        frames.append(
            pl.DataFrame(
                {
                    "ts": stamps,
                    "symbol": [symbol] * bars,
                    "open": close,
                    "high": close * 1.001,
                    "low": close * 0.999,
                    "close": close,
                    "volume": [10.0] * bars,
                    "quote_volume": [1000.0] * bars,
                    "trades": [5.0] * bars,
                    "taker_buy_volume": [4.0] * bars,
                },
                schema=KLINE_SCHEMA,
            )
        )
        hours = [START + timedelta(hours=step) for step in range(0, bars, 8)]
        settlements.append(
            pl.DataFrame(
                {
                    "ts": hours,
                    "symbol": [symbol] * len(hours),
                    "rate": [0.00005 * (index - 3.5)] * len(hours),
                    "interval_hours": [8] * len(hours),
                },
                schema=FUNDING_SCHEMA,
            )
        )
    panel = CryptoPanel(
        bars=pl.concat(frames, how="vertical").sort("ts", "symbol"),
        funding=pl.concat(settlements, how="vertical").sort("ts", "symbol"),
        listings=dict.fromkeys(SYMBOLS, START),
        discovery_digest=DIGEST,
        pin_path=Path("docs/research/pins/crypto-perp-v1.pin.json"),
    )
    if not sealed:
        return panel
    intruder = panel.bars.head(1).with_columns(
        pl.lit(HOLDOUT_START).cast(panel.bars.schema["ts"]).alias("ts")
    )
    return CryptoPanel(
        bars=pl.concat([panel.bars, intruder], how="vertical"),
        funding=panel.funding,
        listings=panel.listings,
        discovery_digest=panel.discovery_digest,
        pin_path=panel.pin_path,
    )


def _spec(
    family: str = "funding_carry", variant: Mapping[str, float] | None = None
) -> HypothesisSpec:

    return HypothesisSpec(
        hypothesis_id=f"H-{family}",
        family=family,
        economic_mechanism=(
            "The leveraged long pays an extreme funding rate to hold a crowded basis "
            "trade up in and unwinds into the next settlement, so the dollar-neutral short of "
            "that crowding earns the carry and the reversal. Whoever keeps the leverage "
            "open after the squeeze loses exactly what the patient side collects."
        ),
        universe_pin_sha256=DIGEST,
        bar_timeframe="1h",
        rebalance_cadence="8h",
        ic_horizon_hours=8,
        variants=(dict(variant or {"carry_hours": 24.0}),),
    )


def _flat(features: Features, _params: Mapping[str, float]) -> np.ndarray:
    """A builder with no opinion: it must fail the IC screen, not the gate."""
    return np.zeros(features.close.shape)


def _simulation(net: np.ndarray, *, hours: int = 1) -> Simulation:
    """An honest Simulation wrapper so a gate can be tested without a backtest."""
    count = int(net.size)
    naive = datetime(2022, 1, 1)
    stamps = np.array(
        [naive + timedelta(hours=step) for step in range(count)], dtype="datetime64[ms]"
    )
    zeros = np.zeros(count)
    return Simulation(
        ts=stamps,
        net=net,
        gross=net,
        funding=zeros,
        costs=zeros,
        weights=np.zeros((count, 1)),
        turnover=zeros,
        unobserved_share=0.0,
        periods_per_year=8760.0 / hours,
    )


@pytest.mark.parametrize("hours", [1, 4])
def test_funding_settlements_are_bucketed_on_the_symbol_grid(hours: int) -> None:
    panel = _panel(bars=16)
    late, early = SYMBOLS[:2]
    bars = panel.bars.filter(
        (pl.col("symbol") != late) | (pl.col("ts") >= START + timedelta(hours=4))
    )
    # Omit a symbol's entire 4h bucket while the rest of the panel still trades.
    bars = bars.filter(
        (pl.col("symbol") != early)
        | (pl.col("ts") < START + timedelta(hours=8))
        | (pl.col("ts") >= START + timedelta(hours=12))
    )
    events = [
        (START + timedelta(milliseconds=6), early, 0.001, 8),
        (START + timedelta(hours=8, milliseconds=11), early, -0.002, 8),
        (START + timedelta(hours=8, milliseconds=6), late, 0.003, 8),
        (START + timedelta(milliseconds=11), late, 0.0625, 8),
    ]
    funding = pl.DataFrame(events, schema=FUNDING_SCHEMA, orient="row")
    features = build_features(bars=bars, funding=funding, listings=panel.listings, hours=hours)
    expected = np.zeros_like(features.funding)
    expected[0, 1] = 0.001
    expected[8 // hours, :2] = [0.003, -0.002]
    np.testing.assert_array_equal(features.funding, expected)
    assert features.bar_hours == hours
    assert features.funding_alignment == crypto_families.FundingAlignment(4, 3, 1, 0, 0.006)


def test_momentum_lookback_is_180_bars_on_a_four_hour_grid() -> None:
    panel = _panel(bars=4 * 200)
    features = build_features(
        bars=panel.bars, funding=panel.funding, listings=panel.listings, hours=4
    )
    weights = crypto_families.cross_sectional_momentum(features, {"lookback_hours": 720})
    assert not weights[:180].any()
    assert np.abs(weights[180]).sum() == pytest.approx(1.0)


def test_regime_tilt_favors_carry_in_calm_tape(monkeypatch: pytest.MonkeyPatch) -> None:
    panel = _panel(bars=80)
    features = build_features(
        bars=panel.bars, funding=panel.funding, listings=panel.listings, hours=4
    )
    steps = np.tile([0.0001, -0.0001], 10)
    steps[-4:] *= 100.0
    features = replace(
        features, close=np.broadcast_to(np.cumprod(1 + steps)[:, None], features.close.shape)
    )
    carry = np.zeros_like(features.close)
    momentum = carry.copy()
    carry[:, :2] = [0.5, -0.5]
    momentum[:, 2:4] = [0.5, -0.5]
    monkeypatch.setattr(crypto_families, "funding_carry", lambda *_: carry)
    monkeypatch.setattr(crypto_families, "cross_sectional_momentum", lambda *_: momentum)
    weights = crypto_families.regime_ensemble(features, {"regime_hours": 16, "calm_carry": 0.7})
    tilt = np.abs(weights[:, :2]).sum(axis=1)
    assert tilt[0] == pytest.approx(0.7)
    assert tilt[-1] == pytest.approx(0.3)
    with pytest.raises(ValueError, match="calm_carry"):
        crypto_families.regime_ensemble(features, {"calm_carry": 0.5})


def test_four_hour_simulation_earns_one_bar_and_six_turnovers_per_day() -> None:
    panel = _panel(bars=4 * 160)
    features = build_features(
        bars=panel.bars, funding=panel.funding.clear(), listings=panel.listings, hours=4
    )
    close = np.broadcast_to(100.0 * 1.01 ** np.arange(160)[:, None], features.close.shape)
    weights = np.zeros_like(close)
    weights[np.arange(160), np.arange(160) % 2] = 1.0
    spec = _spec().model_copy(update={"bar_timeframe": "4h", "rebalance_cadence": "4h"})
    sim = simulate_crypto(
        features=replace(features, close=close),
        weights=weights,
        spec=spec,
        cost=CostModel(fee_bps=0, slippage_bps=0),
    )
    np.testing.assert_allclose(sim.net[60:], 0.01, atol=1e-12)
    assert sim.turnover_daily() == pytest.approx(6 * sim.turnover.mean())
    np.testing.assert_array_equal(sim.ts, features.ts[1:])


@pytest.mark.parametrize("gap", [False, True])
def test_simulation_only_pays_the_next_contiguous_bars_funding(gap: bool) -> None:
    panel = _panel(bars=270)
    features = build_features(
        bars=panel.bars, funding=panel.funding.clear(), listings=panel.listings, hours=1
    )
    entry = 245
    close = np.full_like(features.close, 100)
    funding = np.zeros_like(close)
    funding[entry, 0] = -0.01
    funding[entry + (1 if gap else 2), 0] = -0.02
    ts = features.ts.copy()
    if gap:
        ts[entry + 1 :] += np.timedelta64(1, "h")
    weights = np.zeros_like(close)
    weights[entry:, 0] = 1.0
    sim = simulate_crypto(
        features=replace(features, ts=ts, close=close, funding=funding),
        weights=weights,
        spec=_spec().model_copy(update={"rebalance_cadence": "1h"}),
        cost=CostModel(fee_bps=0, slippage_bps=0),
    )
    assert sim.weights[entry, 0] == pytest.approx(1.0)
    assert sim.funding[entry - 1] == 0.0
    if gap:
        assert np.isnan(sim.net[entry])
        assert np.isnan(sim.funding[entry])
        assert sim.funding[entry + 1] == 0.0
        assert sim.unobserved_share > 0.0
        assert sim.funding_share() is None
    else:
        assert sim.funding[entry] == 0.0
        assert sim.funding[entry + 1] == pytest.approx(0.02)
        assert sim.gross[entry + 1] == sim.net[entry + 1] == sim.funding[entry + 1]
        assert sim.funding_share() == pytest.approx(1.0)


def test_total_return_ic_detects_persistent_carry_at_flat_prices() -> None:
    panel = _panel(bars=256)
    features = build_features(
        bars=panel.bars, funding=panel.funding.clear(), listings=panel.listings, hours=1
    )
    rng = np.random.default_rng(13)
    close = np.full_like(features.close, 100.0)
    close[:128] = 100 + np.arange(128)[:, None] % 2
    funding = np.zeros_like(close)
    for row in range(1, len(funding)):
        funding[row] = 0.99 * funding[row - 1] + rng.normal(0, 0.0001, close.shape[1])
    features = replace(features, close=close, funding=funding)
    weights = crypto_families.funding_carry(features, {"carry_hours": 8, "vol_hours": 256})
    weights[:128] = 0.0  # Use early prices only to warm up the H1 volatility estimate.
    ic = panel_ic(features=features, weights=weights, horizon=8, thresholds=Thresholds())
    assert ic.windows > 4
    assert ic.ic_mean is not None and ic.ic_mean > 0.0
    assert ic.price_ic_mean is None


def test_one_bar_lookahead_is_refused() -> None:
    panel = _panel(bars=600)
    features = build_features(
        bars=panel.bars, funding=panel.funding, listings=panel.listings, hours=1
    )

    def peeking(features: Features, _params: Mapping[str, float]) -> np.ndarray:
        return np.roll(features.close, -1, axis=0)

    def honest(features: Features, _params: Mapping[str, float]) -> np.ndarray:
        lagged = np.vstack([np.full((1, features.close.shape[1]), np.nan), features.close[:-1]])
        return np.nan_to_num(lagged)

    assert_causal(honest, features, {}, cut=300)
    with pytest.raises(LookaheadError):
        assert_causal(peeking, features, {}, cut=300)


def test_a_peeking_family_is_recorded_as_causality_rejected(tmp_path: Path) -> None:
    registry = ResearchArtifactRegistry(None)

    def peeking(features: Features, _params: Mapping[str, float]) -> np.ndarray:
        return np.roll(features.close, -1, axis=0)

    report = run_sprint(
        bundle=SprintBundle(sprint_id="probe", hypotheses=(_spec("funding_carry"),)),
        registry=registry,
        panel=_panel(bars=400),
        dataset_digest=DIGEST,
        holdout_digest=None,
        git_commit=COMMIT,
        prereg_dir=tmp_path / "prereg",
        verify_tree=False,
        ga=None,
        families={"funding_carry": peeking},
    )
    rows = registry.list_trials("alpha", limit=200)
    assert rows is not None and len(rows) == 1
    assert rows[0].verdict == "REJECTED_CAUSALITY"
    assert rows[0].n_trials_cumulative == 1
    assert report["sprint_verdict"] == "REJECTED"


def test_a_sealed_bar_in_the_panel_is_refused(tmp_path: Path) -> None:
    with pytest.raises(HoldoutAccessError):
        run_sprint(
            bundle=SprintBundle(sprint_id="probe", hypotheses=(_spec("funding_carry"),)),
            registry=ResearchArtifactRegistry(None),
            panel=_panel(bars=400, sealed=True),
            dataset_digest=DIGEST,
            holdout_digest=None,
            git_commit=COMMIT,
            prereg_dir=tmp_path,
            verify_tree=False,
            ga=None,
            families={"funding_carry": _flat},
        )


def test_the_sealed_boundary_is_pinned() -> None:
    assert datetime(2025, 7, 1, tzinfo=UTC) == HOLDOUT_START


def test_every_attempt_is_counted_even_when_it_is_rejected(tmp_path: Path) -> None:
    registry = ResearchArtifactRegistry(None)
    bundle = SprintBundle(
        sprint_id="probe", hypotheses=(_spec("funding_carry"), _spec("shock_reversal"))
    )
    report = run_sprint(
        bundle=bundle,
        registry=registry,
        panel=_panel(bars=600),
        dataset_digest=DIGEST,
        holdout_digest=None,
        git_commit=COMMIT,
        prereg_dir=tmp_path / "prereg",
        verify_tree=False,
        ga=None,
        families=dict.fromkeys(FAMILIES, _flat),
    )

    rows = registry.list_trials("alpha", limit=200)
    assert rows is not None
    assert [row.n_trials_cumulative for row in rows] == [2, 1]
    assert {row.verdict for row in rows} == {"REJECTED_IC"}
    assert recorded_trials(registry) == 2
    assert report["n_trials_used_for_dsr"] == 2

    context = json.loads(rows[0].metrics_json)
    assert context["measured"] == 0
    assert context["base_sharpe"] is None
    assert context["pbo"] is None


def test_diagnostic_pnl_cannot_advance_a_failed_ic_or_start_ga(tmp_path: Path) -> None:
    registry = ResearchArtifactRegistry(None)
    report = run_sprint(
        bundle=SprintBundle(
            sprint_id="diagnostic-probe",
            hypotheses=(_spec(),),
            expected_prior_alpha_trials=0,
            rejected_ic_diagnostics=True,
        ),
        registry=registry,
        panel=_panel(bars=600),
        dataset_digest=DIGEST,
        holdout_digest=None,
        git_commit=COMMIT,
        prereg_dir=tmp_path,
        verify_tree=False,
        ga=GaBudget(),
        families={"funding_carry": _flat},
    )
    assert report["sprint_verdict"] == "REJECTED"
    assert report["bounded_ga"]["status"] == "SKIPPED_NO_BASE_SIGNAL"
    row = report["hypotheses"][0]
    assert row["verdict"] == "REJECTED_IC"
    assert row["performance_diagnostic_only"]
    assert row["fee_slippage_drag_bps"] == 0.0  # Measured on an intentionally flat book.
    assert row["dsr"] is None and row["pbo"] is None
    assert recorded_trials(registry) == 1


def test_dsr_is_penalised_by_the_real_trial_count() -> None:
    rng = np.random.default_rng(3)
    # ~1.0 annualised Sharpe on four years of hourly bars: a real edge in the
    # sense that it is not noise, and still not enough against 40 trials.
    net = rng.normal(1.07e-5, 0.001, 35_000)
    base = _simulation(net)
    stress = _simulation(rng.normal(-1.07e-5, 0.001, 35_000))
    informative = ICReport(
        windows=250, ic_mean=0.04, ic_std=0.02, icir=2.0, icir_haircut=1.4, t_block=4.0, passes=True
    )

    outcome = judge(
        base=base, stress=stress, ic=informative, thresholds=Thresholds(), n_trials=40, pbo=0.2
    )

    assert outcome.name == "REJECTED_COST_STRESS"
    assert outcome.dsr is not None
    loose = deflated_sharpe_ratio(net, n_trials=1, periods_per_year=8760)
    assert loose is not None
    assert outcome.dsr < loose


def test_bounded_ga_never_runs_without_a_passing_screen(tmp_path: Path) -> None:
    report = run_sprint(
        bundle=SprintBundle(sprint_id="probe", hypotheses=(_spec("funding_carry"),)),
        registry=ResearchArtifactRegistry(None),
        panel=_panel(bars=600),
        dataset_digest=DIGEST,
        holdout_digest=None,
        git_commit=COMMIT,
        prereg_dir=tmp_path / "prereg",
        verify_tree=False,
        ga=GaBudget(population=2, generations=1),
        families={"funding_carry": _flat},
    )

    block = report.get("bounded_ga")
    assert isinstance(block, dict)
    assert block["status"] == "SKIPPED_NO_BASE_SIGNAL"
    assert block["evaluations_recorded"] == 0
    assert report["sprint_verdict"] == "REJECTED"


def test_bounded_ga_counts_every_individual_it_evaluates(tmp_path: Path) -> None:
    registry = ResearchArtifactRegistry(None)
    budget = GaBudget(population=2, generations=1)
    report = run_sprint(
        bundle=SprintBundle(sprint_id="probe", hypotheses=(_spec("funding_filtered_momentum"),)),
        registry=registry,
        panel=_panel(bars=3000),
        dataset_digest=DIGEST,
        holdout_digest=None,
        git_commit=COMMIT,
        prereg_dir=tmp_path / "prereg",
        verify_tree=False,
        ga=budget,
    )

    rows = registry.list_trials("alpha", limit=200)
    assert rows is not None
    block = report.get("bounded_ga")
    assert isinstance(block, dict)
    recorded = block["evaluations_recorded"]
    assert int(recorded) >= 1
    assert 1 <= recorded <= budget.evaluations
    # one base trial + every individual + one best-of-search trial, all registered
    assert len(rows) == 1 + recorded + 1
    # DSR is charged the budgeted ceiling, never the (smaller) realised count
    assert report["n_trials_used_for_dsr"] == 1 + budget.evaluations + 1


def test_a_book_that_passes_every_stage_is_the_only_candidate() -> None:
    hours = 35_000
    drift = 2.0e-4
    wave = 5.0e-5 * np.sin(np.arange(hours) * 2.0 * math.pi / 24.0)
    base = _simulation(drift + wave)
    stress = _simulation(0.9 * (drift + wave))
    informative = ICReport(250, 0.04, 0.02, 2.0, 1.4, 4.0, True)

    outcome = judge(
        base=base, stress=stress, ic=informative, thresholds=Thresholds(), n_trials=12, pbo=0.2
    )

    assert outcome.name == "CANDIDATE_READY_FOR_HOLDOUT"
    assert outcome.positive_years >= 3
