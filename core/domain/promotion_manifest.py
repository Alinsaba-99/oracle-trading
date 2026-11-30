"""Deterministic promotion evidence. Evidence is never itself authorization."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from core.domain.mode import OracleMode

type Sha256 = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
type GitCommit = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}$")]
type Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DatasetPin(_Frozen):
    dataset: Name
    sha256: Sha256


class RiskLimit(_Frozen):
    name: Name
    value: Decimal = Field(gt=0, max_digits=32, decimal_places=16, allow_inf_nan=False)

    @field_validator("value")
    @classmethod
    def canonical_value(cls, value: Decimal) -> Decimal:
        # Fixed-point text and no ambient decimal context or rounding.
        text = format(value, "f")
        return Decimal(text.rstrip("0").rstrip(".") if "." in text else text)


class EvidenceArtifact(_Frozen):
    criterion: Annotated[str, StringConstraints(pattern=r"^AC-0[1-9]$")]
    sha256: Sha256


class PromotionContext(_Frozen):
    """Independently observed runtime fingerprints and actual account settings."""

    git_commit: GitCommit
    uv_lock_sha256: Sha256
    dataset_pins: tuple[DatasetPin, ...] = Field(min_length=1)
    policy_version_sha256: Sha256
    mode: OracleMode
    account_id: Name
    instruments: tuple[Name, ...] = Field(min_length=1)
    risk_limits: tuple[RiskLimit, ...] = Field(min_length=1)

    @field_validator("dataset_pins")
    @classmethod
    def ordered_pins(cls, items: tuple[DatasetPin, ...]) -> tuple[DatasetPin, ...]:
        if len({pin.dataset for pin in items}) != len(items):
            raise ValueError("Dataset pins must be unique by dataset")
        return tuple(sorted(items, key=lambda pin: pin.dataset))

    @field_validator("instruments")
    @classmethod
    def ordered_instruments(cls, items: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(items)) != len(items):
            raise ValueError("Instruments must be unique")
        return tuple(sorted(items))

    @field_validator("risk_limits")
    @classmethod
    def ordered_limits(cls, items: tuple[RiskLimit, ...]) -> tuple[RiskLimit, ...]:
        if len({limit.name for limit in items}) != len(items):
            raise ValueError("Risk limits must be unique by name")
        return tuple(sorted(items, key=lambda limit: limit.name))


class _ApprovalFields(_Frozen):
    approved_by: Name
    approved_at: AwareDatetime

    @field_validator("approved_at")
    @classmethod
    def canonical_utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class PromotionManifest(PromotionContext, _ApprovalFields):
    """Canonical proposal; `approved_by` is a claim until a trusted record matches."""

    evidence_artifacts: tuple[EvidenceArtifact, ...] = Field(min_length=1)

    @field_validator("evidence_artifacts")
    @classmethod
    def ordered_evidence(cls, items: tuple[EvidenceArtifact, ...]) -> tuple[EvidenceArtifact, ...]:
        if len({(item.criterion, item.sha256) for item in items}) != len(items):
            raise ValueError("Evidence artifacts must be unique")
        return tuple(sorted(items, key=lambda item: (item.criterion, item.sha256)))

    def compute_digest(self) -> str:
        payload = {"schema": "oracle.promotion.v1", "manifest": self.model_dump(mode="json")}
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def matches(self, observed: PromotionContext) -> bool:
        claims = self.model_dump(include=set(PromotionContext.model_fields))
        return claims == observed.model_dump()


class PromotionApproval(_ApprovalFields):
    """A record supplied independently by a trusted reviewer/approval store.

    Never populate this from the requested manifest, or allow callers to designate
    arbitrary user input as a trusted store. No such store is wired in this release.
    """

    status: Literal["APPROVED", "REJECTED"]
    manifest_sha256: Sha256

    def approves(self, manifest: PromotionManifest) -> bool:
        return (
            self.status == "APPROVED"
            and self.approved_by == manifest.approved_by
            and self.approved_at == manifest.approved_at
            and self.approved_at <= datetime.now(UTC)
            and self.manifest_sha256 == manifest.compute_digest()
        )
