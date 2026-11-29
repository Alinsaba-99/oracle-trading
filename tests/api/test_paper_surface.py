"""API mode, key scopes, and fail-closed availability for the paper read model."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.config import APISettings


@pytest.fixture
def paper_app(monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    from apps.api.main import create_app

    monkeypatch.setenv("ORACLE_MODE", "paper")
    monkeypatch.setenv("ORACLE_API_KEY_ROLE_VIEWER", "readonly")
    monkeypatch.setenv("ORACLE_API_KEY_VIEWER", "fixture-viewer")
    monkeypatch.setenv("ORACLE_API_KEY_ROLE_FEED", "intelligence")
    monkeypatch.setenv("ORACLE_API_KEY_FEED", "fixture-feed")
    return create_app(APISettings(debug=False))


def test_paper_without_keys_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.api.main import create_app

    monkeypatch.setenv("ORACLE_MODE", "paper")
    with pytest.raises(SystemExit, match="API key"):
        create_app(APISettings())


def test_paper_account_permissions_and_readiness(paper_app: FastAPI) -> None:
    with TestClient(paper_app) as client:
        endpoint = "/api/v1/paper/account"
        assert client.get(endpoint).status_code == 401
        assert client.get(endpoint, headers={"X-API-Key": "invalid"}).status_code == 401
        assert client.get(endpoint, headers={"X-API-Key": "fixture-feed"}).status_code == 403
        response = client.get(endpoint, headers={"X-API-Key": "fixture-viewer"})
        assert response.status_code == 503  # Passed auth; no read-only DSN configured.
        assert response.headers["cache-control"] == "no-store"
        assert client.get("/api/health").status_code == 200
        readiness = client.get("/api/ready")
        assert readiness.status_code == 503
        assert readiness.json()["mode"] == "paper"
        metrics = client.get("/metrics").text
        assert 'oracle_api_paper_probe_total{result="failed"} 1' in metrics
        assert 'oracle_api_paper_probe_total{result="ok"} 0' in metrics
        assert "oracle_api_requests_total 7\n" in metrics
        assert "fixture-viewer" not in metrics


def test_paper_does_not_serve_research_or_write_endpoints(paper_app: FastAPI) -> None:
    with TestClient(paper_app) as client:
        assert client.get("/api/v1/performance/summary").status_code == 404
        assert client.post("/api/v1/intelligence/observations", json={}).status_code == 404
        assert client.get("/api/openapi.json").status_code == 404
        response = client.post("/api/v1/paper/account", headers={"X-API-Key": "fixture-viewer"})
        assert response.status_code == 405


def test_research_routes_use_resource_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.api.main import create_app

    monkeypatch.setenv("ORACLE_API_KEY_ROLE_FEED", "intelligence")
    monkeypatch.setenv("ORACLE_API_KEY_FEED", "fixture-feed")
    monkeypatch.setenv("ORACLE_API_KEY_ROLE_VIEWER", "readonly")
    monkeypatch.setenv("ORACLE_API_KEY_VIEWER", "fixture-viewer")
    feed = {"X-API-Key": "fixture-feed"}
    viewer = {"X-API-Key": "fixture-viewer"}
    with TestClient(create_app(APISettings())) as client:
        assert client.get("/api/v1/trades", headers=feed).status_code == 403
        assert client.get("/api/v1/trades", headers=viewer).status_code == 200
        path = "/api/v1/intelligence/observations"
        assert client.post(path, headers=viewer, json={}).status_code == 403
        assert client.post(path, headers=feed, json={}).status_code == 422
        assert client.get("/api/v1/paper/account", headers=viewer).status_code == 404
