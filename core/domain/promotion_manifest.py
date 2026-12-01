"""Canonical promotion evidence and independent, read-only runtime measurement."""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_serializer,
    field_validator,
    model_validator,
)

from core.domain.mode import MODE_ENV_PREFIX, OracleMode

type Sha256 = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
type GitObject = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}$")]
type Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
type Criterion = Annotated[str, StringConstraints(pattern=r"^AC-0[1-9]$")]
type Exposure = Annotated[
    Decimal, Field(gt=0, max_digits=32, decimal_places=16, allow_inf_nan=False)
]

DISPOSABLE_BROKER = "disposable-pending-simulator"


def canonical_sha256(payload: object) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def tree_lock_digest(tree: str, lock: str) -> str:
    """This slice binds an executable source tree + lock, not a wheel/image."""
    return canonical_sha256(
        {"kind": "oracle.tree+lock.v1", "git_tree": tree, "uv_lock_sha256": lock}
    )


def unique_json(text: str) -> object:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    return json.loads(text, object_pairs_hook=unique)


def _relative_pin(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if (
        not path.parts
        or path.is_absolute()
        or path.as_posix() != name
        or "\\" in name
        or any(part == ".." or part.lower().startswith((".env", ".git")) for part in path.parts)
    ):
        raise ValueError("Runtime pins must be canonical repository-relative paths")
    return path


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class TimeWindow(_Frozen):
    starts_at: AwareDatetime
    ends_at: AwareDatetime

    @field_validator("starts_at", "ends_at")
    @classmethod
    def canonical_utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.starts_at >= self.ends_at:
            raise ValueError("Promotion window must have positive duration")
        return self

    def contains(self, moment: datetime) -> bool:
        return self.starts_at <= moment < self.ends_at


class RollbackPlan(_Frozen):
    """Non-negotiable minimum criteria; no per-manifest safety override."""

    block_new_challenger_intents: Literal[True]
    drain_without_resubmission: Literal[True]
    require_zero_unresolved_orders: Literal[True]
    require_clean_paper_ledger: Literal[True]
    require_authorized_champion: Literal[True]
    on_dirty: Literal["PAUSED"]


class PromotionContext(_Frozen):
    """Measured checkout/data fingerprints and effective runtime configuration."""

    git_commit: GitObject
    git_tree: GitObject
    uv_lock_sha256: Sha256
    artifact_digest: Sha256
    dataset_pins: Mapping[Name, Sha256] = Field(min_length=1)
    policy_version_sha256: Sha256
    mode: OracleMode
    account_id: Name
    broker: Name
    instruments: tuple[Name, ...] = Field(min_length=1)
    exposure_limits: Mapping[Name, Exposure] = Field(min_length=1)
    time_window: TimeWindow
    strategy_id: Name

    @field_validator("dataset_pins")
    @classmethod
    def freeze_pins(cls, pins: Mapping[str, str]) -> Mapping[str, str]:
        for name in pins:
            _relative_pin(name)
        return MappingProxyType(dict(pins))

    @field_validator("instruments")
    @classmethod
    def ordered_instruments(cls, items: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(items)) != len(items):
            raise ValueError("Instruments must be unique")
        return tuple(sorted(items))

    @field_validator("exposure_limits")
    @classmethod
    def freeze_limits(cls, items: Mapping[str, Decimal]) -> Mapping[str, Decimal]:
        def canonical(value: Decimal) -> Decimal:
            text = format(value, "f")
            return Decimal(text.rstrip("0").rstrip(".") if "." in text else text)

        return MappingProxyType({key: canonical(value) for key, value in items.items()})

    @field_serializer("dataset_pins")
    def serialize_pins(self, pins: Mapping[str, str]) -> dict[str, str]:
        return dict(pins)

    @field_serializer("exposure_limits")
    def serialize_limits(self, limits: Mapping[str, Decimal]) -> dict[str, Decimal]:
        return dict(limits)


class _ApprovalFields(_Frozen):
    approved_by: Name
    approved_at: AwareDatetime

    @field_validator("approved_at")
    @classmethod
    def canonical_utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class PromotionManifest(PromotionContext, _ApprovalFields):
    """A self-hash detects mutation, but only independent approval authorizes."""

    evidence_artifacts: Mapping[Criterion, Sha256] = Field(min_length=1)
    rollback_plan: RollbackPlan
    manifest_digest: Sha256 = ""  # Filled on creation, checked if supplied.

    @field_validator("evidence_artifacts")
    @classmethod
    def freeze_evidence(cls, items: Mapping[str, str]) -> Mapping[str, str]:
        return MappingProxyType(dict(items))

    @field_serializer("evidence_artifacts")
    def serialize_evidence(self, items: Mapping[str, str]) -> dict[str, str]:
        return dict(items)

    @model_validator(mode="after")
    def seal(self) -> Self:
        digest = self.compute_digest()
        if "manifest_digest" in self.model_fields_set and self.manifest_digest != digest:
            raise ValueError("Manifest digest does not match its canonical content")
        object.__setattr__(self, "manifest_digest", digest)
        return self

    def compute_digest(self) -> str:
        return canonical_sha256(
            {
                "schema": "oracle.promotion.v2",
                "manifest": self.model_dump(mode="json", exclude={"manifest_digest"}),
            }
        )

    def matches(self, observed: PromotionContext) -> bool:
        return self.model_dump(mode="json", include=set(PromotionContext.model_fields)) == (
            observed.model_dump(mode="json")
        )

    @classmethod
    def read(cls, path: Path) -> PromotionManifest:
        # A verification document must carry its original seal. No config/.env discovery.
        if path.suffix != ".json" or not path.is_file() or path.is_symlink():
            raise ValueError("Expected a regular manifest JSON file")
        raw = unique_json(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or "manifest_digest" not in raw:
            raise ValueError("Manifest JSON is missing its digest")
        return cls.model_validate(raw)


class PromotionApproval(_ApprovalFields):
    """Independent review record; no production approval store is wired."""

    status: Literal["APPROVED", "REJECTED"]
    manifest_sha256: Sha256

    def approves(self, manifest: PromotionManifest, *, at: datetime | None = None) -> bool:
        return (
            self.status == "APPROVED"
            and self.approved_by == manifest.approved_by
            and self.approved_at == manifest.approved_at
            and self.approved_at <= (at if at is not None else datetime.now(UTC))
            and self.manifest_sha256 == manifest.manifest_digest == manifest.compute_digest()
        )


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
        env={
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_OPTIONAL_LOCKS": "0",
        },
    ).stdout.rstrip("\n")


def _measure_file(root: Path, name: str) -> str:
    path = root / _relative_pin(name)
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("Runtime pins must refer to non-symlink files")
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def measure_runtime(root: Path, mode: OracleMode, env: Mapping[str, str]) -> PromotionContext:
    """Observe actual files and mode-scoped configuration, never manifest claims."""
    root = root.resolve(strict=True)
    if _git(root, "rev-parse", "--show-toplevel") != str(root) or _git(
        root, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"
    ):
        raise ValueError("Promotion requires a clean runtime checkout")
    commit = _git(root, "rev-parse", "--verify", "HEAD^{commit}")
    tree = _git(root, "rev-parse", "--verify", f"{commit}^{{tree}}")
    lock = _measure_file(root, "uv.lock")
    if _git(root, "cat-file", "-t", f"{commit}:uv.lock") != "blob" or any(
        entry and not entry.startswith("H ")
        for entry in _git(root, "ls-files", "-v", "-z").split("\0")
    ):
        raise ValueError("Runtime requires a tracked lockfile and a complete checkout")
    prefix = MODE_ENV_PREFIX[mode]
    paths = unique_json(env[prefix + "DATASET_PATHS"])
    if (
        not isinstance(paths, list)
        or not all(isinstance(name, str) for name in paths)
        or len(set(paths)) != len(paths)
    ):
        raise ValueError("Dataset paths must be a set of unique relative names")
    return PromotionContext.model_validate(
        {
            "git_commit": commit,
            "git_tree": tree,
            "uv_lock_sha256": lock,
            "artifact_digest": tree_lock_digest(tree, lock),
            "dataset_pins": {name: _measure_file(root, name) for name in paths},
            "policy_version_sha256": _measure_file(root, env[prefix + "POLICY_PATH"]),
            "mode": mode,
            "account_id": env[prefix + "ACCOUNT_ID"],
            "broker": env[prefix + "BROKER"],
            "instruments": unique_json(env[prefix + "INSTRUMENTS"]),
            "exposure_limits": unique_json(env[prefix + "EXPOSURE_LIMITS"]),
            "time_window": unique_json(env[prefix + "TIME_WINDOW"]),
            "strategy_id": env[prefix + "STRATEGY_ID"],
        }
    )
