"""Smoke checks for the lean core and optional desk dependencies.

Import ``apps.api.main`` inside tests: it constructs the app from process
settings, so it must not run during collection before environment isolation.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest


def test_core_dependency_budget_and_extras() -> None:
    with (Path(__file__).resolve().parents[2] / "pyproject.toml").open("rb") as config:
        project = tomllib.load(config)["project"]

    assert len(project["dependencies"]) <= 10
    extras = set(project["optional-dependencies"])
    required_extras = {"research", "genetics", "brokers", "desk"}
    assert required_extras <= extras <= required_extras | {"telemetry"}


def test_api_entrypoint_run_is_callable() -> None:
    """The desk API exposes a uvicorn launch entry without starting it."""
    pytest.importorskip("fastapi", reason="requires the desk extra")
    import uvicorn

    from apps.api.main import run

    assert callable(run)
    assert callable(uvicorn.run)


def test_stream_route_registered_via_sse_starlette() -> None:
    """The optional desk API registers an SSE route using sse-starlette."""
    pytest.importorskip("fastapi", reason="requires the desk extra")
    from apps.api.main import app

    schema = app.openapi()
    paths = schema.get("paths", {})
    assert "/api/v1/stream/positions" in paths
    responses = paths["/api/v1/stream/positions"]["get"]["responses"]
    assert "200" in responses


def test_redis_settings_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """redis is gone: OracleSettings no longer carries a redis section."""
    from core.config import OracleSettings

    monkeypatch.chdir(tmp_path)
    settings = OracleSettings()
    assert not hasattr(settings, "redis")
    assert settings.nats.url == "nats://localhost:4222"
