from __future__ import annotations

import json
import subprocess
from hashlib import sha256
from pathlib import Path

from audit.repo_health import ROOT, ac_matrix, budget_findings, contracts_parity, systemd_drift


def test_budget_rejects_new_modules_dependencies_and_inward_paths(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    root = tmp_path
    baseline = root / "baseline.json"
    baseline.write_text(json.dumps({"baseline_commit": "a" * 40, "paths": ["execution/old.py"]}))
    requirements = ",".join(f'"dep{i}"' for i in range(11))
    (root / "pyproject.toml").write_text(f"[project]\ndependencies = [{requirements}]\n")
    for name in ("execution", "policy", "warehouse", "scripts", "tests", "archive"):
        (root / name).mkdir()
    (root / "execution/old.py").write_text("import intel_bridge.gate\n")
    (root / "policy/new.py").write_text("from desk_analysts import client\n")
    (root / "warehouse/new.py").write_text("a = 1\n")
    (root / "warehouse/operational.py").write_text("a = 0\n")
    (root / "scripts/run.py").write_text("from warehouse import operational\n")
    (root / "tests/test_only.py").write_text("from warehouse import new\n")
    (root / "archive/historical.py").write_text("import warehouse.new\n")
    findings = budget_findings(root, baseline=baseline)
    assert findings["new_orphans"] == ["policy/new.py", "warehouse/new.py"]
    assert "warehouse/operational.py" in findings["unreferenced_outside_scripts_and_tests"]
    assert findings["violation_count"] == 5
    assert any("11 dependencies > 10" in item for item in findings["violations"])
    assert any(
        "execution.old:1 imports intel_bridge.gate" in item for item in findings["violations"]
    )
    assert any("policy.new:1 imports desk_analysts" in item for item in findings["violations"])


def test_artifacts_hashed_without_promoting_or_following_symlinks(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    docs = tmp_path / "docs"
    evidence = docs / "evidence/ac/AC-01"
    evidence.mkdir(parents=True)
    (docs / "ACCEPTANCE_CRITERIA_LIVE_PROMOTION.md").write_text(
        "### AC-01 — Evidence\n**Stato:** APERTO.\n"
    )
    (evidence / "result.json").write_bytes(b'{"passed":3}')
    (evidence / "link.json").symlink_to(evidence / "result.json")
    (evidence / "untracked.json").write_text("unreviewed")
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "add",
            "--",
            "docs/evidence/ac/AC-01/result.json",
            "docs/evidence/ac/AC-01/link.json",
        ],
        check=True,
    )
    rows = ac_matrix(tmp_path)["criteria"]
    assert len(rows) == 9 and all(row["status"] == "OPEN" for row in rows)
    first = rows[0]
    assert first["verified_open_in_matrix"] and first["evidence_status"] == "REVIEW_REQUIRED"
    assert first["artifacts"] == [
        {
            "path": "docs/evidence/ac/AC-01/result.json",
            "sha256": sha256(b'{"passed":3}').hexdigest(),
        }
    ]


def test_contract_schema_parity_and_honest_missing_sibling(tmp_path: Path) -> None:
    assert contracts_parity(ROOT.parent / "oracle-intel")["match"] is True
    assert contracts_parity(tmp_path) == {"match": None, "status": "UNAVAILABLE"}


def test_unit_drift_hashes_but_never_follows_links(tmp_path: Path) -> None:
    canonical = tmp_path / "ops/systemd"
    canonical.mkdir(parents=True)
    user = tmp_path / "installed"
    user.mkdir()
    (canonical / "oracle-a.service").write_text("local")
    (user / "oracle-a.service").write_text("different")
    (canonical / "oracle-b.timer").write_text("timer")
    (user / "oracle-b.timer").symlink_to(canonical / "oracle-b.timer")
    before = (user / "oracle-a.service").read_bytes()
    result = systemd_drift(tmp_path, user)
    assert [u["state"] for u in result["units"]] == ["DRIFT", "SYMLINK_NOT_READ"]
    assert (user / "oracle-a.service").read_bytes() == before
    assert (user / "oracle-b.timer").is_symlink()
