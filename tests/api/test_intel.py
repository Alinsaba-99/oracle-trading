"""Read-only Intel Bridge API contract tests (Step 4A)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.config import APISettings
from apps.api.main import create_app
from apps.api.services.intel_service import IntelReadService


@pytest.fixture
def intel_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FastAPI:
    monkeypatch.setenv("ORACLE_MODE", "research")
    monkeypatch.setenv("ORACLE_API_KEY_ROLE_INTEL", "readonly")
    monkeypatch.setenv("ORACLE_API_KEY_INTEL", "intel-fixture-key")
    return create_app(
        APISettings(
            api_key="",
            debug=True,
            intel_shadow_log_path=str(tmp_path / "decisions.jsonl"),
            intel_runner_state_path=str(tmp_path / "runner-state.json"),
        )
    )


def test_intel_requires_read_key(intel_app: FastAPI) -> None:
    with TestClient(intel_app) as client:
        assert client.get("/api/v1/intel/health").status_code == 401
        assert client.get(
            "/api/v1/intel/health", headers={"X-API-Key": "wrong"}
        ).status_code == 401
        response = client.get(
            "/api/v1/intel/health", headers={"X-API-Key": "intel-fixture-key"}
        )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"


def test_intel_services_degrade_without_stack(tmp_path: Path) -> None:
    service = IntelReadService(
        questdb_url="http://127.0.0.1:1",
        nats_monitor_url="http://127.0.0.1:1",
        shadow_log_path=tmp_path / "missing.jsonl",
        runner_state_path=tmp_path / "missing-state.json",
    )
    health = service.health()
    assert health["status"] == "degraded"
    assert all(value == "unreachable" for value in health["components"].values())
    assert service.funnel("1h")["error"] is not None
    assert service.signals(50)["items"] == []
    assert service.markout()["status"] == "unavailable"


def test_intel_funnel_reads_jsonl_attention_counts(tmp_path: Path) -> None:
    log = tmp_path / "decisions.jsonl"
    log.write_text(
        "\n".join(
            json.dumps({"decision": value})
            for value in ("NO_ENTITY", "REJECTED_FAKE", "ARCHIVED_ONLY", "DEFERRED_QUOTE")
        )
        + "\n"
    )
    service = IntelReadService(
        questdb_url="http://127.0.0.1:1",
        nats_monitor_url="http://127.0.0.1:1",
        shadow_log_path=log,
        runner_state_path=tmp_path / "missing-state.json",
    )
    funnel = service.funnel("7d")
    assert funnel["post_dedup"] == {
        "ARCHIVED_ONLY": 1,
        "DEFERRED_QUOTE": 1,
        "NO_ENTITY": 1,
        "REJECTED_FAKE": 1,
    }
    assert funnel["attention"] == ["NO_ENTITY", "REJECTED_FAKE", "ARCHIVED_ONLY"]


def test_intel_service_markout_reads_precomputed_report(tmp_path: Path) -> None:
    log = tmp_path / "decisions.jsonl"
    log.write_text("")
    report = tmp_path / "markout-report.json"
    report.write_text(json.dumps({"ok": True, "summary": {"lane|state|15m": {"n": 2}}}))
    service = IntelReadService(shadow_log_path=log)
    # service convention: report beside the JSONL
    report.rename(tmp_path / "markout-report.json")
    result = service.markout()
    assert result["status"] == "ok"
    assert result["report"]["summary"]["lane|state|15m"]["n"] == 2
