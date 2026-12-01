"""§0 evidence parsing must fail closed, separately from the actual test gate."""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from audit.ac_evidence import (
    AC_IDS,
    REVIEWER,
    SANITIZED_PATH,
    cases_from_junit,
    manual_review,
    nodeids_bytes,
    receipt_command,
    safe_bytes,
)
from audit.repo_health import ROOT, ac_matrix


@pytest.mark.parametrize(
    ("cases", "total", "skipped", "expected"),
    [
        ("", 0, 0, "empty, failed or skipped"),
        ('<skipped message="fixture" />', 1, 1, "empty, failed or skipped"),
        ('<skipped message="fixture" />', 1, 0, "skipped mismatch"),
        ("", 2, 0, "selected mismatch"),
    ],
)
def test_junit_rejects_empty_skipped_and_inconsistent_suites(
    cases: str, total: int, skipped: int, expected: str
) -> None:
    elements = (
        '<testcase classname="tests.example.TestProbe" name="test_case[one]" '
        f'file="tests/example.py">{cases}</testcase>'
        if total
        else ""
    )
    data = (
        f'<testsuite tests="{total}" errors="0" failures="0" skipped="{skipped}">'
        f"{elements}</testsuite>"
    ).encode()
    with pytest.raises(ValueError, match=expected):
        cases_from_junit(data)


def test_junit_keeps_class_parameter_and_observation() -> None:
    counts, cases = cases_from_junit(b"""
        <testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">
            <testcase file="tests/test_demo.py" classname="tests.test_demo.TestCash"
                      name="test_trade[partial-size]">
                <properties><property name="max_drawdown" value="null" /></properties>
            </testcase>
        </testsuite></testsuites>
    """)
    assert counts == {"selected": 1, "executed": 1, "skipped": 0, "failed": 0, "errors": 0}
    key = "tests/test_demo.py::TestCash::test_trade[partial-size]"
    assert cases == {key: {"max_drawdown": "null"}}
    assert nodeids_bytes(cases) == (key + "\n").encode()


def test_receipt_redacts_path_only() -> None:
    argv = ["bash", "-p", "verify.sh", "argument with spaces", "PATH=/not-an-assignment"]
    raw = {"PATH": "/tmp/appimage/bin:/user/.venv/bin", "UV_NO_ENV_FILE": "1", "HOME": "/tmp/test"}
    command = receipt_command(raw, argv)
    assert shlex.split(command) == [
        "env",
        "-i",
        f"PATH={SANITIZED_PATH}",
        "UV_NO_ENV_FILE=1",
        "HOME=/tmp/test",
        *argv,
    ]
    assert raw["PATH"] not in command and raw["PATH"].endswith(".venv/bin")


def test_ac_matrix_reports_pending_without_signing_anything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def checked_packages(_root: Path, _tracked: set[str]) -> dict[str, list[dict[str, str]]]:
        return {
            cid: [{"path": f"docs/evidence/ac/{cid}.json", "sha256": "f" * 64}] for cid in AC_IDS
        }

    monkeypatch.setattr("audit.repo_health.check_packages", checked_packages)
    matrix = ac_matrix(ROOT)
    assert matrix["promotion"] == "DISABLED"
    rows = matrix["criteria"]
    assert [row["id"] for row in rows] == list(AC_IDS)
    for row in rows:
        assert row["status"] == "OPEN" and row["verified_open_in_matrix"] is True
        assert row["reviewer"] == REVIEWER and row["manual_review"] is None
        expected = (
            "DRAFT_PENDING_HUMAN_FREEZE"
            if row["id"] == "AC-07"
            else "EVIDENCE_PENDING_HUMAN_REVIEW"
        )
        assert row["evidence_status"] == expected


def test_manual_review_is_exactly_digest_bound_and_never_follows_symlinks(tmp_path: Path) -> None:
    folder = tmp_path / "docs/evidence/ac"
    folder.mkdir(parents=True)
    path = folder / "AC-02.review.json"
    rel = path.relative_to(tmp_path).as_posix()
    doc = {
        "reviewer": "Fixture reviewer",
        "evidence_sha256": "a" * 64,
        "status": "SIGNED_OFF",
        "date_utc": "2026-12-01",
    }
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert manual_review(tmp_path, "AC-02", "a" * 64, set()) is None
    assert manual_review(tmp_path, "AC-02", "b" * 64, {rel}) is None
    assert manual_review(tmp_path, "AC-02", "a" * 64, {rel}) == {
        "path": rel,
        "reviewer": "Fixture reviewer",
        "date_utc": "2026-12-01",
    }
    moved = path.rename(folder / "source.json")
    path.symlink_to(moved)
    assert manual_review(tmp_path, "AC-02", "a" * 64, {rel}) is None
    with pytest.raises(ValueError, match="symlink"):
        safe_bytes(tmp_path, rel)
