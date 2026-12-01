"""BL-726 — Pre-registration manifest loader + tree verifier tests.

The manifest is the anti-HARKing anchor: every value is pinned before
the qualification run, and any drift (code, thresholds, working tree)
trips the verifier.  These tests pin the loader's contract.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from analytics.research.factory.prereg import (
    PreregError,
    PreregErrorKind,
    Preregistration,
    describe_tree_failure,
    load_prereg,
    verify_clean_tree,
    verify_prereg_commit,
)

MANIFEST_SHA = "0123456789abcdef0123456789abcdef01234567"

# One representative file for each watched path, independent of the production list.
WATCHED_FILES = (
    "analytics/strategy/example.py",
    "analytics/research/prereg.py",
    "analytics/qualification/example.py",
    "analytics/metrics/example.py",
    "analytics/fundamental/simfin_loader.py",
)


def _good_manifest(extra: dict[str, object] | None = None) -> dict[str, Any]:
    base: dict[str, Any] = {
        "bl_id": "BL-726",
        "variant_name": "lane_b_composite_aggressive",
        "code_commit": MANIFEST_SHA,
        "parameters": {
            "use_composite": True,
            "composite_weights": [0.40, 0.40, 0.20],
            "composite_threshold": 0.65,
            "per_idea_stop_loss_pct": 0.05,
            "target_annual_vol": 0.40,
            "rebalance_months": 3,
            "top_n_holdings": 15,
        },
        "sample_window": {
            "qualification_start": "2020-01-01",
            "qualification_end": "2025-08-14",
            "train_subwindow": "2020-01-01 -> 2023-12-31",
            "validation_subwindow": "2024-01-01 -> 2025-08-14",
        },
        "pre_registered_thresholds": {
            "dsr_min": 0.95,
            "psr_min": 0.95,
            "pbo_max": 0.20,
            "haircut_sharpe_min": 0.50,
        },
    }
    if extra:
        base.update(extra)
    return base


def _write(tmp_path: Path, payload: dict[str, object]) -> Path:
    p = tmp_path / "manifest.json"
    p.write_text(json.dumps(payload), encoding="utf-8")
    return p


@pytest.fixture
def git_scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give setup and verifier subprocesses the same isolated Git environment."""
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_ATTR_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Prereg Fixture")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "fixture@example.test")
        monkeypatch.setenv(f"GIT_{role}_DATE", "2000-01-01T00:00:00Z")
    repo = tmp_path / "repo"
    repo.mkdir()
    return repo


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def _record_fixture_tree(repo: Path, message: str, *, parent: str | None = None) -> str:
    """Build synthetic history in the fixture repo without invoking hooks."""
    _git(repo, "add", "-A")
    tree = _git(repo, "write-tree")
    parents = ("-p", parent) if parent is not None else ()
    commit = _git(repo, "commit-tree", tree, *parents, "-m", message)
    _git(repo, "update-ref", "HEAD", commit)
    return commit


@pytest.fixture
def git_repo(git_scratch: Path) -> tuple[Path, str]:
    _git(git_scratch, "init", "-q", "--template=", "--object-format=sha1", "--initial-branch=main")
    for relative_path in ("README.md", *WATCHED_FILES):
        path = git_scratch / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("V1\n", encoding="utf-8")
    pin = _record_fixture_tree(git_scratch, "pin")
    return git_scratch, pin


def _add_manifest_commit(repo: Path, pin: str) -> str:
    # Simulate publishing the manifest without changing qualification inputs.
    (repo / "docs").mkdir()
    (repo / "docs" / "manifest.json").write_text("{}\n", encoding="utf-8")
    return _record_fixture_tree(repo, "manifest", parent=pin)


def _different_sha(sha: str) -> str:
    # Change the first digit while preserving a syntactically valid SHA-1.
    return ("0" if sha[0] != "0" else "1") + sha[1:]


# ---------------------------------------------------------------------------
# load_prereg
# ---------------------------------------------------------------------------


def test_load_good_manifest(tmp_path: Path) -> None:
    p = _write(tmp_path, _good_manifest())
    pre = load_prereg(p)
    assert isinstance(pre, Preregistration)
    assert pre.bl_id == "BL-726"
    assert pre.variant_name == "lane_b_composite_aggressive"
    assert pre.code_commit == MANIFEST_SHA
    assert pre.parameters["composite_threshold"] == 0.65
    assert pre.sample_window["qualification_start"] == "2020-01-01"
    assert pre.thresholds["dsr_min"] == 0.95


def test_load_rejects_root_not_mapping(tmp_path: Path) -> None:
    p = tmp_path / "manifest.json"
    p.write_text("[]", encoding="utf-8")
    with pytest.raises(PreregError, match="manifest root must be a mapping"):
        load_prereg(p)


