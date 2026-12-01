"""Read only the two checked-in AC-07 drafts, never a dataset path."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from analytics.research.ablation_harness import validate_draft
from analytics.research.registry import TestKind

_ROOT = Path(__file__).resolve().parents[2]
_KINDS: tuple[TestKind, ...] = ("alpha", "veto")


def handle_ac07_verify_spec() -> int:
    docs = {}
    try:
        for kind in _KINDS:
            path = _ROOT / "docs/research/prereg" / f"INTEL-AC07-{kind.upper()}-DRAFT.md"
            if path.resolve(strict=True) != path or not path.is_file():
                raise ValueError("Expected a regular tracked draft path")
            data = path.read_bytes()
            spec = validate_draft(data.decode("utf-8"), kind)
            docs[kind] = {
                "sha256": hashlib.sha256(data).hexdigest(),
                **spec.model_dump(mode="json"),
            }
    except (OSError, ValueError):
        print("AC-07 draft specification invalid; no data accessed.", file=sys.stderr)
        return 1
    print(json.dumps(docs, sort_keys=True, allow_nan=False))
    return 0
