"""Promotion is independently checked and remains hard-disabled."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from core.domain.guard import (
    MODE_MISMATCH,
    PROMOTION_DISABLED,
    PROMOTION_MANIFEST_REQUIRED,
    PROMOTION_MISMATCH,
    PROMOTION_UNAPPROVED,
    ModeGuardError,
    guard,
)
from core.domain.mode import OracleMode, mode_env_var
from core.domain.promotion_manifest import PromotionApproval, PromotionContext, PromotionManifest


def _document(mode: OracleMode = OracleMode.SHADOW) -> dict[str, Any]:
    return {
        "git_commit": "a" * 40,
        "uv_lock_sha256": "b" * 64,
        "dataset_pins": [
            {"dataset": "Z", "sha256": "c" * 64},
            {"dataset": "A", "sha256": "d" * 64},
        ],
        "policy_version_sha256": "e" * 64,
        "mode": mode,
        "account_id": "account-fixture",
        "instruments": ["SPY", "QQQ"],
        "risk_limits": [{"name": "size", "value": "2.00"}, {"name": "max_loss", "value": "3"}],
        "approved_by": "independent fixture reviewer",
        "approved_at": "2025-10-03T12:00:00Z",
        "evidence_artifacts": [
            {"criterion": "AC-08", "sha256": "f" * 64},
            {"criterion": "AC-01", "sha256": "0" * 64},
        ],
    }


def _approval(manifest: PromotionManifest, **overrides: Any) -> PromotionApproval:
    return PromotionApproval.model_validate(
        {
            "status": "APPROVED",
            "manifest_sha256": manifest.compute_digest(),
            "approved_by": manifest.approved_by,
            "approved_at": manifest.approved_at,
            **overrides,
        }
    )


def test_manifest_is_deeply_frozen_and_canonical() -> None:
    payload = _document()
    manifest = PromotionManifest.model_validate(payload)
    alternate = dict(reversed(list(payload.items())))
    for key in ("dataset_pins", "instruments", "risk_limits", "evidence_artifacts"):
        alternate[key] = list(reversed(payload[key]))
    alternate["risk_limits"][1] = {"value": "2.0", "name": "size"}
    alternate["approved_at"] = "2025-10-03T07:00:00-05:00"
    again = PromotionManifest.model_validate_json(json.dumps(alternate))
    assert again == manifest and again.compute_digest() == manifest.compute_digest()
    assert len(manifest.compute_digest()) == 64
    assert (
        len(
            {
                manifest.compute_digest(),
                manifest.model_copy(update={"account_id": "other"}).compute_digest(),
            }
        )
        == 2
    )
    with pytest.raises(ValidationError, match="frozen"):
        manifest.dataset_pins[0].sha256 = "0" * 64
    with pytest.raises(ValidationError, match="frozen"):
        manifest.mode = OracleMode.FUNDED
    with pytest.raises(ValidationError, match="extra_forbidden"):
        PromotionManifest.model_validate({**payload, "approved": True})


@pytest.mark.parametrize("mode", [OracleMode.SHADOW, OracleMode.EVALUATION, OracleMode.FUNDED])
def test_valid_manifest_and_independent_approval_do_not_enable_trading(mode: OracleMode) -> None:
    payload = _document(mode)
    manifest = PromotionManifest.model_validate(payload)
    observed = PromotionContext.model_validate(
        {key: payload[key] for key in PromotionContext.model_fields}
    )
    env = {
        "ORACLE_MODE": mode.value,
        mode_env_var(mode, "ACCOUNT_ID"): "account-fixture",
        mode_env_var(mode, "API_KEY"): "fixture",
        mode_env_var(mode, "BROKER_TOKEN"): "fixture",
    }
    for code, extra in (
        (PROMOTION_MANIFEST_REQUIRED, {}),
        (
            PROMOTION_UNAPPROVED,
            {"manifest": manifest, "observed": observed},
        ),  # self-hash isn't approval
        (
            PROMOTION_UNAPPROVED,
            {"manifest": manifest, "approval": _approval(manifest, status="REJECTED")},
        ),
        (
            PROMOTION_UNAPPROVED,
            {"manifest": manifest, "approval": _approval(manifest, manifest_sha256="0" * 64)},
        ),
        (PROMOTION_MISMATCH, {"manifest": manifest, "approval": _approval(manifest)}),
        (
            PROMOTION_DISABLED,
            {"manifest": manifest, "approval": _approval(manifest), "observed": observed},
        ),
    ):
        with pytest.raises(ModeGuardError) as caught:
            guard(mode, env=env, **extra)
        assert caught.value.args[-1] == code


@pytest.mark.parametrize(
    "field,value",
    [
        ("git_commit", "0" * 40),
        ("policy_version_sha256", "0" * 64),
        ("uv_lock_sha256", "0" * 64),
        ("dataset_pins", [{"dataset": "Z", "sha256": "0" * 64}]),
        ("mode", OracleMode.EVALUATION),
        ("risk_limits", [{"name": "size", "value": "5"}]),
        ("instruments", ["NVDA"]),
        ("account_id", "other-account"),
    ],
)
def test_mismatch_is_fail_closed(field: str, value: object) -> None:
    payload = _document()
    manifest = PromotionManifest.model_validate(payload)
    observed = PromotionContext.model_validate(
        {**{key: payload[key] for key in PromotionContext.model_fields}, field: value}
    )
    with pytest.raises(ModeGuardError) as caught:
        guard(
            OracleMode.SHADOW,
            env={"ORACLE_MODE": "shadow", "ORACLE_SHADOW_ACCOUNT_ID": "account-fixture"},
            manifest=manifest,
            observed=observed,
            approval=_approval(manifest),
        )
    assert caught.value.args[-1] == PROMOTION_MISMATCH


def test_future_approval_and_unrecognized_live_are_rejected() -> None:
    m = PromotionManifest.model_validate(
        {**_document(), "approved_at": datetime.now(UTC) + timedelta(days=1)}
    )
    assert not _approval(m).approves(m)
    with pytest.raises(ModeGuardError) as caught:
        guard(OracleMode.RESEARCH, env={"ORACLE_MODE": "LIVE"})
    assert caught.value.args[-1] == MODE_MISMATCH