def test_load_rejects_bad_commit(tmp_path: Path) -> None:
    p = _write(tmp_path, _good_manifest({"code_commit": "deadbeef"}))
    with pytest.raises(PreregError, match="40-char lowercase hex SHA-1"):
        load_prereg(p)


def test_load_rejects_missing_sample_window_keys(tmp_path: Path) -> None:
    bad = _good_manifest()
    del bad["sample_window"]["qualification_end"]
    p = _write(tmp_path, bad)
    with pytest.raises(PreregError, match="qualification_end"):
        load_prereg(p)


def test_load_rejects_non_string_window_values(tmp_path: Path) -> None:
    bad = _good_manifest()
    bad["sample_window"]["qualification_start"] = 20200101
    p = _write(tmp_path, bad)
    with pytest.raises(PreregError, match="must be a string"):
        load_prereg(p)


def test_load_rejects_non_string_bl_id(tmp_path: Path) -> None:
    bad = _good_manifest({"bl_id": 726})
    p = _write(tmp_path, bad)
    with pytest.raises(PreregError, match="'bl_id' must be a non-empty string"):
        load_prereg(p)


def test_load_accepts_optional_extra_bag(tmp_path: Path) -> None:
    p = _write(
        tmp_path, _good_manifest({"extra": {"anti_harking_clause": "no edits after results"}})
    )
    pre = load_prereg(p)
    assert pre.extra["anti_harking_clause"] == "no edits after results"


def test_load_accepts_parameters_with_lists(tmp_path: Path) -> None:
    p = _write(tmp_path, _good_manifest())
    pre = load_prereg(p)
    assert pre.parameters["composite_weights"] == [0.40, 0.40, 0.20]


# ---------------------------------------------------------------------------
# verify_clean_tree — isolated repositories
# ---------------------------------------------------------------------------


def test_verify_rejects_non_hex_commit(tmp_path: Path) -> None:
    with pytest.raises(PreregError, match="40-char hex SHA-1"):
        verify_clean_tree("not-a-sha", repo_root=tmp_path)


def test_verify_rejects_head_mismatch(git_repo: tuple[Path, str]) -> None:
    repo, head = git_repo
    with pytest.raises(PreregError, match="does not match pre-registered commit"):
        verify_clean_tree(_different_sha(head), repo_root=repo)


def test_verify_accepts_clean_repo(git_repo: tuple[Path, str]) -> None:
    repo, head = git_repo
    verify_clean_tree(head, repo_root=repo)


def test_verify_rejects_untracked_file_in_whitelisted_path(git_repo: tuple[Path, str]) -> None:
    """An untracked file inside analytics/research/ MUST trip the verifier."""
    repo, head = git_repo
    flag = repo / "analytics" / "research" / "_prereg_test_flag.txt"
    flag.write_text("test", encoding="utf-8")
    with pytest.raises(PreregError, match="qualification-affecting paths"):
        verify_clean_tree(head, repo_root=repo)


def test_verify_accepts_untracked_file_outside_whitelist(git_repo: tuple[Path, str]) -> None:
    repo, head = git_repo
    (repo / "scratch.txt").write_text("ok", encoding="utf-8")
    verify_clean_tree(head, repo_root=repo)


def test_verify_rejects_git_command_failure(git_scratch: Path) -> None:
    """If git fails in a directory without a repo, the verifier surfaces that."""
    with pytest.raises(PreregError, match="git rev-parse HEAD failed"):
        verify_clean_tree("0" * 40, repo_root=git_scratch)


# ---------------------------------------------------------------------------
# Round-trip: the actual BL-726 manifest shipped with the repo loads cleanly.
# ---------------------------------------------------------------------------


def test_repo_manifest_loads() -> None:
    repo = Path(__file__).resolve().parents[2]
    pre = load_prereg(repo / "docs" / "research" / "prereg" / "BL-726.manifest.json")
    assert pre.bl_id == "BL-726"
    assert pre.variant_name == "lane_b_composite_aggressive"
    # The shipped manifest uses the BL-505d aggressive numbers; pin them.
    assert pre.parameters["composite_threshold"] == 0.65
    assert pre.parameters["per_idea_stop_loss_pct"] == 0.05
    assert pre.parameters["target_annual_vol"] == 0.40
    assert pre.thresholds["pbo_max"] == 0.20
    assert pre.thresholds["haircut_sharpe_min"] == 0.50


# ---------------------------------------------------------------------------
# PreregErrorKind — la causa del fallimento deve essere esplicita.
# Le due cause erano indistinguibili e il runner le riportava entrambe come
# "HEAD drift": un messaggio che si contraddiceva da solo (D1, 2026-09-17).
# ---------------------------------------------------------------------------


def test_head_mismatch_carries_head_mismatch_kind(git_repo: tuple[Path, str]) -> None:
    repo, head = git_repo
    with pytest.raises(PreregError) as exc:
        verify_clean_tree(_different_sha(head), repo_root=repo)
    assert exc.value.kind is PreregErrorKind.HEAD_MISMATCH


