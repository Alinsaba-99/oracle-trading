"""Storage policy for financial state.

Research and replay may use ephemeral in-memory stores. Operational modes must
use PostgreSQL; they must never silently fall back to memory because that would
lose or fork account/order state on restart.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from core.domain.mode import OracleMode

#: Env vars that carry a PostgreSQL DSN, in priority order.
DSN_ENV_VARS: tuple[str, ...] = ("DATABASE_URL", "ORACLE_POSTGRES__DSN")
OPERATIONAL_MODES = frozenset(
    {OracleMode.PAPER, OracleMode.SHADOW, OracleMode.EVALUATION, OracleMode.FUNDED}
)


def _read_env_file(path: Path) -> dict[str, str]:
    """Minimal KEY=VALUE parse of a dotenv file (no interpolation)."""
    values: dict[str, str] = {}
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip("'\"")
    except OSError:
        pass
    return values


def find_dsn(
    env: Mapping[str, str] | None = None, env_file: str | Path | None = ".env"
) -> str | None:
    """Return the first configured DSN, or None if none is configured.

    Checks process environment before dotenv. Passing an explicit mapping skips
    dotenv lookup so tests and callers can remain hermetic.
    """
    source = env if env is not None else os.environ
    for key in DSN_ENV_VARS:
        value = source.get(key, "").strip()
        if value:
            return value
    if env is None and env_file is not None:
        dotenv = _read_env_file(Path(env_file))
        for key in DSN_ENV_VARS:
            value = dotenv.get(key, "").strip()
            if value:
                return value
    return None


def resolve_storage_default(
    explicit: str | None, env: Mapping[str, str] | None = None
) -> tuple[str, str | None]:
    """Resolve a development/test storage choice, preferring PostgreSQL with a DSN."""
    if explicit is not None:
        if explicit == "postgres":
            return "postgres", find_dsn(env)
        return explicit, None
    dsn = find_dsn(env)
    if dsn is not None:
        return "postgres", dsn
    return "memory", None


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


__all__ = [
    "DSN_ENV_VARS",
    "OPERATIONAL_MODES",
    "enforce_operational_storage",
    "find_dsn",
    "resolve_storage_default",
]
