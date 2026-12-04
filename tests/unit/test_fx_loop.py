"""Synthetic execution, one-transaction registry and DISCOVERY-only provenance tests."""

from __future__ import annotations

import json
import math
import sqlite3
import subprocess
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from numpy.testing import assert_allclose, assert_array_equal
from pydantic import ValidationError

from analytics.research import fx_loop as fx
from analytics.research.fx_dataset_v1 import (
    DATA_ROOT,
    HOLDOUT_START,
    PIN_PATH,
    SYMBOLS,
    FxDiscovery,
    FxHoldoutAccessError,
)
from analytics.research.fx_families import FxFeatures, FxHourly, FxSignal, from_discovery
from analytics.research.registry import DEFAULT_REGISTRY, Metric, ResearchArtifactRegistry
from tests.unit.test_fx_families import _fx_hours

_ROOT = Path(__file__).resolve().parents[2]
_MON = int(datetime(2015, 1, 5, tzinfo=UTC).timestamp() // 3600)


@pytest.fixture
def bundle() -> fx.FxSprintBundle:
    return fx.FxSprintBundle.model_validate_json((_ROOT / fx.SPEC_PATH).read_bytes())


def _market(
    *, prices: dict[tuple[int, str], float], decisions: Sequence[int], last: int
) -> fx.FxMarket:
    hours = np.arange(_MON, _MON + last + 1, dtype=np.int64)
    panel = np.full((len(hours), len(SYMBOLS)), np.nan)
    for (hour, name), price in prices.items():
        panel[hour, SYMBOLS.index(name)] = price
    market = fx.prepare_market(FxHourly(hours, panel, panel, panel), as_of_hour=int(hours[-1]))
    assert_array_equal(market.features.hours, _MON + np.asarray(decisions, dtype=np.int64))
    return market


def _signal(market: fx.FxMarket, targets: Mapping[str, Sequence[float]]) -> FxSignal:
    target = np.zeros_like(market.features.close)
    for name, weights in targets.items():
        target[:, SYMBOLS.index(name)] = weights
    return FxSignal(target, np.zeros_like(target, dtype=bool))


def test_tiers_sides_and_triple_swap_reprice_identical_book() -> None:
    portfolio, costs = fx.FxPortfolio(), fx.FxCostModel()
    trade, swap = costs.rates()
    assert_allclose(trade * 1e4, [1.0, 1.2, 1.0, 1.2, 1.2, 1.2, 1.5, 1.5, 2.0, 1.5, 2.0, 2.0, 3.5])
    assert_allclose(swap * 1e4, [0.35] * 7 + [0.45] * 4 + [1.0] * 2)
    names = ["EURUSD", "GBPUSD", "EURGBP", "XAUUSD", "XAGUSD"]
    fixture = {(hour, name): 10.0 for hour in (23, 25, 47, 49, 71) for name in names}
    market = _market(prices=fixture, decisions=[24, 48, 72], last=72)
    weights = {name: [(-1 if i % 2 else 1) * 0.15] * 3 for i, name in enumerate(names)}
    signal = _signal(market, weights)
    book = fx.simulate_fx(market, signal, portfolio=portfolio, costs=costs)
    equity = fx.equity_paths(market, book)
    assert_array_equal(book.fill_rows, [-1, 25])  # No fill at unquoted midnight.
    assert book.turnover_cash[25] == pytest.approx(0.75)
    assert book.spread_cash[25] == pytest.approx(0.15 * (1.0 + 1.2 + 1.5 + 2.0 + 3.5) / 1e4)
    assert book.swap_cash[24] == 0.0  # Opening at hour 25 cannot incur earlier swap.
    assert book.swap_cash[48] == pytest.approx(3 * 0.15 * (0.35 + 0.35 + 0.45 + 1 + 1) / 1e4)
    assert book.swap_cash[72] == pytest.approx(book.swap_cash[48] / 3)
    assert fx.swap_days(_MON + 120) == 0  # Saturday 00 UTC.
    assert fx.swap_days(_MON + 48 + 1) == 0
    assert_array_equal(equity.gross, 1.0)
    assert_allclose(equity.net, 1.0 - (book.spread_cash + book.swap_cash).cumsum())
    assert_allclose(equity.stress, 1.0 - (2 * book.spread_cash + 1.5 * book.swap_cash).cumsum())
    assert equity.stress[-1] < equity.net[-1] < equity.gross[-1]
    perf = fx.performance(market, book, equity).metrics
    spread_drag, swap_drag = perf["spread_slippage_drag_bps"], perf["swap_drag_bps"]
    assert spread_drag is not None and swap_drag is not None
    assert perf["spread_slippage_drag_bps_2x"] == pytest.approx(2 * spread_drag)
    assert perf["swap_drag_bps_2x"] == pytest.approx(1.5 * swap_drag)


def test_band_is_relative_to_active_names_and_risk_cuts_respect_quotes() -> None:
    old = np.array([0.1, 0.1, 0.1, 0.1, 0.25])
    desired = np.array([0.14, 0.16, 0.0, 0.099, 0.001])
    executable = np.array([True, True, True, True, False])
    forced = np.array([False, False, False, True, True])
    got = fx.rebalance_fx(
        old, desired, executable, forced, band=np.full(5, 0.25 / 5), portfolio=fx.FxPortfolio()
    )
    assert_allclose(got, [0.1, 0.16, 0.0, 0.0, 0.25])
    got = fx.rebalance_fx(
        np.zeros(13),
        np.full(13, 0.5),
        np.ones(13, dtype=bool),
        np.zeros(13, dtype=bool),
        band=np.zeros(13),
        portfolio=fx.FxPortfolio(),
    )
    assert np.abs(got).max() <= 0.25
    assert np.abs(got).sum() == pytest.approx(2.0)
    # Ex-ante ceiling uses equity after reserving the cost of the quoted fills.
    spread, _ = fx.FxCostModel().rates()
    got = fx.rebalance_fx(
        np.zeros(13),
        np.full(13, 0.5),
        np.ones(13, dtype=bool),
        np.zeros(13, dtype=bool),
        band=np.zeros(13),
        portfolio=fx.FxPortfolio(),
        spread=spread,
    )
    after_fee = 1 - np.abs(got) @ spread
    assert np.abs(got).max() / after_fee <= 0.25
    assert np.abs(got).sum() / after_fee <= 2.0


def test_pending_fill_and_gap_mark_do_not_use_future_prints() -> None:
    price = {
        (23, "EURUSD"): 10.0,
        (24, "EURUSD"): 10.0,
        (25, "EURUSD"): 20.0,
        (31, "EURUSD"): 22.0,
        (67, "EURUSD"): 11.0,
        (23, "USDJPY"): 10.0,
        (31, "USDJPY"): 30.0,
    }
    market = _market(prices=price, decisions=[24, 48, 72], last=72)
    signal = _signal(market, {"EURUSD": [0.20, 0.0, 0.0], "USDJPY": [-0.20, 0.0, 0.0]})
    book = fx.simulate_fx(
        market, signal, portfolio=fx.FxPortfolio(no_trade_band=0.0), costs=fx.FxCostModel()
    )
    equity = fx.equity_paths(market, book)
    assert_array_equal(book.fill_rows, [-1, 25, 31, 67])
    assert_allclose(equity.gross[:31], 1.0)  # The unfilled book cannot profit at hour 25.
    assert_allclose(equity.gross[31:67], 1.02)
    assert_allclose(equity.gross[67:], 0.91)  # Entire EURUSD gap move before real exit.
    assert book.units[-1, SYMBOLS.index("USDJPY")] != 0.0
    assert book.units[-1, SYMBOLS.index("EURUSD")] == 0.0
    np.testing.assert_allclose(
        equity.net[-1], equity.gross[-1] - book.spread_cash.sum() - book.swap_cash.sum()
    )
    risk = fx._daily_risk(market, book, equity.net)
    assert (risk.loss <= -0.05).sum() == 1
    assert risk.loss[2] < -0.10  # Intraday mark versus Wednesday 00 UTC.


def test_book_prefix_is_causal_through_sizing_bands_and_costs() -> None:
    raw = _fx_hours(22)
    cutoff = int(raw.hours[2600] // 4 * 4)
    portfolio, costs = fx.FxPortfolio(), fx.FxCostModel()
    whole = fx.prepare_market(raw, as_of_hour=int(raw.hours[-1]))
    prefix = fx.prepare_market(raw, as_of_hour=cutoff)
    n = len(prefix.features.hours)
    weights = np.zeros_like(whole.features.close)
    weights[:, :4] = np.array([0.20, -0.2, 0.18, -0.22])
    weights[80:, 1] = 0.19
    weights[80:, 0] = 0.05
    whole_book = fx.simulate_fx(
        whole,
        FxSignal(weights, np.zeros_like(weights, dtype=bool)),
        portfolio=portfolio,
        costs=costs,
    )
    cut_book = fx.simulate_fx(
        prefix,
        FxSignal(weights[:n], np.zeros_like(weights[:n], dtype=bool)),
        portfolio=portfolio,
        costs=costs,
    )
    fill = whole_book.fill_rows < len(prefix.hours)
    assert_array_equal(whole_book.fill_rows[fill], cut_book.fill_rows)
    assert_array_equal(whole_book.units[fill], cut_book.units)
    assert_array_equal(whole_book.spread_cash[: len(prefix.hours)], cut_book.spread_cash)
    assert_array_equal(whole_book.swap_cash[: len(prefix.hours)], cut_book.swap_cash)
    assert_array_equal(
        fx.equity_paths(whole, whole_book).net[: len(prefix.hours)],
        fx.equity_paths(prefix, cut_book).net,
    )


def test_linear_ic_uses_disjoint_trading_steps_across_weekend(bundle: fx.FxSprintBundle) -> None:
    rng = np.random.default_rng(17)
    n = 50
    dates = np.busday_offset(np.datetime64("2015-01-05"), np.arange(n)).astype(np.int64)
    forecast = rng.normal(0, 0.002, (n, len(SYMBOLS)))
    weights = forecast / np.abs(forecast).sum(axis=1, keepdims=True)
    price = np.ones_like(weights)
    for i in range(0, n - 2, 2):
        price[i + 1] = price[i] * (1 + forecast[i] * 0.35)
        realized = forecast[i] + rng.normal(0, 0.002, len(SYMBOLS))
        price[i + 2] = price[i] * (1 + realized)
    signal = FxSignal(weights, np.zeros_like(weights, dtype=bool))
    features = FxFeatures(dates * 24, price, price, price, np.zeros_like(price))
    got = fx.panel_ic_fx(features, signal, horizon=2, thresholds=bundle.thresholds)
    assert got.ic_windows == 24
    assert got.passes
    neg = fx.panel_ic_fx(
        features, replace(signal, weights=-weights), horizon=2, thresholds=bundle.thresholds
    )
    assert not neg.passes
    assert neg.linear_ic_mean == pytest.approx(-(got.linear_ic_mean or math.nan))


@pytest.mark.parametrize("invalid", ["gate", "variant", "holdout", "registry", "pin", "portfolio"])
def test_frozen_spec_rejects_changes(invalid: str) -> None:
    data = json.loads((_ROOT / fx.SPEC_PATH).read_bytes())
    if invalid == "gate":
        data["thresholds"]["ic_t_min"] = 2.499
    elif invalid == "variant":
        data["hypotheses"][0]["variants"][0]["lookback_days"] = 61
    elif invalid == "registry":
        data["expected_prior_alpha_trials"] = 0
    elif invalid == "pin":
        data["discovery_pin_sha256"] = "0" * 64
    elif invalid == "portfolio":
        data["portfolio"]["no_trade_band"] = 0.0
    else:
        data["holdout_path"] = "must-never-open.parquet"
    with pytest.raises(ValidationError):
        fx.FxSprintBundle.model_validate_json(json.dumps(data))


def test_runner_fails_closed_before_loader_on_dirty_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unclean(root: Path) -> str:
        assert root == tmp_path
        raise fx.FxLoopError("dirty")

    def forbid(**_kwargs: object) -> FxDiscovery:
        pytest.fail("unexpected read of real market data")

    monkeypatch.setattr(fx, "_clean_commit", unclean)
    monkeypatch.setattr(fx, "load_fx_discovery", forbid)
    registry_path = tmp_path / DEFAULT_REGISTRY
    registry_path.parent.mkdir()
    registry_path.touch()
    with pytest.raises(fx.FxLoopError, match="dirty"):
        fx.run_sprint1(tmp_path, expected_commit="a" * 40)


def test_runner_passes_pinned_1h_cutoff_and_refuses_sealed_rows(
    bundle: fx.FxSprintBundle, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def loader(**kwargs: object) -> FxDiscovery:
        assert kwargs == {
            "root": tmp_path / DATA_ROOT,
            "pin_path": tmp_path / PIN_PATH,
            "timeframe": "1h",
            "expected_pin_sha256": fx.PIN_SHA,
        }
        return FxDiscovery(
            pl.DataFrame({"ts": [HOLDOUT_START]}),
            dict.fromkeys(SYMBOLS, HOLDOUT_START),
            "1h",
            fx.UNIVERSE_PIN,
            fx.PIN_SHA,
        )

    monkeypatch.setattr(fx, "load_fx_discovery", loader)
    with pytest.raises(FxHoldoutAccessError, match="sealed"):
        fx._load_canonical(tmp_path, bundle)
    with pytest.raises(FxHoldoutAccessError, match="sealed"):
        from_discovery(
            loader(
                root=tmp_path / DATA_ROOT,
                pin_path=tmp_path / PIN_PATH,
                timeframe="1h",
                expected_pin_sha256=fx.PIN_SHA,
            )
        )


def _prior_alpha(path: Path) -> None:
    registry = ResearchArtifactRegistry(path)
    registry.register_hypothesis("fixture-alpha", "synthesized research evidence")
    digest = registry.register_prereg(
        "fixture-alpha",
        b"fixture only",
        dataset_pin_sha256="e" * 64,
        git_commit="a" * 40,
        test_kind="alpha",
    )
    for i in range(47):
        registry.record_trial(
            f"fixture-{i}",
            hypothesis_id="fixture-alpha",
            prereg_sha256=digest,
            dataset_pin_sha256="e" * 64,
            git_commit="a" * 40,
            test_kind="alpha",
            metrics={"measured": 0},
            verdict="REJECTED_FIXTURE",
        )


def test_registry_appends_exactly_eight_atomically_on_scratch(
    tmp_path: Path, bundle: fx.FxSprintBundle
) -> None:
    registry_path = tmp_path / "sprint.db"
    _prior_alpha(registry_path)
    prior = fx.alpha_snapshot(registry_path)
    commit, spec_sha = "b" * 40, "a" * 64
    entries = [
        fx._Registration(
            item,
            fx._manifest(bundle, item, commit=commit, spec_sha=spec_sha),
            {"measured": 63, "n_trials_dsr": 55},
            "REJECTED_IC",
        )
        for item in bundle.hypotheses
    ]
    registry = fx._FxRegistry(registry_path)
    bad = [*entries[:-1], replace(entries[-1], metrics={"dsr": float("nan")})]
    with pytest.raises(ValueError, match="Out of range"):
        registry.append_sprint(
            commit=commit, spec_sha=spec_sha, bundle=bundle, prior=prior, entries=bad
        )
    assert fx.alpha_snapshot(registry_path) == prior
    registry.append_sprint(
        commit=commit, spec_sha=spec_sha, bundle=bundle, prior=prior, entries=entries
    )
    after = fx.alpha_snapshot(registry_path)
    assert after[:47] == prior
    assert [trial.n_trials_cumulative for trial in after[47:]] == list(range(48, 56))
    assert all(json.loads(row.metrics_json)["n_trials_dsr"] == 55 for row in after[47:])
    with closing(sqlite3.connect(registry_path)) as conn:
        assert conn.execute(
            "select count(*) from preregs where holdout_sha256 is not null"
        ).fetchone() == (0,)
        for row, entry in zip(after[47:], entries, strict=True):
            assert row.prereg_sha256 == fx._sha(entry.manifest)
            expected = conn.execute(
                "SELECT manifest, git_commit FROM preregs WHERE prereg_sha256=?",
                (row.prereg_sha256,),
            ).fetchone()
            assert expected == (entry.manifest, commit)
    with pytest.raises(ValueError, match="ledger changed"):
        registry.append_sprint(
            commit=commit, spec_sha=spec_sha, bundle=bundle, prior=prior, entries=entries
        )


def test_dsr_deflates_every_book_on_n55_pbo_uses_only_stage2(
    monkeypatch: pytest.MonkeyPatch, bundle: fx.FxSprintBundle
) -> None:
    dsr_calls: list[int] = []
    pbo_counts: list[int] = []
    passes = iter([True] * 4 + [False] * 4)

    def fake_ic(*_args: object, **_kwargs: object) -> fx.FxIC:
        return fx.FxIC(10, 0.2, 3.0, 0.2, 0.1, next(passes))

    def fake_dsr(
        returns: np.ndarray, *, n_trials: int, bars_per_year: int, var_sharpe: float
    ) -> float:
        assert bars_per_year == 252 and var_sharpe > 0.0
        assert len(returns) > 48
        dsr_calls.append(n_trials)
        return 0.97

    def fake_pbo(series: Sequence[np.ndarray], *, n_splits: int, minimum_variants: int) -> float:
        assert (n_splits, minimum_variants) == (16, 4)
        pbo_counts.append(len(series))
        return 0.41

    raw = _fx_hours(28)
    market = fx.prepare_market(raw, as_of_hour=int(raw.hours[-1]))
    monkeypatch.setattr(fx, "panel_ic_fx", fake_ic)
    monkeypatch.setattr(fx, "deflated_sharpe_ratio", fake_dsr)
    monkeypatch.setattr(fx, "candidate_pbo", fake_pbo)
    evaluation = fx.evaluate_fx(market, bundle)
    result = evaluation.results
    assert evaluation.cscv.retained_sessions % 16 == 0
    assert dsr_calls == [55] * 8
    assert pbo_counts == [4]
    assert [r.performance.metrics["pbo"] for r in result] == [0.41] * 4 + [None] * 4
    assert {r.verdict for r in result[4:]} == {"REJECTED_IC"}


def test_stage2_fails_closed_on_missing_pbo_and_gate_boundaries(bundle: fx.FxSprintBundle) -> None:
    ic = fx.FxIC(8, 0.2, 3.0, 0.2, 0.1, True)
    metrics: dict[str, Metric] = {
        "net_sharpe_2x": 0.25,
        "net_total_2x": 0.01,
        "max_drawdown_1x": -0.149,
        "net_sharpe_1x": 0.5,
        "positive_years": 12,
        "dsr": 0.95,
        "pbo": None,
    }
    assert fx._verdict(ic, metrics, bundle.thresholds) == "REJECTED_PBO_UNMEASURED"
    assert fx._verdict(ic, {**metrics, "pbo": 0.5}, bundle.thresholds) == "REJECTED_PBO"
    assert fx._verdict(ic, {**metrics, "pbo": 0.49}, bundle.thresholds) == fx.CANDIDATE
    assert (
        fx._verdict(ic, {**metrics, "max_drawdown_1x": -0.15}, bundle.thresholds)
        == "REJECTED_DRAWDOWN"
    )


def test_one_shot_runner_publishes_only_after_preregistered_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = (
        fx.SPEC_PATH,
        Path("analytics/research/fx_families.py"),
        Path("analytics/research/fx_loop.py"),
        Path("tests/unit/test_fx_families.py"),
        Path("tests/unit/test_fx_loop.py"),
    )
    for path in paths:
        dest = tmp_path / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((_ROOT / path).read_bytes() if path == fx.SPEC_PATH else b"# fixture\n")
    (tmp_path / fx.REPORT_DIR).mkdir(parents=True)
    (tmp_path / fx.REPORT_DIR / "baseline.md").touch()
    (tmp_path / ".gitignore").write_text("experiments/\n.scratch/\n", encoding="utf-8")

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-b", fx.BRANCH)
    git("add", ".")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "freeze fixture",
    )
    commit = git("rev-parse", "HEAD")
    registry = tmp_path / DEFAULT_REGISTRY
    _prior_alpha(registry)
    prior = fx.alpha_snapshot(registry)
    monkeypatch.setattr(fx, "PRIOR_SHA", fx._sha(registry.read_bytes()))
    opened = 0

    def fixture_only(root: Path, bundle: fx.FxSprintBundle) -> fx.FxMarket:
        nonlocal opened
        assert root == tmp_path and bundle.discovery_pin_sha256 == fx.PIN_SHA
        assert git("status", "--porcelain") == ""
        assert fx.alpha_snapshot(registry) == prior
        opened += 1
        raw = _fx_hours(28)
        return fx.prepare_market(raw, as_of_hour=int(raw.hours[-1]))

    monkeypatch.setattr(fx, "_load_canonical", fixture_only)
    with pytest.raises(fx.FxLoopError, match="approved preregistration commit"):
        fx.run_sprint1(tmp_path, expected_commit="0" * 40)
    assert opened == 0
    publish = fx._publish_file
    publish_failed = False

    def fail_once(path: Path, payload: bytes) -> None:
        nonlocal publish_failed
        if (
            not publish_failed
            and path.name.endswith(".manifest.json")
            and len(fx.alpha_snapshot(registry)) == 55
        ):
            publish_failed = True
            raise OSError("fixture publication failed")
        publish(path, payload)

    with monkeypatch.context() as patch:
        patch.setattr(fx, "_publish_file", fail_once)
        with pytest.raises(OSError, match="publication failed"):
            fx.run_sprint1(tmp_path, expected_commit=commit)
    assert opened == 1 and len(fx.alpha_snapshot(registry)) == 55
    text = fx.publish_sprint1(tmp_path, expected_commit=commit)
    assert "Registry 47 → 55" in text
    assert fx.publish_sprint1(tmp_path, expected_commit=commit) == text
    (report_path,) = (tmp_path / fx.REPORT_DIR).glob("sprint1-discovery-*.json")
    report = json.loads(report_path.read_bytes())
    assert report["git_commit"] == commit
    assert report["n_trials_dsr"] == 55
    assert report["registry_sha256_after_audit"] == fx._sha(registry.read_bytes())
    assert report["alpha_trials_after"] == 55
    assert len(list((tmp_path / fx.PREREG_DIR).glob("*.manifest.json"))) == 8
    assert len(list((tmp_path / fx.REPORT_DIR).glob("sprint1-audit-*.md"))) == 1
    assert git("status", "--porcelain").count("?? ") == 11
    with pytest.raises(fx.FxLoopError, match="attempt already consumed"):
        fx.run_sprint1(tmp_path, expected_commit=commit)
    assert opened == 1
    assert fx.alpha_snapshot(registry)[:47] == prior
