"""BL-023 — M31 replay source, fail-closed gate, and causal slice contracts.

The maintained CLI is tested with the tracked ES pin and with generated monthly
lake partitions. The current live ES bar count and historical live-lake verdict
are operator diagnostics, not assertions about a fixture or a fresh checkout.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from argparse import Namespace
from collections import Counter
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from analytics.backtest import providers
from analytics.qualification.models import (
    GateDecision,
    MacroSurpriseEvent,
    QualificationReport,
    ReplayPeriod,
    ReplayRegime,
    ReplayVariant,
)
from analytics.qualification.periods import slice_period
from scripts import run_replay_qualification as official_runner
from tests.archived_scripts import ARCHIVE_ROOT, REPO_ROOT
from tests.fixtures.normalized_lake import daily_bars, write_normalized_partitions

_OFFICIAL = REPO_ROOT / "scripts" / "run_replay_qualification.py"
_PIN = REPO_ROOT / "data/pinned/ES_1d_m31.parquet"
_PROVENANCE = _PIN.with_suffix(".provenance.json")
_CONFIG = REPO_ROOT / "config/qualification/m31.yaml"
_PROFILE = REPO_ROOT / "data/prop_firm/topstep_tc_50k.json"
_LAKE_START = datetime(2001, 1, 1, tzinfo=UTC)
_LAKE_ROWS = 6537


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _macro_file(path: Path, *releases: datetime) -> Path:
    events = [
        MacroSurpriseEvent(
            event_time=release,
            available_at=release + timedelta(minutes=1),
            indicator=f"Synthetic CPI {release.date()}",
            actual=3.5,
            consensus=3.0,
            source="synthetic-fixture",
            source_sha256="a" * 64,
            retrieved_at=release + timedelta(minutes=5),
        )
        for release in releases
    ]
    payload = {"events": [event.model_dump(mode="json") for event in events]}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _run_cli(script: Path, work_dir: Path, *args: str, expected_exit: int) -> str:
    # Keep all relative data paths under tmp_path; only Git's HEAD comes from the checkout.
    git_dir = subprocess.check_output(
        ["git", "rev-parse", "--absolute-git-dir"], cwd=REPO_ROOT, text=True
    ).strip()
    result = subprocess.run(
        [
            sys.executable,
            str(script),
            *args,
            "--json-output",
            str(work_dir / "report.json"),
            "--markdown-output",
            str(work_dir / "report.md"),
        ],
        cwd=work_dir,
        env={**os.environ, "GIT_DIR": git_dir},
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == expected_exit, f"stdout={result.stdout}\nstderr={result.stderr}"
    return result.stdout


@pytest.fixture
def es_lake(tmp_path: Path) -> tuple[pl.DataFrame, Path]:
    """Write authentic lake partitions alongside a plausible, 503-bar stale cache."""
    lake = tmp_path / "data/lake"
    data = daily_bars(_LAKE_ROWS, start=_LAKE_START)
    write_normalized_partitions(lake, data, symbol="ES")
    metadata = lake / "metadata"
    metadata.mkdir()
    (metadata / "coverage.json").write_text('{"ES|1d": {"rows": 13042}}', encoding="utf-8")
    cache = tmp_path / "data/ohlcv/ES/1d.parquet"
    cache.parent.mkdir(parents=True)
    data.head(503).with_columns(pl.col("timestamp").dt.replace_time_zone(None)).write_parquet(cache)
    return data, cache


@pytest.mark.parametrize("warmup_bars", [0, 100, 250])
def test_slice_period_includes_exact_prior_bars_and_no_future(warmup_bars: int) -> None:
    # Weekends are absent: warmup is a bar count, not a calendar-day subtraction.
    data = daily_bars(360, start=datetime(2020, 1, 1, tzinfo=UTC)).filter(
        pl.col("timestamp").dt.weekday() <= 5
    )
    timestamps = data["timestamp"].to_list()
    period = ReplayPeriod(
        name="causal-window",
        regime=ReplayRegime.BULL,
        start=timestamps[115],
        end=timestamps[154],
        selection_metric="fixture",
        selection_score=1.0,
    )
    sliced = slice_period(data.reverse(), period, warmup_bars=warmup_bars)
    assert sliced["timestamp"].to_list() == timestamps[max(0, 115 - warmup_bars) : 155]
    # A future price shock must not change the returned bars, including warmup.
    changed = data.with_columns(
        pl.when(pl.col("timestamp") > period.end)
        .then(99999.0)
        .otherwise(pl.col("close"))
        .alias("close")
    )
    assert_frame_equal(slice_period(changed, period, warmup_bars=warmup_bars), sliced)


def test_lake_loader_rejects_sub_floor_partitions_not_just_a_missing_lake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "lake"
    write_normalized_partitions(root, daily_bars(503, start=_LAKE_START), symbol="ES")
    monkeypatch.setattr(providers, "NORM_ROOT", root / "normalized")
    args = Namespace(data_source="lake", symbol="ES", timeframe="1d")
    with pytest.raises(
        ValueError, match=r"^Lake ES\|1d row-count below floor: got 503, expected >= 6534"
    ):
        official_runner._load_data(args)


def test_official_runner_lake_overrides_stale_cache_and_exercises_full_gate(
    tmp_path: Path, es_lake: tuple[pl.DataFrame, Path]
) -> None:
    bars, cache = es_lake
    releases = tuple(_LAKE_START + timedelta(days=day, hours=13) for day in (800, 1600))
    macro = _macro_file(tmp_path / "macro.json", *releases)
    # Use a signal that trades on these synthetic bars so the authority gates run.
    stdout = _run_cli(
        _OFFICIAL,
        tmp_path,
        "--data-source",
        "lake",
        "--data",
        str(cache),
        "--symbol",
        "ES",
        "--timeframe",
        "1d",
        "--config",
        str(_CONFIG),
        "--prop-profile-evidence",
        str(_PROFILE),
        "--macro-events",
        str(macro),
        "--stop-mode",
        "atr",
        "--atr-multiple",
        "1.0",
        "--warmup-bars",
        "100",
        "--signal",
        "ema_trend",
        expected_exit=0,
    )
    report = QualificationReport.model_validate_json((tmp_path / "report.json").read_bytes())
    assert report.evidence.data_hash == f"lake:ES:1d:{bars.height}rows"
    assert report.evidence.point_in_time_data_verified
    assert report.evidence.macro_surprise_data_verified
    assert report.evidence.qualification_engine_certified
    assert report.summary.orders_persisted > 0
    assert report.decision is GateDecision.REJECTED, report.reasons
    assert "M31 decision: REJECTED" in stdout
    assert "Decisione: **REJECTED**" in (tmp_path / "report.md").read_text(encoding="utf-8")

    assert Counter(period.regime for period in report.periods) == {
        regime: 2 if regime is ReplayRegime.MACRO_SURPRISE else 3 for regime in ReplayRegime
    }
    assert report.summary.period_count == 17
    for regime in ReplayRegime:
        windows = sorted((p for p in report.periods if p.regime is regime), key=lambda p: p.start)
        assert all(left.end < right.start for left, right in pairwise(windows))
    assert {p.available_at for p in report.periods if p.regime is ReplayRegime.MACRO_SURPRISE} == {
        release + timedelta(minutes=1) for release in releases
    }

    variants = {variant.name for variant in ReplayVariant.factorial()}
    assert len(variants) == report.summary.executed_variant_count == 8
    assert report.summary.observation_count == len(report.observations) == 17 * 8
    assert {(obs.period_name, obs.variant_name) for obs in report.observations} == {
        (period.name, variant) for period in report.periods for variant in variants
    }
    assert all(obs.metrics.bars == 40 for obs in report.observations)


def test_official_runner_on_frozen_pin_blocks_without_macro_evidence(tmp_path: Path) -> None:
    macro = _macro_file(tmp_path / "macro.json")
    stdout = _run_cli(
        _OFFICIAL,
        tmp_path,
        "--data-source",
        "legacy",
        "--data",
        str(_PIN),
        "--data-provenance",
        str(_PROVENANCE),
        "--config",
        str(_CONFIG),
        "--prop-profile-evidence",
        str(_PROFILE),
        "--macro-events",
        str(macro),
        "--windows-per-regime",
        "1",
        "--require-pass",
        expected_exit=2,
    )
    report = QualificationReport.model_validate_json((tmp_path / "report.json").read_bytes())
    assert report.evidence.data_hash == _read_json(_PROVENANCE)["sha256"]
    assert report.decision is GateDecision.BLOCKED
    assert "M31 decision: BLOCKED" in stdout
    assert "Decisione: **BLOCKED**" in (tmp_path / "report.md").read_text(encoding="utf-8")
    assert not report.evidence.macro_surprise_data_verified
    assert any(reason.startswith("Macro surprise regime missing:") for reason in report.reasons)
    assert {p.regime for p in report.periods} == set(ReplayRegime) - {ReplayRegime.MACRO_SURPRISE}
    assert report.summary.period_count == 5
    assert report.summary.executed_variant_count == 8
    assert report.summary.observation_count == 40


def test_archived_legacy_smoke_reports_honest_n_on_frozen_pin(tmp_path: Path) -> None:
    """Check the archived compatibility path and its reported N, not historical return parity."""
    macro = _macro_file(tmp_path / "macro.json", datetime(2026, 1, 15, 13, tzinfo=UTC))
    _run_cli(
        ARCHIVE_ROOT / "run_m31_rerun.py",
        tmp_path,
        "--data-source",
        "legacy",
        "--data",
        str(_PIN),
        "--macro-events",
        str(macro),
        "--periods-slice",
        "5",
        "--quantities",
        "1",
        "2",
        expected_exit=1,
    )
    report = _read_json(tmp_path / "report.json")
    assert report["decision"] == "REJECTED"
    assert report["errors"] == []
    assert report["metadata"]["n_bars"] == 250
    assert report["metadata"]["periods_per_year"] == 252
    assert report["metadata"]["data_hash"] == _read_json(_PROVENANCE)["sha256"]
    assert report["metrics"]["unique_curves"] == report["thresholds"]["unique_curves"] == 10
    assert report["metrics"]["observations"] == 80
    assert "Curve uniche | 10" in (tmp_path / "report.md").read_text(encoding="utf-8")
