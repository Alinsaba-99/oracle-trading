"""Write deterministic, evidence-aware health reports without LLM or service calls."""

from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime
from pathlib import Path

from audit.repo_health import (
    ROOT,
    ac_matrix,
    audit_open_gaps,
    budget_findings,
    contracts_parity,
    inventory,
    systemd_drift,
    write_json,
)
from audit.verification import Verification, run_check


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write only this JSON snapshot")
    args = parser.parse_args()
    sibling = ROOT.parent / "oracle-intel"
    budget = budget_findings(ROOT)
    parity = contracts_parity(sibling)
    checks = {
        check.value: run_check(ROOT, check, isolate=False)
        for check in (Verification.RUFF, Verification.MYPY, Verification.IMPORTS)
    }
    user_units = Path(
        os.environ.get("ORACLE_AUDIT_SYSTEMD_USER_DIR", "") or Path.home() / ".config/systemd/user"
    )
    day = datetime.now(UTC).date().isoformat()
    trading = inventory(ROOT)
    intel = inventory(sibling, sibling=True)
    report = {
        "schema_version": "oracle.health.v1",
        "date_utc": day,
        "trading": trading,
        "intel": intel,
        "architecture": budget,
        "architecture_violations": budget["violation_count"],
        "checks": checks,
        "intel_contracts": parity,
        "acceptance": ac_matrix(ROOT),
        "systemd": systemd_drift(ROOT, user_units),
        "open_gaps": audit_open_gaps(budget),
    }
    out = ROOT / "reports/health"
    # latest.json is a reviewed fixture-backed snapshot of a named source.
    # Ordinary audits must not dirty it or imply it reflects a live service.
    if args.output is None:
        write_json(out / f"{day}.json", report)
    target = args.output if args.output is not None else out / "local.json"
    write_json(target, report)
    print(f"Architecture violations: {budget['violation_count']} · {target}")
    print(f"Orphans: {len(budget['orphans'])} · verified entrypoints: {len(budget['entrypoints'])}")
    for name, source in (("trading", trading), ("intel", intel)):
        print(
            f"{name} declared_not_seen_in_ast: {source['dependencies']['declared_not_seen_in_ast']}"
        )
    return int(
        bool(budget["violation_count"])
        or parity["match"] is not True
        or intel["dependencies"]["core_count"] != 2
        or not all(row["verified_open_in_matrix"] for row in report["acceptance"]["criteria"])
        or any(
            source["dependencies"][key]
            for source in (trading, intel)
            for key in ("declared_not_seen_in_ast", "mapped_imports_not_declared")
        )
        or any(result["exit_code"] != 0 for result in checks.values())
    )


if __name__ == "__main__":
    raise SystemExit(main())
