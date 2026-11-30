"""PostgreSQL identities resolve independently from process configuration."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.config.storage import PostgresDsn, find_dsn


@pytest.mark.parametrize("purpose", list(PostgresDsn))
def test_uses_only_the_requested_identity(purpose: PostgresDsn) -> None:
    env = {
        "ORACLE_PAPER_POSTGRES_DSN": " postgresql://writer.invalid/paper  ",
        "ORACLE_PAPER_READ_DSN": " postgresql://reader.invalid/paper  ",
        "ORACLE_INTEL_SHADOW_DSN": " postgresql://shadow.invalid/intel  ",
    }
    assert find_dsn(purpose, env=env) == env[purpose.value].strip()
    env[purpose.value] = "  "
    assert find_dsn(purpose, env=env) is None
    env.pop(purpose.value)
    assert find_dsn(purpose, env=env) is None


@pytest.mark.parametrize("purpose", list(PostgresDsn))
def test_legacy_generic_names_are_not_fallbacks(purpose: PostgresDsn) -> None:
    env = dict.fromkeys(
        ("DATABASE_URL", "ORACLE_POSTGRES__DSN", "ORACLE_POSTGRES_DSN"),
        "postgresql://legacy.invalid/oracle",
    )
    assert find_dsn(purpose, env=env) is None


def test_reads_process_env_but_not_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("ORACLE_PAPER_POSTGRES_DSN=postgresql://dotenv.invalid/paper\n")
    assert find_dsn(PostgresDsn.PAPER_WRITER) is None

    writer = "postgresql://writer.invalid/paper"
    monkeypatch.setenv("ORACLE_PAPER_POSTGRES_DSN", writer)
    assert find_dsn(PostgresDsn.PAPER_WRITER) == writer
    assert find_dsn(PostgresDsn.PAPER_WRITER, env={}) is None
