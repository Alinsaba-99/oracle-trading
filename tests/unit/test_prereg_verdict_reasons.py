"""Il motivo di un fallimento di tree-integrity nel report di qualifica.

Regressione D1 (2026-09-17): il report BL-727 dichiarava "HEAD 7f4058a… !=
pinned 7f4058a…" — due stringhe identiche. La causa reale era un working
tree sporco, e il campo verdetto era REJECTED_TREE_INTEGRITY mentre
ORACLE_AUTOPILOT_STATUS.md lo dava per QUALIFICATO.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from analytics.research.factory.prereg import PreregErrorKind, describe_tree_failure  # noqa: E402
from scripts.run_bl726_prereg_qualification import _tree_reason  # noqa: E402


def test_tree_reason_uses_describe_for_dirty_tree() -> None:
    reason = _tree_reason(
        PreregErrorKind.DIRTY_TREE,
        "working tree not clean in qualification-affecting paths; offending entries:\n   M x.py",
        head="abc",
        pinned="abc",
    )
    assert reason == describe_tree_failure(
        PreregErrorKind.DIRTY_TREE,
        "working tree not clean in qualification-affecting paths; offending entries:\n   M x.py",
        head="abc",
        pinned="abc",
    )
    assert "!=" not in reason


def test_tree_reason_uses_describe_for_head_mismatch() -> None:
    reason = _tree_reason(
        PreregErrorKind.HEAD_MISMATCH,
        "HEAD 'abc' does not match pre-registered commit 'def'",
        head="abc",
        pinned="def",
    )
    assert "HEAD_MISMATCH" in reason


def test_tree_reason_never_emits_identical_hashes_with_ne() -> None:
    """La regressione esatta: hash uguali e un != in mezzo.

    HEAD_MISMATCH con due hash uguali è impossibile per costruzione — il gate
    solleva quella causa solo quando differiscono. Quindi il caso da
    regredire è DIRTY_TREE, ed è l'unico in cui il vecchio codice stampava
    `same != same`.
    """
    reason = _tree_reason(PreregErrorKind.DIRTY_TREE, "msg", head="same", pinned="same")
    assert "same != same" not in reason
    assert "!=" not in reason


def test_tree_reason_handles_other_kinds_without_crashing() -> None:
    """GIT_FAILED non è un tree-mismatch: il report lo nomina, non lo indovina."""
    reason = _tree_reason(PreregErrorKind.GIT_FAILED, "git died", head="x", pinned="y")
    assert "GIT_FAILED" in reason
