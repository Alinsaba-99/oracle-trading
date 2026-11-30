"""Operational trading modes must never resolve to ephemeral financial storage."""

from __future__ import annotations

import pytest

from core.config.storage import enforce_operational_storage
from core.domain.mode import OracleMode


@pytest.mark.parametrize(
    "mode", [OracleMode.PAPER, OracleMode.SHADOW, OracleMode.EVALUATION, OracleMode.FUNDED]
)
def test_operational_mode_rejects_memory_backend(mode: OracleMode) -> None:
    with pytest.raises(RuntimeError, match="requires PostgreSQL"):
        enforce_operational_storage("memory", mode=mode)


@pytest.mark.parametrize(
    "mode", [OracleMode.PAPER, OracleMode.SHADOW, OracleMode.EVALUATION, OracleMode.FUNDED]
)
def test_operational_mode_rejects_postgres_without_dsn(mode: OracleMode) -> None:
    with pytest.raises(RuntimeError, match="requires a PostgreSQL DSN"):
        enforce_operational_storage("postgres", mode=mode, dsn=None)


@pytest.mark.parametrize("mode", [OracleMode.RESEARCH, OracleMode.REPLAY])
def test_research_and_replay_can_use_memory(mode: OracleMode) -> None:
    enforce_operational_storage("memory", mode=mode)


def test_operational_mode_accepts_explicit_postgres_dsn() -> None:
    enforce_operational_storage(
        "postgres", mode=OracleMode.PAPER, dsn="postgresql://localhost/oracle"
    )
