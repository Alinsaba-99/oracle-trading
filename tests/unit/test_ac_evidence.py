"""§0 evidence parsing must fail closed, separately from the actual test gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from audit.ac_evidence import cases_from_junit, manual_review, nodeids_bytes, safe_bytes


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
