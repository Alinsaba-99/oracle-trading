"""AC-09 synthetic checkout and independent reviewer fixtures (no production secrets)."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.domain.mode import MODE_ENV_PREFIX, OracleMode
from core.domain.promotion_manifest import (
    DISPOSABLE_BROKER,
    PromotionApproval,
    PromotionContext,
    PromotionManifest,
    measure_runtime,
)


def git_fixture(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "core.hooksPath=/dev/null", *args],
        check=True,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"},
    )


def fixture_checkout(root: Path) -> None:
    git_fixture(root, "init", "-q")
    (root / "uv.lock").write_text("fixture lock\n")
    (root / ".gitignore").write_text("fixtures/\n")
    (root / "fixtures").mkdir()
    (root / "fixtures/data.txt").write_text("synthetic dataset\n")
    (root / "fixtures/policy.txt").write_text("synthetic policy\n")
    git_fixture(root, "add", ".gitignore", "uv.lock")
    commit_fixture(root, "baseline fixture")


def commit_fixture(root: Path, message: str) -> None:
    git_fixture(
        root,
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "user.name=AC-09 fixture",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "--allow-empty",
        "-qm",
        message,
    )


def make_manifest(
    root: Path,
    *,
    mode: OracleMode,
    account_id: str = "fixture-account",
    strategy_id: str = "fixture-strategy",
    expired: bool = False,
) -> tuple[dict[str, str], PromotionContext, PromotionManifest]:
    now = datetime.now(UTC)
    prefix = MODE_ENV_PREFIX[mode]
    env = {"ORACLE_MODE": mode.value} | {
        prefix + key: value
        for key, value in {
            "API_KEY": "synthetic fixture",
            "BROKER_TOKEN": "synthetic fixture",
            "ACCOUNT_ID": account_id,
            "BROKER": DISPOSABLE_BROKER,
            "STRATEGY_ID": strategy_id,
            "DATASET_PATHS": '["fixtures/data.txt"]',
            "POLICY_PATH": "fixtures/policy.txt",
            "INSTRUMENTS": '["SPY", "QQQ"]',
            "EXPOSURE_LIMITS": '{"max_order_quantity":"5.000","max_loss":"100"}',
            "TIME_WINDOW": json.dumps(
                {
                    "starts_at": (now - timedelta(days=2)).isoformat(),
                    "ends_at": (now + timedelta(days=-1 if expired else 1)).isoformat(),
                }
            ),
        }.items()
    }
    runtime = measure_runtime(root, mode, env)
    manifest = PromotionManifest.model_validate(
        {
            **runtime.model_dump(mode="json"),
            "approved_by": "synthetic independent reviewer",
            "approved_at": now - timedelta(days=2),
            "evidence_artifacts": {"AC-09": "1" * 64, "AC-08": "2" * 64},
            "rollback_plan": {
                "block_new_challenger_intents": True,
                "drain_without_resubmission": True,
                "require_zero_unresolved_orders": True,
                "require_clean_paper_ledger": True,
                "require_authorized_champion": True,
                "on_dirty": "PAUSED",
            },
        }
    )
    return env, runtime, manifest


def approval(manifest: PromotionManifest, **overrides: Any) -> PromotionApproval:
    # Models a review separate from subsequent runtime or proposal tampering.
    return PromotionApproval.model_validate(
        {
            "status": "APPROVED",
            "manifest_sha256": manifest.manifest_digest,
            "approved_by": manifest.approved_by,
            "approved_at": manifest.approved_at,
            **overrides,
        }
    )
