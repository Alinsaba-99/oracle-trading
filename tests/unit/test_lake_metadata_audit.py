"""BL-307/BL-096 — provenance and coverage audit on isolated Parquet metadata.

Auditing the operator's existing lake is a separate diagnostic
(``python -m market.ingestion.audit_lake_metadata --json``). These tests
verify what the audit reports, not that anyone's current lake is clean.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from market.ingestion import audit_lake_metadata as lake_audit
from tests.fixtures.normalized_lake import daily_bars, write_normalized_partitions

_ES_JAN = "normalized/symbol=ES/tf=1d/year=2020/month=01.parquet"
_ES_FEB = "normalized/symbol=ES/tf=1d/year=2020/month=02.parquet"
_NQ_JAN = "normalized/symbol=NQ/tf=1d/year=2020/month=01.parquet"
_DANGLING = "normalized/symbol=ES/tf=1d/year=2020/month=03.parquet"
_CLEAN_REPORT: dict[str, Any] = {
    "partitions_total": 3,
    "missing_lineage": [],
    "dangling_lineage": [],
    "coverage_total": 2,
    "coverage_incomplete": [],
    "coverage_row_mismatch": [],
    "unrepairable_partitions": [],
}


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


@pytest.fixture
def audit_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    # ES: 2 January bars + 3 February bars; NQ has a separate series count.
    root = tmp_path / "lake"
    write_normalized_partitions(root, daily_bars(5, start=datetime(2020, 1, 30)), symbol="ES")
    write_normalized_partitions(root, daily_bars(2, start=datetime(2020, 1, 30)), symbol="NQ")
    metadata = root / "metadata"
    metadata.mkdir()
    lineage = metadata / "lineage.json"
    coverage = metadata / "coverage.json"
    _write_json(lineage, {key: ["synthetic-fixture"] for key in (_ES_JAN, _ES_FEB, _NQ_JAN)})
    common = {
        "earliest": "2020-01-30T00:00:00+00:00",
        "sources": ["synthetic-fixture"],
        "version": 1,
        "last_touch": "2020-02-04T00:00:00+00:00",
    }
    _write_json(
        coverage,
        {
            "ES|1d": {**common, "rows": 5, "latest": "2020-02-03T00:00:00+00:00"},
            "NQ|1d": {**common, "rows": 2, "latest": "2020-01-31T00:00:00+00:00"},
        },
    )
    monkeypatch.setattr(lake_audit, "LAKE_ROOT", root)
    monkeypatch.setattr(lake_audit, "NORM_ROOT", root / "normalized")
    monkeypatch.setattr(lake_audit, "META_DIR", metadata)
    monkeypatch.setattr(lake_audit, "LINEAGE_PATH", lineage)
    monkeypatch.setattr(lake_audit, "COVERAGE_PATH", coverage)
    return lineage, coverage


@pytest.mark.usefixtures("audit_paths")
def test_complete_metadata_audits_clean() -> None:
    assert lake_audit.audit() == _CLEAN_REPORT


def test_audit_reports_partition_without_lineage(audit_paths: tuple[Path, Path]) -> None:
    lineage_path, _ = audit_paths
    lineage = _read_json(lineage_path)
    del lineage[_ES_FEB]
    _write_json(lineage_path, lineage)
    assert lake_audit.audit() == {**_CLEAN_REPORT, "missing_lineage": [_ES_FEB]}


def test_audit_reports_dangling_lineage_reference(audit_paths: tuple[Path, Path]) -> None:
    lineage_path, _ = audit_paths
    lineage = _read_json(lineage_path)
    lineage[_DANGLING] = ["synthetic-fixture"]
    _write_json(lineage_path, lineage)
    assert lake_audit.audit() == {**_CLEAN_REPORT, "dangling_lineage": [_DANGLING]}


@pytest.mark.parametrize("field", ["earliest", "latest", "sources", "version", "last_touch"])
def test_audit_reports_incomplete_coverage_schema(
    audit_paths: tuple[Path, Path], field: str
) -> None:
    _, coverage_path = audit_paths
    coverage = _read_json(coverage_path)
    del coverage["NQ|1d"][field]
    _write_json(coverage_path, coverage)
    assert lake_audit.audit() == {**_CLEAN_REPORT, "coverage_incomplete": ["NQ|1d"]}


def test_audit_reports_inflated_coverage_rows(audit_paths: tuple[Path, Path]) -> None:
    _, coverage_path = audit_paths
    coverage = _read_json(coverage_path)
    coverage["ES|1d"]["rows"] = 10  # BL-096: incremental refresh re-counted the same bars.
    _write_json(coverage_path, coverage)
    assert lake_audit.audit() == {
        **_CLEAN_REPORT,
        "coverage_row_mismatch": ["ES|1d: coverage=10 actual=5"],
    }
