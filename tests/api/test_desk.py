from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from apps.api.config import APISettings
from apps.api.main import create_app
from desk_analysts.client import OMNIROUTE_BASE, OpenAICompatibleClient


def test_desk_is_scoped_and_no_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORACLE_MODE", "research")
    monkeypatch.setenv("ORACLE_API_KEY_ROLE_DESK", "research")
    monkeypatch.setenv("ORACLE_API_KEY_DESK", "fixture-desk-reader")
    monkeypatch.setenv("ORACLE_API_KEY_ROLE_OBSERVER", "readonly")
    monkeypatch.setenv("ORACLE_API_KEY_OBSERVER", "fixture-observer")
    monkeypatch.setenv("LLM_BASE", OMNIROUTE_BASE)
    monkeypatch.setenv("LLM_MODEL", "fixture-model")
    structured = AsyncMock(side_effect=AssertionError("no evidence, no network"))
    monkeypatch.setattr(OpenAICompatibleClient, "structured", structured)
    with TestClient(create_app(APISettings())) as client:
        path = "/api/v1/desk/report"
        assert client.post(path, json={"instrument": "SPY"}).status_code == 401
        assert (
            client.post(
                path, json={"instrument": "SPY"}, headers={"X-API-Key": "fixture-observer"}
            ).status_code
            == 403
        )
        response = client.post(
            path, json={"instrument": "SPY"}, headers={"X-API-Key": "fixture-desk-reader"}
        )
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert response.json()["summary"] is None
        assert all(item["executable"] is False for item in response.json()["proposals"])
    structured.assert_not_awaited()
