"""Apply the canonical PostgreSQL schema and checksum-versioned migrations."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
from pathlib import Path

import asyncpg

from core.config.storage import PostgresDsn, find_dsn
from core.paper_execution_repository import PROMOTION_MIGRATION, PROMOTION_SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[1]
BASE_SCHEMA = ROOT / "db" / "schema.sql"
MIGRATIONS = ROOT / "db" / "migrations"


class MigrationError(RuntimeError):
    """An actionable migration error that contains no connection details."""


def _steps() -> dict[int, Path]:
    paths = {1: BASE_SCHEMA}
    for path in sorted(MIGRATIONS.glob("*.sql")):
        number, _, _ = path.name.partition("_")
        if not number.isdecimal() or int(number) != max(paths) + 1:
            raise MigrationError("Migration filenames must be consecutively numbered")
        paths[int(number)] = path
    if paths.get(PROMOTION_SCHEMA_VERSION) != MIGRATIONS / PROMOTION_MIGRATION:
        raise MigrationError("The AC-09 additive rollout migration is required")
    return paths


async def _version_rows(conn: asyncpg.Connection) -> dict[int, asyncpg.Record]:
    return {
        row["version"]: row
        for row in await conn.fetch("SELECT version, filename, checksum FROM schema_migrations")
    }


async def _apply_steps(
    conn: asyncpg.Connection,
    steps: dict[int, Path],
    applied: dict[int, asyncpg.Record],
    result: list[str],
) -> None:
    for version, path in steps.items():
        contents = path.read_bytes()
        checksum = hashlib.sha256(contents).hexdigest()
        existing = applied.get(version)
        if existing is not None:
            if (existing["filename"], existing["checksum"]) != (path.name, checksum):
                raise MigrationError(f"Applied migration {version} differs from source")
            result.append(f"{version}:{path.name}:verified")
            continue
        if version != 1:
            await conn.execute(contents.decode("utf-8"))
        await conn.execute(
            "INSERT INTO schema_migrations(version,filename,checksum) VALUES($1,$2,$3)",
            version,
            path.name,
            checksum,
        )
        result.append(f"{version}:{path.name}:applied")


async def _bootstrap(conn: asyncpg.Connection) -> bool:
    history = await conn.fetchval("SELECT to_regclass('schema_migrations') IS NOT NULL")
    if history:
        return False
    if await conn.fetchval("SELECT to_regclass('accounts') IS NOT NULL"):
        raise MigrationError("Existing accounts have no canonical migration history")
    await conn.execute(BASE_SCHEMA.read_text(encoding="utf-8"))
    return True


async def migrate(dsn: str, *, check_only: bool = False) -> list[str]:
    """Verify or apply the schema; migrations are locked and transactionally atomic."""
    steps = _steps()
    conn = await asyncpg.connect(dsn=dsn, timeout=5, command_timeout=30)
    result: list[str] = []
    try:
        if check_only:
            async with conn.transaction(readonly=True):
                history = await conn.fetchval("SELECT to_regclass('schema_migrations') IS NOT NULL")
                if not history:
                    raise MigrationError("Migration history is missing")
                applied = await _version_rows(conn)
                if set(applied) != set(steps):
                    raise MigrationError("Required schema migrations are not all applied")
                await _apply_steps(conn, steps, applied, result)
            return result

        await conn.execute("SELECT pg_advisory_lock(1655464214, 1)")
        try:
            async with conn.transaction():
                initialized_here = await _bootstrap(conn)
                applied = await _version_rows(conn)
                if not applied and not initialized_here:
                    raise MigrationError(
                        "Existing unversioned schema requires reviewed, explicit version stamping"
                    )
                if set(applied) != set(range(1, len(applied) + 1)):
                    raise MigrationError("Migration history contains gaps")
                if set(applied) - set(steps):
                    raise MigrationError("Database contains unsupported future migrations")
                await _apply_steps(conn, steps, applied, result)
        finally:
            await conn.execute("SELECT pg_advisory_unlock(1655464214, 1)")
        return result
    finally:
        await conn.close()


async def _main() -> int:
    parser = argparse.ArgumentParser(description="Migrate Oracle's PostgreSQL schema")
    parser.add_argument("--check", action="store_true", help="Verify versions without DDL")
    args = parser.parse_args()
    dsn = find_dsn(PostgresDsn.PAPER_WRITER)
    if not dsn:
        print(f"Set {PostgresDsn.PAPER_WRITER} to a migration identity in this process.")
        return 2
    try:
        result = await migrate(dsn, check_only=args.check)
    except MigrationError as exc:
        print(f"Migration refused: {exc}")
        return 1
    except (asyncpg.PostgresError, OSError, ValueError) as exc:
        print(f"Migration failed ({type(exc).__name__}).")
        return 1
    print("\n".join(result))
    return 0


def main() -> None:
    raise SystemExit(asyncio.run(_main()))


if __name__ == "__main__":
    main()
