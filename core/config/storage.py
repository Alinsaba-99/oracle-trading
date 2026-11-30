"""Purpose-specific PostgreSQL configuration and storage safety policy.

Research and replay may use ephemeral stores. Operational financial state must
never silently fall back to memory because that would lose or fork state on restart.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from enum import StrEnum

from core.domain.mode import OracleMode


class PostgresDsn(StrEnum):
    """Environment variable for each independent database identity."""

    PAPER_WRITER = "ORACLE_PAPER_POSTGRES_DSN"
    PAPER_READER = "ORACLE_PAPER_READ_DSN"
    INTEL_SHADOW = "ORACLE_INTEL_SHADOW_DSN"


OPERATIONAL_MODES = frozenset(
    {OracleMode.PAPER, OracleMode.SHADOW, OracleMode.EVALUATION, OracleMode.FUNDED}
)


def find_dsn(purpose: PostgresDsn, *, env: Mapping[str, str] | None = None) -> str | None:
    """Return this purpose's nonblank DSN, without cross-role or file fallback."""
    source = os.environ if env is None else env
    return source.get(purpose.value, "").strip() or None


def enforce_operational_storage(
    storage: str, *, mode: OracleMode | None = None, dsn: str | None = None
) -> None:
    """Fail closed if an operational mode requests ephemeral financial state."""
    if mode is None:
        from core.domain.guard import current_mode

        mode = current_mode()
    if mode not in OPERATIONAL_MODES:
        return
    if storage != "postgres":
        raise RuntimeError(
            f"Mode {mode.value!r} requires PostgreSQL for OMS and ledger state; "
            f"storage={storage!r} is not allowed."
        )
    if not dsn:
        raise RuntimeError(
            f"Mode {mode.value!r} requires a PostgreSQL DSN; refusing to start "
            "with an in-memory financial-state fallback."
        )


__all__ = ["OPERATIONAL_MODES", "PostgresDsn", "enforce_operational_storage", "find_dsn"]
