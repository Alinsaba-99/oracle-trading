"""Promotion is independently measured and remains hard-disabled."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from apps.cli.main import main
from core.domain.guard import (
    MODE_MISMATCH,
    PROMOTION_DISABLED,
    PROMOTION_MANIFEST_REQUIRED,
    PROMOTION_MISMATCH,
    PROMOTION_UNAPPROVED,
    ModeGuardError,
    guard,
)
from core.domain.mode import OracleMode
from core.domain.promotion_manifest import PromotionManifest
from tests.fixtures.promotion import approval, fixture_checkout, make_manifest


def test_manifest_is_deeply_frozen_and_canonical(tmp_path: Path) -> None:
    fixture_checkout(tmp_path)
    _, _, manifest = make_manifest(tmp_path, mode=OracleMode.SHADOW)
    payload = manifest.model_dump(mode="json")
    alternate = dict(reversed(list(payload.items())))
    for key in ("dataset_pins", "exposure_limits", "evidence_artifacts"):
        alternate[key] = dict(reversed(list(payload[key].items())))
    alternate["instruments"] = list(reversed(payload["instruments"]))
    alternate["exposure_limits"]["max_order_quantity"] = "5.00"
    again = PromotionManifest.model_validate_json(json.dumps(alternate))
    assert again == manifest and again.manifest_digest == manifest.compute_digest()
    with pytest.raises(TypeError):
        manifest.dataset_pins["fixtures/data.txt"] = "0" * 64
    with pytest.raises(TypeError):
        manifest.evidence_artifacts["AC-09"] = "0" * 64
    with pytest.raises(ValidationError, match="frozen"):
        manifest.mode = OracleMode.FUNDED
    with pytest.raises(ValidationError, match="extra_forbidden"):
        PromotionManifest.model_validate({**payload, "approved": True})
    with pytest.raises(ValidationError, match="canonical content"):
        PromotionManifest.model_validate({**payload, "account_id": "other"})
    with pytest.raises(ValidationError):
        PromotionManifest.model_validate(
            {**payload, "rollback_plan": {**payload["rollback_plan"], "on_dirty": "RESUME"}}
        )


@pytest.mark.parametrize("mode", [OracleMode.SHADOW, OracleMode.EVALUATION, OracleMode.FUNDED])
def test_valid_manifest_and_independent_approval_do_not_enable_trading(
    mode: OracleMode, tmp_path: Path
) -> None:
    fixture_checkout(tmp_path)
    env, _, manifest = make_manifest(tmp_path, mode=mode)
    for code, extra in (
        (PROMOTION_MANIFEST_REQUIRED, {}),
        (PROMOTION_UNAPPROVED, {"manifest": manifest}),
        (
            PROMOTION_UNAPPROVED,
            {"manifest": manifest, "approval": approval(manifest, status="REJECTED")},
        ),
        (
            PROMOTION_UNAPPROVED,
            {"manifest": manifest, "approval": approval(manifest, manifest_sha256="0" * 64)},
        ),
        (PROMOTION_DISABLED, {"manifest": manifest, "approval": approval(manifest)}),
    ):
        with pytest.raises(ModeGuardError) as caught:
            guard(mode, env=env, runtime_root=tmp_path, **extra)
        assert caught.value.args[-1] == code


@pytest.mark.parametrize(
    "key,value",
    [
        ("BROKER", "other"),
        ("EXPOSURE_LIMITS", '{"max_order_quantity":"6"}'),
        ("STRATEGY_ID", "other"),
        ("INSTRUMENTS", '["NVDA"]'),
        ("TIME_WINDOW", '{"starts_at":"2025-10-03T12:00:00Z","ends_at":"2099-10-03T12:00:00Z"}'),
        ("DATASET_PATHS", '[".env"]'),
    ],
)
def test_runtime_settings_are_not_manifest_claims(tmp_path: Path, key: str, value: str) -> None:
    fixture_checkout(tmp_path)
    env, _, manifest = make_manifest(tmp_path, mode=OracleMode.SHADOW)
    env[f"ORACLE_SHADOW_{key}"] = value
    with pytest.raises(ModeGuardError) as caught:
        guard(
            OracleMode.SHADOW,
            env=env,
            runtime_root=tmp_path,
            manifest=manifest,
            approval=approval(manifest),
        )
    assert caught.value.args[-1] == PROMOTION_MISMATCH


def test_future_approval_and_unrecognized_live_are_rejected(tmp_path: Path) -> None:
    fixture_checkout(tmp_path)
    _, _, manifest = make_manifest(tmp_path, mode=OracleMode.SHADOW)
    future = PromotionManifest.model_validate(
        {
            **manifest.model_dump(exclude={"manifest_digest"}),
            "approved_at": datetime.now(UTC) + timedelta(days=1),
        }
    )
    assert not approval(future).approves(future)
    with pytest.raises(ModeGuardError) as caught:
        guard(OracleMode.RESEARCH, env={"ORACLE_MODE": "LIVE"})
    assert caught.value.args[-1] == MODE_MISMATCH


def test_cli_verifies_seal_but_never_authorizes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fixture_checkout(tmp_path)
    _, _, manifest = make_manifest(tmp_path, mode=OracleMode.PAPER)
    path = tmp_path / "manifest.json"
    path.write_text(manifest.model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("ORACLE_MODE", "research")
    monkeypatch.setattr("sys.argv", ["oracle", "manifest", "verify", "--manifest", str(path)])
    with pytest.raises(SystemExit) as done:
        main()
    assert done.value.code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["canonical_integrity"] is True
    assert result["authorization"] == "NOT_CHECKED__NO_STARTUP_PERMISSION"
    payload = manifest.model_dump(mode="json")
    path.write_text(json.dumps({**payload, "git_commit": "0" * 40}), encoding="utf-8")
    with pytest.raises(SystemExit) as rejected:
        main()
    assert rejected.value.code == 1
    path.write_text('{"account_id":"duplicate",' + manifest.model_dump_json()[1:], encoding="utf-8")
    with pytest.raises(SystemExit) as duplicate:
        main()
    assert duplicate.value.code == 1
