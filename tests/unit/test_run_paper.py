"""Focused startup guard tests for the paper runner entrypoint."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from core.domain.guard import ModeGuardError
from core.domain.mode import OracleMode

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "run_paper.py"


@pytest.fixture
def run_paper():
    spec = importlib.util.spec_from_file_location("run_paper", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_paper_runner_enforces_paper_mode(run_paper, monkeypatch) -> None:
    calls: list[tuple[OracleMode, dict[str, str] | None]] = []

    def fake_guard(mode: OracleMode, *, env=None, previous_mode=None) -> None:  # noqa: ARG001
        calls.append((mode, env))

    monkeypatch.setattr("core.domain.guard.guard", fake_guard)

    run_paper._enforce_paper_mode()

    assert calls == [(OracleMode.PAPER, None)]


def test_paper_runner_propagates_guard_failure(run_paper, monkeypatch) -> None:
    def reject(mode: OracleMode, *, env=None, previous_mode=None) -> None:  # noqa: ARG001
        raise ModeGuardError("paper mode required")

    monkeypatch.setattr("core.domain.guard.guard", reject)

    with pytest.raises(ModeGuardError, match="paper mode required"):
        run_paper._enforce_paper_mode()
