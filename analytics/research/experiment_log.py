"""Typed research context projection (including imported historical experiments)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from analytics.research.registry import DEFAULT_REGISTRY, ResearchArtifactRegistry
from core.domain.experiment import ExperimentContext


class ExperimentRegistry:
    def __init__(self, db_path: str | Path = DEFAULT_REGISTRY) -> None:
        self._registry = ResearchArtifactRegistry(db_path)

    def register(self, ctx: ExperimentContext) -> None:
        self._registry.append_record(
            "experiment",
            ctx.experiment_id,
            parent_id=ctx.parent_experiment_id,
            recorded_at=ctx.timestamp.isoformat(),
            payload=ctx.model_dump(mode="json"),
        )

    def list_contexts(self) -> list[ExperimentContext]:
        return [
            ExperimentContext.model_validate_json(row.payload_json)
            for row in self._registry.records("experiment")
        ]

    def get(self, experiment_id: str) -> ExperimentContext | None:
        rows = self._registry.records("experiment", record_id=experiment_id)
        return ExperimentContext.model_validate_json(rows[0].payload_json) if rows else None

    async def async_register(self, ctx: ExperimentContext) -> None:
        await asyncio.to_thread(self.register, ctx)

    async def async_list(self) -> list[ExperimentContext]:
        return await asyncio.to_thread(self.list_contexts)

    async def async_get(self, experiment_id: str) -> ExperimentContext | None:
        return await asyncio.to_thread(self.get, experiment_id)
