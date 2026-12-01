"""Read-only, offline manifest validation. Never creates an approval."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from core.domain.promotion_manifest import PromotionManifest, measure_runtime
from execution.rollback_controller import RollbackController


def handle_manifest_verify(args: argparse.Namespace) -> int:
    try:
        manifest = PromotionManifest.read(Path(args.manifest))
        now = datetime.now(UTC)
        runtime_match = None
        if args.runtime:
            measured = measure_runtime(
                Path(__file__).resolve().parents[2], manifest.mode, os.environ
            )
            runtime_match = manifest.matches(measured)
        effective = manifest.approved_at <= now and manifest.time_window.contains(now)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        print(
            "Manifest could not be verified (invalid document or unmeasurable runtime).",
            file=sys.stderr,
        )
        return 1
    print(
        json.dumps(
            {
                "manifest_digest": manifest.manifest_digest,
                "canonical_integrity": True,
                "effective_window": effective,
                "runtime_match": runtime_match,
                "disposable_rollback_manifest": RollbackController.supports_manifest(manifest),
                "authorization": "NOT_CHECKED__NO_STARTUP_PERMISSION",
            },
            sort_keys=True,
        )
    )
    return 0 if effective and runtime_match is not False else 1
