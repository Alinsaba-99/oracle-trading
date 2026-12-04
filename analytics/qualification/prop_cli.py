"""Evaluate exactly frozen S5-B5 with no trial writes or Holdout access.

Run from the repository with ``.venv/bin/python -m analytics.qualification.prop_cli``.
The only output writes are the two milestone-specific report files.
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Final

import numpy as np
import polars as pl

from analytics.metrics import sharpe_ratio
from analytics.qualification.prop_evaluator import (
    QDayMode,
    historical_replay,
    monte_carlo,
    stationary_block_indices,
)
from analytics.qualification.prop_guard import (
    DailyPropRecord,
    FloatArray,
    PropSimulation,
    prepare_prop_market,
    simulate_with_prop_guard,
)
from analytics.qualification.prop_profiles import (
    Guardrails,
    MonteCarloRules,
    PropProfile,
    load_prop_profile,
)
from analytics.qualification.prop_report import (
    CostStress,
    FrozenBaseline,
    Impact,
    MonteCarloCell,
    PropEvidence,
    PropReport,
    ReplayCell,
    Tier,
    write_prop_report,
)
from analytics.research.crypto_dataset import (
    HOLDOUT_START,
    CryptoPanel,
    _digest,
    load_discovery_panel,
    load_pin,
)
from analytics.research.crypto_dataset_v3 import (
    V3_DATA_ROOT,
    V3_NAME,
    V3_PIN_PATH,
    V3_START,
    V3_SURVIVORSHIP_STATUS,
)
from analytics.research.crypto_families import FAMILIES, build_features
from analytics.research.loop import (
    FeatureCache,
    HypothesisSpec,
    Simulation,
    SprintBundle,
    _features_for,
    _manifest_payload,
    load_spec,
    signal_matrix,
    simulate_crypto,
)

_ROOT: Final = Path(__file__).resolve().parents[2]
_BRANCH: Final = "research/g5-profit-engine-v1"
_DIGEST: Final = "ba88bc245d4ef1ae817200479f4180a15d0a57a4436b0128de79e81ef635ebb8"
_PIN_SHA: Final = "9429cf5ec062d3649731295de71a9b59c1e1d0d42b31c8f41b3cba3f4449006c"
_REGISTRY: Final = Path("experiments/research_registry.db")
_REGISTRY_SHA: Final = "fcc3588d3c567b1a2fad747bdccad30ee4b56b954def9a09e260b654d6ea242c"
_MANIFEST_SHA: Final = "d2bdd42c71df7cd429ce739c558f65c4e95ef5a0e4084f8b25382254540317a1"
_PREREG: Final = Path("docs/research/prereg/G5-CRYPTO-DISCOVERY-SPRINT5")
_OUT: Final = Path("docs/reports/g5-crypto")
_ORIGINAL: Final = _OUT / "sprint5-discovery-2026-12-03.json"
_PROFILES: Final = Path("config/qualification/prop_profiles")
# The frozen Crypto V1 report concerns HyroTrader only, not later FX baselines.
_HYRO_CONFIGS: Final = "hyrotrader_*.json"
_TIERS: Final = (1_000.0, 5_000.0, 25_000.0, 50_000.0, 100_000.0)
_MODES: Final[tuple[QDayMode, QDayMode]] = ("strict_hyro", "no_qday_constraint")
_COSTS: Final[tuple[CostStress, CostStress]] = (1, 2)
_BARS_PER_YEAR: Final = 2190


def _sha(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _git(*args: str) -> str:
    return subprocess.check_output(("git", "-C", str(_ROOT), *args), text=True).strip()


def _registry_snapshot() -> tuple[str, int]:
    path = _ROOT / _REGISTRY
    wal = path.with_name(path.name + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise ValueError("nonempty registry WAL: immutable snapshot would omit it")
    digest = _sha(path)
    if digest != _REGISTRY_SHA:
        raise ValueError(f"registry bytes do not match the 41-trial checkpoint: {digest}")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        trials = db.execute("SELECT count(*), sum(test_kind='alpha') FROM trials").fetchone()
        frozen = db.execute(
            "SELECT prereg_sha256, dataset_pin_sha256, verdict FROM trials "
            "WHERE hypothesis_id=? AND test_kind='alpha'",
            ("S5-B5",),
        ).fetchall()
    if trials != (41, 41) or frozen != [(_MANIFEST_SHA, _DIGEST, "REJECTED_PBO")]:
        raise ValueError("registry does not match the frozen S5-B5 checkpoint")
    return digest, 41


def _frozen_spec() -> HypothesisSpec:
    bundle = load_spec(_ROOT / _PREREG.with_suffix(".spec.json"))
    if not isinstance(bundle, SprintBundle) or bundle.dataset != V3_NAME:
        raise ValueError("wrong Sprint 5 bundle")
    spec = next(s for s in bundle.hypotheses if s.hypothesis_id == "S5-B5")
    manifest = (_ROOT / f"{_PREREG}.S5-B5.manifest.json").read_bytes()
    if sha256(manifest).hexdigest() != _MANIFEST_SHA:
        raise ValueError("committed S5-B5 manifest bytes have changed")
    if (
        manifest
        != _manifest_payload(
            spec,
            dataset=_DIGEST,
            holdout=None,
            commit="1812d0328a9578b15b3a8b2b5c371b81d06d0c92",
            survivorship_status=V3_SURVIVORSHIP_STATUS,
            discovery_start=V3_START.isoformat(),
        )
        or spec.universe_pin_sha256 != _DIGEST
        or len(spec.variants) != 1
    ):
        raise ValueError("spec is not the registered frozen S5-B5 variant")
    return spec


def _pinned_panel() -> tuple[CryptoPanel, int]:
    pin_path = _ROOT / V3_PIN_PATH
    if _sha(pin_path) != _PIN_SHA:
        raise ValueError("unrecognized v3 pin; refusing to open any data partition")
    pin = load_pin(pin_path=pin_path)
    scope = pin["discovery"]
    if not isinstance(scope, dict) or scope.get("digest") != _DIGEST:
        raise ValueError("wrong pinned discovery digest")
    files = scope.get("files")
    if not isinstance(files, list) or len(files) != 120 or _digest(files) != _DIGEST:
        raise ValueError("v3 discovery file manifest does not match its digest")
    for entry in files:
        end = entry.get("end_utc")
        if not isinstance(end, str) or datetime.fromisoformat(end) >= HOLDOUT_START:
            raise ValueError("v3 pin crosses the exclusive cutoff, refusing any parquet read")
    # This loader verifies each whole-file hash BEFORE decoding and rejects
    # symlinks/hard links, sealed paths and any non-DISCOVERY row. Exact pin
    # bytes + bound metadata constrain the expected rows before any decode.
    panel = load_discovery_panel(root=_ROOT / V3_DATA_ROOT, pin_path=pin_path, verify_hash=True)
    if panel.discovery_digest != _DIGEST or panel.dataset != V3_NAME:
        raise ValueError("loader returned the wrong discovery panel")
    for frame in (panel.bars, panel.funding):
        last = frame.select(pl.col("ts").max()).item()
        if not isinstance(last, datetime) or last >= HOLDOUT_START:
            raise ValueError("unrecognized last timestamp despite pinned decode")
    return panel, len(files)


def _profiles() -> tuple[PropProfile, ...]:
    p = tuple(
        sorted(
            (load_prop_profile(path) for path in (_ROOT / _PROFILES).glob(_HYRO_CONFIGS)),
            key=lambda x: x.account_size_usd,
        )
    )
    if tuple(x.account_size_usd for x in p) != _TIERS:
        raise ValueError("this milestone expects the original five tier sizes")
    if any(
        x.guardrails != Guardrails()
        or x.monte_carlo != MonteCarloRules()
        or x.min_order_notional_usd != 10.0
        or len(x.steps) != 2
        for x in p
    ):
        raise ValueError("this milestone uses the specified ex-ante guard and bootstrap settings")
    return p


def _source_hashes() -> dict[str, str]:
    tracked_inputs = (
        Path("analytics/research/loop.py"),
        Path("analytics/research/crypto_families.py"),
        Path("analytics/research/crypto_dataset.py"),
        _PREREG.with_suffix(".spec.json"),
        Path(f"{_PREREG}.S5-B5.manifest.json"),
        _ORIGINAL,
    )
    implementation = sorted(
        path.relative_to(_ROOT) for path in (_ROOT / "analytics/qualification").glob("prop_*.py")
    )
    profiles = sorted(path.relative_to(_ROOT) for path in (_ROOT / _PROFILES).glob(_HYRO_CONFIGS))
    return {str(path): _sha(_ROOT / path) for path in (*tracked_inputs, *implementation, *profiles)}


@dataclass(frozen=True, slots=True)
class _Performance:
    sharpe: float | None
    cagr: float | None
    vol: float | None
    max_dd: float | None
    by_year: dict[str, float | None]
    bars: int


def _performance(net: FloatArray, ts: np.ndarray) -> _Performance:
    def sr(r: FloatArray) -> float | None:
        if len(r) < 2 or float(np.std(r, ddof=1)) <= 0:
            return None
        value = sharpe_ratio(r, periods_per_year=_BARS_PER_YEAR)
        return value if math.isfinite(value) else None

    finite = np.isfinite(net)
    clean = net[finite]
    year_labels = ts[finite].astype("datetime64[Y]").astype(str)
    yearly = {
        (y if y != "2025" else "2025-H1"): sr(clean[year_labels == y])
        for y in ("2020", "2021", "2022", "2023", "2024", "2025")
    }
    if not clean.size:
        return _Performance(None, None, None, None, yearly, 0)
    equity = np.concatenate(([1.0], np.cumprod(1.0 + clean)))
    days = (ts[-1] - ts[0] + np.timedelta64(4, "h")) / np.timedelta64(1, "D")
    return _Performance(
        sr(clean),
        float(equity[-1] ** (365.0 / days) - 1.0),
        float(np.std(clean, ddof=1) * math.sqrt(_BARS_PER_YEAR)) if clean.size > 1 else None,
        float(np.min(equity / np.maximum.accumulate(equity) - 1.0)),
        yearly,
        int(clean.size),
    )


def _check_frozen_reference(official: Simulation, mult: CostStress) -> FrozenBaseline:
    reference = json.loads((_ROOT / _ORIGINAL).read_bytes())
    ref = next(row for row in reference["hypotheses"] if row["hypothesis_id"] == "S5-B5")
    perf = _performance(official.net, official.ts)
    expected = ref["net_sharpe_base" if mult == 1 else "net_sharpe_2x"]
    if perf.sharpe is None or not math.isclose(perf.sharpe, expected, abs_tol=1e-10):
        raise ValueError(f"frozen {mult}x S5-B5 did not reproduce official Sharpe")
    return FrozenBaseline(
        mult,
        perf.sharpe,
        perf.cagr,
        perf.vol,
        perf.max_dd,
        perf.by_year,
        float(np.abs(official.weights).max()),
        perf.bars,
    )


def _impact(book: PropSimulation, profile: PropProfile, name: str, mult: CostStress) -> Impact:
    p = _performance(book.net_4h, book.ts_4h)
    daily = book.records
    complete = [r for r in daily if r.intrabar_complete]
    dates = book.ts_4h.astype("datetime64[D]")
    luna_window = (dates >= np.datetime64("2022-05-08")) & (dates < np.datetime64("2022-05-16"))
    col = book.symbols.index("LUNAUSDT")
    luna = book.attribution_4h[luna_window, col]
    luna_observed = ~book.unobserved_4h[luna_window, col]
    relaxed = sum(
        any(
            abs(t.pnl_on_notional) >= profile.steps[0].qualifying_min_abs_pnl_on_notional - 1e-12
            for t in r.closures
        )
        for r in daily
    )
    return Impact(
        book=name,
        cost_mult=mult,
        net_sharpe=p.sharpe,
        cagr=p.cagr,
        annual_vol=p.vol,
        max_drawdown=p.max_dd,
        sharpe_by_year=p.by_year,
        max_single_weight=max(r.max_single_weight for r in daily),
        max_marked_weight=max(r.max_marked_weight for r in daily),
        max_gross=max(r.max_gross for r in daily),
        max_marked_gross=max(r.max_marked_gross for r in daily),
        max_abs_net=max(r.max_abs_net for r in daily),
        luna_net_model=float(luna.sum()),
        luna_net_observed_subtotal=float(luna[luna_observed].sum()),
        luna_unobserved_4h_bars=int((~luna_observed).sum()),
        luna_portfolio_net=float(np.prod(1 + book.net_4h[luna_window]) - 1.0),
        worst_4h_daily_dd=min(r.worst_4h_dd for r in daily),
        worst_1h_intrabar_dd=min(r.worst_1h_dd for r in daily),
        worst_1h_complete_dd=min((r.worst_1h_dd for r in complete), default=None),
        total_days=len(daily),
        complete_days=len(complete),
        days_le_3pct=sum(r.worst_1h_dd <= -0.03 + 1e-12 for r in daily),
        days_le_5pct=sum(r.worst_1h_dd <= -0.05 + 1e-12 for r in daily),
        daily_limit_breach_dates=tuple(
            r.day.isoformat() for r in daily if r.worst_1h_dd <= -0.05 + 1e-12
        ),
        soft_stop_dates=tuple(r.day.isoformat() for r in daily if r.soft_daily_stops),
        complete_days_le_3pct=sum(r.worst_1h_dd <= -0.03 + 1e-12 for r in complete),
        complete_days_le_5pct=sum(r.worst_1h_dd <= -0.05 + 1e-12 for r in complete),
        soft_stops=sum(r.soft_daily_stops for r in daily),
        strict_qualifying_days=sum(r.qualifying_closures > 0 for r in daily),
        relaxed_qualifying_days=relaxed,
        strict_qualifying_closures=sum(r.qualifying_closures for r in daily),
        missing_trade_closures=sum(r.unverified_closures for r in daily),
        execution_cap_exceptions=sum(r.constraint_exceptions for r in daily),
        risk_floor_overrides=sum(r.risk_floor_overrides for r in daily),
        emergency_cost_usd=sum(r.emergency_cost_usd for r in daily),
        pending_stop_at_end=book.pending_stop_at_end,
        pending_risk_exit_symbols=book.pending_risk_exit_symbols,
    )


def _tier(
    book: PropSimulation, no_floor_sharpe: float | None, size: float, mult: CostStress
) -> Tier:
    records = book.records
    orders = sum(r.orders_requested for r in records)
    skipped = sum(r.orders_truncated for r in records)
    entries = sum(r.entry_orders_requested for r in records)
    skipped_entries = sum(r.entry_orders_truncated for r in records)
    notion = sum(r.notional_requested_usd for r in records)
    missed_notion = sum(r.notional_truncated_usd for r in records)
    sr = _performance(book.net_4h, book.ts_4h).sharpe
    return Tier(
        size,
        mult,
        orders,
        skipped,
        skipped / orders if orders else 0.0,
        entries,
        skipped_entries,
        skipped_entries / entries if entries else 0.0,
        notion,
        missed_notion,
        missed_notion / notion if notion else 0.0,
        sr,
        no_floor_sharpe,
        sr - no_floor_sharpe if sr is not None and no_floor_sharpe is not None else None,
        sum(r.constraint_exceptions for r in records),
        sum(r.risk_floor_overrides for r in records),
    )


def evaluate_s5_b5() -> PropReport:
    branch, head = _git("branch", "--show-current"), _git("rev-parse", "HEAD")
    if branch != _BRANCH:
        raise ValueError(f"expected {_BRANCH}, got {branch}")
    before, count_before = _registry_snapshot()
    identity = _source_hashes()
    spec, profiles = _frozen_spec(), _profiles()
    reference = profiles[-1]
    panel, file_count = _pinned_panel()
    print(f"verified DISCOVERY panel: {file_count} files; {panel.bars.height} klines", flush=True)
    cache: FeatureCache = {}
    decision = _features_for(panel, spec, cache)
    hourly = build_features(
        bars=panel.bars,
        funding=panel.funding,
        listings=panel.listings,
        hours=1,
        regular_grid=True,
        track_funding_coverage=True,
    )
    signal = signal_matrix(FAMILIES[spec.family], decision, spec.variants[0])
    print("computed frozen signal and both grids", flush=True)
    frozen: list[FrozenBaseline] = []
    impacts: list[Impact] = []
    rolling: list[ReplayCell] = []
    monte: list[MonteCarloCell] = []
    tiers: list[Tier] = []
    bootstrap = reference.monte_carlo
    diagnostic = profiles[0].model_copy(update={"account_size_usd": 2500.0})
    for mult in _COSTS:
        cost = spec.cost_model_base if mult == 1 else spec.cost_model_2x
        official = simulate_crypto(
            features=decision, weights=signal, spec=spec, cost=cost, stress=mult == 2
        )
        print(f"{mult}x: frozen baseline Sharpe {official.sharpe()}", flush=True)
        frozen.append(_check_frozen_reference(official, mult))
        market = prepare_prop_market(
            hourly=hourly,
            decision=cache[4, True],
            raw=official,
            spec=spec,
            rules=reference.guardrails,
        )
        first_exposure = np.flatnonzero((np.abs(official.weights) > 1e-12).any(axis=1))
        if not first_exposure.size:
            raise ValueError("frozen book never goes active")
        first_day = market.hourly.ts[4 + 4 * int(first_exposure[0])].astype("datetime64[D]")
        raw_book = simulate_with_prop_guard(
            market,
            reference,
            cost=cost,
            base_cost=spec.cost_model_base,
            guarded=False,
            apply_min_order=False,
        )
        full_precision = simulate_with_prop_guard(
            market, reference, cost=cost, base_cost=spec.cost_model_base, apply_min_order=False
        )
        impacts.append(_impact(raw_book, reference, "S5-B5 Raw", mult))
        impact_no_floor = _impact(full_precision, reference, "S5-B5 + Prop Guard (no floor)", mult)
        impacts.append(impact_no_floor)
        n_economic = sum(r.day.isoformat() >= str(first_day) for r in full_precision.records)
        if mult == 1:
            indices = stationary_block_indices(
                n_economic,
                bootstrap.n_paths,
                bootstrap.horizon_days,
                bootstrap.mean_block_days,
                bootstrap.seed,
            )
            first_economic = full_precision.records[-n_economic].day
            last_economic = full_precision.records[-1].day
            expected_days = n_economic
        elif (
            n_economic != expected_days or full_precision.records[-n_economic].day != first_economic
        ):
            raise ValueError("cost scenarios do not share an aligned daily grid")
        for profile in (profiles[0], diagnostic, *profiles[1:]):
            floor_book = simulate_with_prop_guard(
                market, profile, cost=cost, base_cost=spec.cost_model_base
            )
            if profile.funded == reference.funded:
                no_floor_sr = impact_no_floor.net_sharpe
            else:
                comp = simulate_with_prop_guard(
                    market,
                    profile,
                    cost=cost,
                    base_cost=spec.cost_model_base,
                    apply_min_order=False,
                )
                no_floor_sr = _performance(comp.net_4h, comp.ts_4h).sharpe
            tiers.append(_tier(floor_book, no_floor_sr, profile.account_size_usd, mult))
            if profile is diagnostic:
                continue
            live_days: Sequence[DailyPropRecord] = floor_book.records[-n_economic:]
            if live_days[0].day != first_economic or live_days[-1].day != last_economic:
                raise ValueError("tier calendar differs from the frozen bootstrap grid")
            tier_index = profiles.index(profile)
            next_profile = profiles[tier_index + 1] if tier_index + 1 < len(profiles) else None
            if profile == reference:
                impacts.append(_impact(floor_book, profile, "S5-B5 + Prop Guard", mult))
                for mode in _MODES:
                    rolling.append(
                        ReplayCell(mult, mode, historical_replay(live_days, profile, mode))
                    )
            for haircut in bootstrap.haircuts if profile == reference else (0.30,):
                for mode in _MODES:
                    result = monte_carlo(
                        live_days,
                        profile,
                        mode,
                        haircut=haircut,
                        indices=indices,
                        next_profile=next_profile,
                    )
                    monte.append(
                        MonteCarloCell(
                            profile.account_size_usd,
                            mult,
                            mode,
                            next_profile.account_size_usd if next_profile else None,
                            result,
                        )
                    )
            print(f"{mult}x: finished tier ${profile.account_size_usd:,.0f}", flush=True)
    after, count_after = _registry_snapshot()
    if _source_hashes() != identity or _git("rev-parse", "HEAD") != head:
        raise ValueError("code or inputs changed while the report was running; refusing evidence")
    first_ts = panel.bars.select(pl.col("ts").min()).item()
    last_ts = panel.bars.select(pl.col("ts").max()).item()
    if not isinstance(first_ts, datetime) or not isinstance(last_ts, datetime):
        raise ValueError("missing discovery bounds")
    return PropReport(
        evidence=PropEvidence(
            contract="G5-PROP-GUARD-V1",
            report_date_utc=datetime.now(UTC).date().isoformat(),
            branch=branch,
            head=head,
            source_sha256=identity,
            manifest_sha256=_MANIFEST_SHA,
            registry_sha256_before=before,
            registry_sha256_after=after,
            registry_alpha_before=count_before,
            registry_alpha_after=count_after,
            dataset=panel.dataset,
            discovery_digest=panel.discovery_digest,
            dataset_pin_sha256=_PIN_SHA,
            discovery_files=file_count,
            discovery_klines=panel.bars.height,
            discovery_funding=panel.funding.height,
            first_kline_utc=first_ts.isoformat(),
            last_kline_utc=last_ts.isoformat(),
            holdout_start_utc=HOLDOUT_START.isoformat(),
            holdout_files_opened=0,
            holdout_rows_read=0,
            first_economic_day=first_economic.isoformat(),
            last_economic_day=last_economic.isoformat(),
            economic_days=n_economic,
            bootstrap_indices_sha256=sha256(indices.astype("<i8").tobytes()).hexdigest(),
            bootstrap_n_paths=bootstrap.n_paths,
            bootstrap_horizon_days=bootstrap.horizon_days,
            bootstrap_mean_block_days=bootstrap.mean_block_days,
            bootstrap_seed=bootstrap.seed,
            python_version=sys.version.split()[0],
            numpy_version=np.__version__,
            polars_version=pl.__version__,
        ),
        profiles=profiles,
        frozen_raw=tuple(frozen),
        impact=tuple(impacts),
        rolling=tuple(rolling),
        monte_carlo=tuple(
            sorted(
                monte,
                key=lambda c: (
                    c.account_size_usd,
                    c.cost_mult,
                    c.result.haircut,
                    _MODES.index(c.mode),
                ),
            )
        ),
        tiers=tuple(sorted(tiers, key=lambda t: (t.account_size_usd, t.cost_mult))),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=_ROOT / _OUT, help="report directory only")
    args = parser.parse_args(argv)
    report = evaluate_s5_b5()
    for path in write_prop_report(report, out=args.out):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
