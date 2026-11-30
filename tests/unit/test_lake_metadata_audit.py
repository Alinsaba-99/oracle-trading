"""BL-307 — Lake metadata audit: lineage/coverage completeness gate.

The audit is the repo's guardrail against silent provenance loss: every
partition under ``data/lake/normalized`` must be traceable in
``lineage.json``, and every coverage record must carry the full schema.
Runs against the real lake (fast — metadata + file scan only).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from market.ingestion.audit_lake_metadata import audit

REPO = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(not (REPO / "data/lake/normalized").exists(), reason="lake not present")
def test_no_partition_without_lineage() -> None:
    report = audit()
    missing = report["missing_lineage"]
    assert not missing, (
        f"{len(missing)} partition(s) without lineage — run "
        f"`uv run python -m market.ingestion.audit_lake_metadata --fix`:\n"
        + "\n".join(f"  {p}" for p in missing[:10])
    )


@pytest.mark.skipif(not (REPO / "data/lake/normalized").exists(), reason="lake not present")
def test_no_dangling_lineage_references() -> None:
    report = audit()
    assert not report["dangling_lineage"], (
        f"{len(report['dangling_lineage'])} lineage key(s) point to missing files"
    )


@pytest.mark.skipif(not (REPO / "data/lake/normalized").exists(), reason="lake not present")
def test_coverage_schema_complete() -> None:
    report = audit()
    incomplete = report["coverage_incomplete"]
    assert not incomplete, (
        f"{len(incomplete)} coverage record(s) missing schema fields — run "
        f"`uv run python -m market.ingestion.audit_lake_metadata --fix`:\n"
        + "\n".join(f"  {k}" for k in incomplete[:10])
    )


@pytest.mark.skipif(not (REPO / "data/lake/normalized").exists(), reason="lake not present")
def test_coverage_rows_match_actual_partitions() -> None:
    """BL-096: coverage 'rows' must equal the real normalized partition count.

    The pipeline used to accumulate rows += len(bars), inflating the count on
    incremental refreshes that re-merged already-stored bars (ES|1d showed
    13.044 declared vs 6.524 actual). The parquet is the truth.
    """
    report = audit()
    mismatches = report["coverage_row_mismatch"]
    assert not mismatches, (
        f"{len(mismatches)} coverage row-count(s) diverge from the partitions — "
        f"run `uv run python -m market.ingestion.audit_lake_metadata --fix`:\n"
        + "\n".join(f"  {m}" for m in mismatches[:10])
    )