def test_dirty_tree_carries_dirty_tree_kind(git_repo: tuple[Path, str]) -> None:
    repo, head = git_repo
    flag = repo / "analytics" / "research" / "_prereg_kind_test_flag.txt"
    flag.write_text("test", encoding="utf-8")
    with pytest.raises(PreregError) as exc:
        verify_clean_tree(head, repo_root=repo)
    assert exc.value.kind is PreregErrorKind.DIRTY_TREE


def test_load_error_defaults_to_schema_kind(tmp_path: Path) -> None:
    p = _write(tmp_path, _good_manifest({"code_commit": "deadbeef"}))
    with pytest.raises(PreregError) as exc:
        load_prereg(p)
    assert exc.value.kind is PreregErrorKind.SCHEMA


def test_git_failure_carries_git_failed_kind(git_scratch: Path) -> None:
    """Il fallimento di git stesso e' una terza causa, non una delle altre due."""
    with pytest.raises(PreregError) as exc:
        verify_clean_tree("0" * 40, repo_root=git_scratch)
    assert exc.value.kind is PreregErrorKind.GIT_FAILED


def test_describe_head_mismatch_names_the_hash_drift() -> None:
    msg = describe_tree_failure(
        PreregErrorKind.HEAD_MISMATCH,
        "HEAD 'aaa' does not match pre-registered commit 'bbb'",
        head="aaa",
        pinned="bbb",
    )
    assert "HEAD_MISMATCH" in msg
    assert "aaa" in msg and "bbb" in msg


def test_describe_dirty_tree_does_not_claim_hash_drift() -> None:
    """Il bug D1: HEAD combaciava e il messaggio diceva comunque '!='."""
    msg = describe_tree_failure(
        PreregErrorKind.DIRTY_TREE,
        "working tree not clean in qualification-affecting paths",
        head="aaa",
        pinned="aaa",
    )
    assert "DIRTY_TREE" in msg
    assert "!=" not in msg
    assert "working tree not clean" in msg


# ---------------------------------------------------------------------------
# verify_prereg_commit — antenanza con percorsi sorvegliati invariati.
# Il manifest non puo' pinnare il commit che lo contiene (chicken-and-egg):
# senza questo, ogni re-run finisce con --allow-head-mismatch.
# ---------------------------------------------------------------------------


def test_verify_prereg_commit_accepts_exact_head(git_repo: tuple[Path, str]) -> None:
    repo, head = git_repo
    verify_prereg_commit(head, repo_root=repo)


def test_verify_prereg_commit_rejects_head_mismatch(git_repo: tuple[Path, str]) -> None:
    repo, head = git_repo
    with pytest.raises(PreregError) as exc:
        verify_prereg_commit(_different_sha(head), repo_root=repo)
    assert exc.value.kind is PreregErrorKind.HEAD_MISMATCH


@pytest.mark.parametrize("watched_file", WATCHED_FILES)
def test_verify_prereg_commit_rejects_a_real_ancestor_that_touched_watched_paths(
    git_repo: tuple[Path, str], watched_file: str
) -> None:
    """Ancestry is necessary but not sufficient: watched code must be unchanged."""
    repo, pin = git_repo
    manifest_commit = _add_manifest_commit(repo, pin)
    verify_prereg_commit(pin, repo_root=repo)

    (repo / watched_file).write_text("V2\n", encoding="utf-8")
    _record_fixture_tree(repo, "code", parent=manifest_commit)
    with pytest.raises(PreregError, match="qualification-affecting") as exc:
        verify_prereg_commit(pin, repo_root=repo)
    assert exc.value.kind is PreregErrorKind.HEAD_MISMATCH
    assert watched_file in str(exc.value)


def test_verify_prereg_commit_accepts_ancestor_with_clean_watched_paths(
    git_repo: tuple[Path, str],
) -> None:
    repo, pin = git_repo
    _add_manifest_commit(repo, pin)
    verify_prereg_commit(pin, repo_root=repo)


@pytest.mark.parametrize("ancestor", [False, True], ids=["exact-head", "ancestor"])
def test_verify_prereg_commit_rejects_dirty_tree(
    git_repo: tuple[Path, str], ancestor: bool
) -> None:
    repo, pin = git_repo
    if ancestor:
        _add_manifest_commit(repo, pin)
    (repo / "README.md").write_text("modified\n", encoding="utf-8")
    with pytest.raises(PreregError) as exc:
        verify_prereg_commit(pin, repo_root=repo)
    assert exc.value.kind is PreregErrorKind.DIRTY_TREE


def test_verify_prereg_commit_rejects_non_hex(tmp_path: Path) -> None:
    with pytest.raises(PreregError, match="40-char hex SHA-1"):
        verify_prereg_commit("not-a-sha", repo_root=tmp_path)
