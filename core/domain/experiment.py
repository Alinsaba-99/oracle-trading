"""Experiment identity and reproducibility context; persistence lives in research."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from core.domain.enums import ExperimentStatus, ExperimentType


class Experiment(BaseModel):
    experiment_id: str
    type: ExperimentType
    parent_experiment_id: str | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    git_commit: str = ""
    status: ExperimentStatus = ExperimentStatus.running
    dataset_version: str = ""
    feature_version: str = ""
    genome_hash: str | None = None
    config_hash: str = ""
    random_seed: int = 42
    metrics: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[str] = Field(default_factory=list)
    duration_seconds: float | None = None
    error: str | None = None


class ExperimentContext(BaseModel):
    """Immutable experiment context captured at creation time.
    Used for reproducibility (ADR-007); a context alone is not qualified evidence.
    """

    experiment_id: str = Field(default_factory=lambda: str(uuid4()))
    parent_experiment_id: str | None = None
    git_commit: str = ""
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    random_seed: int = 42
    tags: dict[str, str] = Field(default_factory=dict)
