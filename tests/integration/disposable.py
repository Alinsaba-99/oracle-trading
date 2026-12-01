"""Preflight only locally created, synthetic integration endpoints."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

_ROLES = {
    "ORACLE_TEST_PAPER_DSN": "oracle_paper_writer",
    "ORACLE_TEST_MIGRATION_DSN": "oracle_migrator",
    "ORACLE_TEST_READER_DSN": "oracle_reader",
    "ORACLE_TEST_INTEL_DSN": "oracle_intel_shadow_writer",
}


class DisposableConfigurationError(ValueError):
    """Invalid integration endpoint (do not include DSN text)."""


def _endpoint(value: str, scheme: str, default_port: int) -> tuple[str, int]:
    try:
        url = urlsplit(value)
        if (
            url.scheme == scheme
            and url.hostname == "127.0.0.1"
            and url.port is not None
            and 1024 < url.port <= 65535
            and url.port != default_port
            and not url.query
            and not url.fragment
            and value == url.geturl()
        ):
            return value, url.port
    except ValueError:
        pass
    raise DisposableConfigurationError("Endpoint must use explicit disposable loopback port")


@dataclass(frozen=True)
class PostgresTestEndpoints:
    paper_dsn: str = field(repr=False)
    migration_dsn: str = field(repr=False)
    reader_dsn: str = field(repr=False)
    intel_dsn: str = field(repr=False)


def _run_id(env: dict[str, str]) -> str:
    run_id = env.get("ORACLE_TEST_RUN_ID", "")
    if not re.fullmatch(r"[0-9a-f]{24}", run_id):
        raise DisposableConfigurationError(
            "ORACLE_TEST_RUN_ID must come from the disposable harness"
        )
    return run_id


def postgres_endpoints(env: dict[str, str]) -> PostgresTestEndpoints:
    missing = [name for name in _ROLES if not env.get(name)]
    if missing:
        raise DisposableConfigurationError(f"Missing disposable environment: {', '.join(missing)}")
    run_id = _run_id(env)
    dsns: list[str] = []
    ports: set[int] = set()
    for variable, role in _ROLES.items():
        dsn, port = _endpoint(env[variable], "postgresql", 5432)
        expected = f"postgresql://{role}:fixture-{run_id}@127.0.0.1:{port}/oracle_test_{run_id}"
        if dsn != expected:
            raise DisposableConfigurationError(f"{variable} must be a role on the fresh test DB")
        dsns.append(dsn)
        ports.add(port)
    if len(ports) != 1:
        raise DisposableConfigurationError("Disposable PostgreSQL roles must share one endpoint")
    return PostgresTestEndpoints(*dsns)


def nats_endpoint(env: dict[str, str]) -> str:
    run_id = _run_id(env)
    server, port = _endpoint(env.get("ORACLE_TEST_NATS_URL", ""), "nats", 4222)
    if server != f"nats://fixture-{run_id}@127.0.0.1:{port}":
        raise DisposableConfigurationError("NATS must be the authenticated disposable broker")
    return server
