"""Intel HTTP contract with in-process transports; never use a live stack."""

from __future__ import annotations

import json
import urllib.request
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import asyncpg
import pytest
from fastapi.testclient import TestClient
from intel_contracts import canonical_bytes

from apps.api.config import APISettings
from apps.api.main import create_app
from apps.api.services import intel_service
from apps.api.services.intel_service import IntelReadService
from intel_bridge.contracts import decode_shock_signal
from intel_bridge.gate import IntelAdvisoryGate
from intel_bridge.markout import SURVIVORSHIP_BIAS_STATUS, evaluate_markouts

_NS = 1_000_000_000
_NOW = 1_796_050_000_123_456_789
_DSN = "postgresql://reader:fixture-private@reader.invalid/paper"
_HEADERS = {"X-API-Key": "intel-fixture-key"}
_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bridge_snapshots.json"


class FakeReader:
    def __init__(self) -> None:
        self.grants: bool | None = True
        self.active = False
        self.queries: list[tuple[str, tuple[int, ...]]] = []
        self.terminated = 0
        self.decisions: list[dict[str, Any]] = []
        self.quarantine: list[int] = []
        self.fail_quarantine = False

    @asynccontextmanager
    async def transaction(self, *, isolation: str, readonly: bool) -> AsyncIterator[None]:
        assert isolation == "repeatable_read" and readonly and not self.active
        self.active = True
        try:
            yield
        finally:
            self.active = False

    def terminate(self) -> None:
        assert not self.active
        self.terminated += 1

    def _record(self, query: str, args: tuple[int, ...]) -> None:
        assert self.active
        assert query.strip().startswith(("SELECT", "WITH"))
        self.queries.append((query, args))
        if self.fail_quarantine and "FROM intel_shadow.quarantine" in query:
            raise asyncpg.UndefinedTableError(f"fixture driver diagnostic: {_DSN}")

    async def fetchval(self, query: str, *args: int) -> object:
        self._record(query, args)
        if "pg_catalog.pg_roles" in query:
            return self.grants
        if "FROM intel_shadow.quarantine" in query:
            since, end = args
            return sum(since <= stamp <= end for stamp in self.quarantine)
        raise AssertionError(query)

    async def fetchrow(self, query: str, *args: int) -> dict[str, Any] | None:
        self._record(query, args)
        if "LIMIT 1" in query:
            assert "WHERE d.action <> 'IGNORED_STALE_REVISION'" in query
            assert "newer.revision > d.revision" in query
            for row in self._newest_first():
                if row["action"] != "IGNORED_STALE_REVISION" and not any(
                    other["signal_id"] == row["signal_id"] and other["revision"] > row["revision"]
                    for other in self.decisions
                ):
                    return {key: row[key] for key in ("signal_id", "revision")}
            return None
        if "FROM intel_shadow.quarantine" in query:
            return {
                "count": len(self.quarantine),
                "latest_ts_received_ns": max(self.quarantine, default=None),
            }
        assert "FROM intel_shadow.decisions" in query
        current = {
            "ACCEPTED_ENTRY",
            "TREATED_AS_UPDATE",
            "DEFERRED_QUOTE",
            "REJECTED_CONFLUENCE",
            "IGNORED_DOMAIN",
        }
        return {
            "decisions": len(self.decisions),
            "latest_ts_received_ns": max(
                (row["ts_received_ns"] for row in self.decisions), default=None
            ),
            "latest_current_ts_received_ns": max(
                (row["ts_received_ns"] for row in self.decisions if row["action"] in current),
                default=None,
            ),
            "latest_decision_time_ns": max(
                (row["decision_time_ns"] for row in self.decisions), default=None
            ),
        }

    async def fetch(self, query: str, *args: int) -> list[dict[str, Any]]:
        self._record(query, args)
        assert "FROM intel_shadow.decisions" in query
        if "GROUP BY action" in query:
            assert "ts_received_ns BETWEEN $1 AND $2" in query
            since, end = args
            counts: dict[str, int] = {}
            for row in self.decisions:
                if since <= row["ts_received_ns"] <= end:
                    action = row["action"]
                    counts[action] = counts.get(action, 0) + 1
            return [{"action": action, "count": count} for action, count in counts.items()]
        assert "ORDER BY ts_received_ns DESC, d.signal_id, revision DESC LIMIT $1" in query
        return self._newest_first()[: args[0]]

    def _newest_first(self) -> list[dict[str, Any]]:
        return sorted(
            self.decisions,
            key=lambda row: (-row["ts_received_ns"], row["signal_id"], -row["revision"]),
        )


def _decision(
    revision: int,
    ts_received_ns: int,
    *,
    case: str = "corroborated_first_emission",
    action: str = "ACCEPTED_ENTRY",
    quote_synthetic: bool | None = None,
) -> dict[str, Any]:
    signal = json.loads(_FIXTURES.read_bytes())["cases"][case]["signal"]
    if revision != 1:
        signal["revision"] = revision
    wire = decode_shock_signal(canonical_bytes(signal))
    gate = IntelAdvisoryGate().evaluate(wire, decision_time_ns=ts_received_ns + 13)
    row = {
        key: getattr(wire, key)
        for key in (
            "signal_id",
            "ts_event_ns",
            "ts_ingest_ns",
            "ts_triaged_ns",
            "ts_published_ns",
            "expires_at_ns",
        )
    }
    row.update(
        revision=revision,
        ts_received_ns=ts_received_ns,
        decision_time_ns=ts_received_ns + 13,
        action=action,
        confluence_status="UNVERIFIED_CORROBORATION",
        confidence=0.5,
        advisory_multiplier=1.0,
        quote_synthetic=quote_synthetic,
        reasons_json='["observed"]',
        assets_json=json.dumps([asdict(asset) for asset in gate.assets]),
        signal_json=canonical_bytes(wire).decode(),
        raw_sha256="a" * 64,
    )
    return row


@pytest.fixture(autouse=True)
def no_real_transports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asyncpg, "connect", AsyncMock(side_effect=AssertionError("live DB")))
    monkeypatch.setattr(urllib.request, "urlopen", Mock(side_effect=AssertionError("live HTTP")))
    monkeypatch.setattr(intel_service, "time_ns", lambda: _NOW)


@pytest.fixture
def postgres(monkeypatch: pytest.MonkeyPatch) -> tuple[FakeReader, AsyncMock]:
    conn = FakeReader()
    connect = AsyncMock(return_value=conn)
    monkeypatch.setattr(asyncpg, "connect", connect)
    return conn, connect


@pytest.fixture
def monitor(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    queries: list[str] = []

    def get(url: str, *, timeout: float) -> BytesIO:
        assert timeout > 0
        parts = urlsplit(url)
        if parts.path == "/jsz":
            data = {"streams": 4, "consumers": 2, "messages": 0, "configuration": "not public"}
        else:
            assert parts.path == "/exec"
            query = parse_qs(parts.query)["query"][0]
            queries.append(query)
            if "GROUP BY" in query:
                columns, rows = ["source_id", "decision", "count"], [["edgar", "REJECTED_FAKE", 1]]
            else:
                columns, rows = ["count"], [[0]]
            data = {"columns": [{"name": col} for col in columns], "dataset": rows}
        return BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(urllib.request, "urlopen", get)
    return queries


@pytest.fixture
def intel_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[], APISettings]:
    monkeypatch.delenv("ORACLE_PAPER_READ_DSN", raising=False)
    monkeypatch.setenv("ORACLE_MODE", "research")
    monkeypatch.setenv("ORACLE_API_KEY_ROLE_INTEL", "readonly")
    monkeypatch.setenv("ORACLE_API_KEY_INTEL", "intel-fixture-key")
    monkeypatch.setenv("ORACLE_API_KEY_ROLE_EMERGENCY", "emergency")
    monkeypatch.setenv("ORACLE_API_KEY_EMERGENCY", "fixture-emergency")
    runner = tmp_path / "runner-state.json"
    runner.write_text('{"schema_version":"intel.runner-state.v1", "state":{"not public":true}}')

    def settings() -> APISettings:
        return APISettings(
            api_key="",
            debug=True,
            intel_markout_report_path=str(tmp_path / "markout.json"),
            intel_runner_state_path=str(runner),
            intel_autopilot_status_path=str(tmp_path / "gates"),
        )

    return settings


def test_intel_http_permissions_and_readonly_dsn(
    intel_settings: Callable[[], APISettings],
    monkeypatch: pytest.MonkeyPatch,
    postgres: tuple[FakeReader, AsyncMock],
    monitor: list[str],
) -> None:
    monkeypatch.setenv("ORACLE_PAPER_READ_DSN", f" {_DSN} ")
    monkeypatch.setenv("ORACLE_INTEL_SHADOW_DSN", "postgresql://intel-writer.invalid/paper")
    settings = intel_settings()
    assert _DSN not in repr(settings)
    conn, connect = postgres
    with TestClient(create_app(settings)) as client:
        for endpoint in ("health", "funnel", "signals", "markout"):
            url = f"/api/v1/intel/{endpoint}"
            assert client.get(url).status_code == 401
            assert client.get(url, headers={"X-API-Key": "wrong"}).status_code == 401
            assert client.get(url, headers={"X-API-Key": "fixture-emergency"}).status_code == 403
            assert client.post(url, headers=_HEADERS).status_code == 405
        connect.assert_not_awaited()
        response = client.get("/api/v1/intel/health", headers=_HEADERS)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        health = response.json()
        assert health["status"] == "degraded"
        assert health["components"]["intel_shadow"] == "ok"
        assert health["components"]["shadow_feed"] == "no_current_signal"
        assert health["intel_shadow"]["decisions"] == 0
        assert health["intel_shadow"]["latest_signal_id"] is None
        assert health["intel_shadow"]["latest_revision"] is None
        assert health["intel_shadow"]["latest_age_s"] is None
        assert health["intel_shadow"]["quarantine"]["count"] == 0
        assert health["questdb"] == {"raw_events": 0, "signals": 0, "triage_results": 0}
        assert health["nats"] == {"streams": 4, "consumers": 2, "messages": 0}
        assert health["collector_health"] == {"available": True, "source_count": None}
        assert "not public" not in response.text and _DSN not in response.text
        assert client.get("/api/v1/intel/funnel?window=2h", headers=_HEADERS).status_code == 422
        assert client.get("/api/v1/intel/signals?limit=201", headers=_HEADERS).status_code == 422
    assert set(monitor) == {
        f"SELECT count() AS count FROM {name}"
        for name in ("intel_raw_events", "intel_signals", "intel_triage_results")
    }
    connect.assert_awaited_once_with(
        dsn=_DSN,
        timeout=2.0,
        command_timeout=2.0,
        server_settings={
            "default_transaction_read_only": "on",
            "search_path": "pg_catalog",
            "row_security": "off",
        },
    )
    assert conn.terminated == 1 and not conn.active
    role_sql = conn.queries[0][0]
    for token in (
        "'decisions', 'quarantine'",
        "has_table_privilege(oid, 'SELECT')",
        "transaction_read_only",
        "has_any_column_privilege",
        "'MEMBER'",
    ):
        assert token in role_sql
    assert "'accounts', 'orders', 'fills', 'positions'" in role_sql


def test_intel_does_not_change_paper_api_surface(
    intel_settings: Callable[[], APISettings],
    monkeypatch: pytest.MonkeyPatch,
    postgres: tuple[FakeReader, AsyncMock],
) -> None:
    monkeypatch.setenv("ORACLE_MODE", "paper")
    monkeypatch.setenv("ORACLE_PAPER_READ_DSN", _DSN)
    with TestClient(create_app(intel_settings())) as client:
        assert client.get("/api/v1/intel/health", headers=_HEADERS).status_code == 404
    postgres[1].assert_not_awaited()


def test_intel_has_no_writer_or_jsonl_fallback(
    intel_settings: Callable[[], APISettings],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    postgres: tuple[FakeReader, AsyncMock],
) -> None:
    monkeypatch.setenv("ORACLE_PAPER_POSTGRES_DSN", "postgresql://paper-writer.invalid/paper")
    monkeypatch.setenv("ORACLE_INTEL_SHADOW_DSN", "postgresql://intel-writer.invalid/paper")
    legacy = tmp_path / "decisions.jsonl"
    legacy.write_text('{"decision":"ACCEPTED_ENTRY","ts_received_ns":123}\n')
    monkeypatch.setenv("ORACLE_INTEL_SHADOW_LOG_PATH", str(legacy))
    monkeypatch.setattr(urllib.request, "urlopen", Mock(side_effect=OSError(_DSN)))
    with TestClient(create_app(intel_settings())) as client:
        health, funnel, signals = [
            client.get(f"/api/v1/intel/{path}", headers=_HEADERS)
            for path in ("health", "funnel", "signals")
        ]
        for response in health, funnel, signals:
            assert response.status_code == 200
            assert "fixture-private" not in response.text
        assert health.json()["status"] == "degraded"
        assert health.json()["intel_shadow"]["decisions"] is None
        assert health.json()["intel_shadow"]["quarantine"]["count"] is None
        assert health.json()["questdb"] == {
            "raw_events": None,
            "signals": None,
            "triage_results": None,
        }
        assert health.json()["nats"] == {"streams": None, "consumers": None, "messages": None}
        assert funnel.json()["post_dedup"] is None and funnel.json()["attention"] is None
        assert funnel.json()["questdb"] is None and funnel.json()["quarantine_count"] is None
        assert signals.json()["status"] == "unavailable" and signals.json()["items"] == []
    postgres[1].assert_not_awaited()


@pytest.mark.parametrize("grants", [False, None])
async def test_unsafe_reader_stops_before_any_data_query(
    postgres: tuple[FakeReader, AsyncMock], grants: bool | None
) -> None:
    conn, _ = postgres
    conn.grants = grants
    service = IntelReadService(paper_read_dsn=_DSN)
    result = await service.signals()
    assert result["status"] == "unavailable" and result["items"] == []
    assert len(conn.queries) == 1 and "pg_catalog.pg_roles" in conn.queries[0][0]
    assert conn.terminated == 1


async def test_intel_funnel_uses_windowed_counts_and_keeps_questdb_separate(
    postgres: tuple[FakeReader, AsyncMock], monitor: list[str]
) -> None:
    conn, _ = postgres
    conn.decisions.extend(
        [_decision(2, _NOW - _NS), _decision(1, _NOW - 2 * 3600 * _NS), _decision(3, _NOW + 1)]
    )
    conn.quarantine.extend([_NOW, _NOW - 7200 * _NS, _NOW + 1])
    result = await IntelReadService(paper_read_dsn=_DSN).funnel("1h")
    assert result["window"] == "1h" and result["status"] == "ok"
    assert result["post_dedup"] == {"ACCEPTED_ENTRY": 1}
    assert result["questdb"] == [{"source_id": "edgar", "decision": "REJECTED_FAKE", "count": 1}]
    assert result["quarantine_count"] == 1 and result["attention"] == [
        "REJECTED_FAKE",
        "QUARANTINE",
    ]
    since = _NOW - 3600 * _NS
    assert f"ts_triaged_ns >= {since} AND ts_triaged_ns <= {_NOW}" in monitor[0]
    assert [args for _, args in conn.queries[1:]] == [(since, _NOW), (since, _NOW)]


@pytest.mark.parametrize(
    ("current_age", "quarantine_age", "feed_status"),
    [(1, 2, "ok"), (21600, None, "stale"), (-1, None, "clock_skew"), (2, 1, "quarantined")],
)
async def test_health_uses_observed_age_not_a_new_stale_revision(
    tmp_path: Path,
    postgres: tuple[FakeReader, AsyncMock],
    monitor: list[str],
    current_age: int,
    quarantine_age: int | None,
    feed_status: str,
) -> None:
    runner = tmp_path / "runner.json"
    runner.write_text('{"sources":[]}')
    conn, _ = postgres
    latest = _NOW - current_age * _NS
    conn.decisions.append(_decision(2, latest))
    conn.decisions.append(_decision(1, _NOW - 1_000, action="IGNORED_STALE_REVISION"))
    if quarantine_age is not None:
        conn.quarantine.append(_NOW - quarantine_age * _NS)
    health = await IntelReadService(paper_read_dsn=_DSN, runner_state_path=runner).health()
    assert monitor and health["components"]["shadow_feed"] == feed_status
    assert health["status"] == ("ok" if feed_status == "ok" else "degraded")
    assert health["intel_shadow"]["latest_current_ts_received_ns"] == latest
    assert health["intel_shadow"]["latest_current_age_s"] == (
        current_age if current_age >= 0 else None
    )
    assert health["intel_shadow"]["latest_signal_id"] == conn.decisions[0]["signal_id"]
    assert health["intel_shadow"]["latest_revision"] == 2
    assert health["intel_shadow"]["quarantine"]["age_s"] == quarantine_age
    assert "payload_head" not in repr(conn.queries)


async def test_signals_return_per_revision_provenance_and_exact_persisted_times(
    postgres: tuple[FakeReader, AsyncMock],
) -> None:
    conn, _ = postgres
    old = _decision(1, _NOW - 10 * _NS, quote_synthetic=True)
    latest = _decision(2, _NOW - _NS)
    conn.decisions.extend([old, latest])
    service = IntelReadService(paper_read_dsn=_DSN)
    result = await service.signals(2)
    assert result["status"] == "ok" and result["source"] == "postgresql"
    before, after = result["items"]
    assert before["signal_id"] == after["signal_id"] == latest["signal_id"]
    assert [before["revision"], after["revision"]] == [2, 1]
    assert [before["quote_synthetic"], after["quote_synthetic"]] == [None, True]
    for stamp in (
        "ts_event_ns",
        "ts_ingest_ns",
        "ts_triaged_ns",
        "ts_published_ns",
        "expires_at_ns",
        "ts_received_ns",
        "decision_time_ns",
    ):
        assert before[stamp] == latest[stamp]
    assert before["ts_event_ns"] is None and before["decision_time_ns"] != before["ts_received_ns"]
    assert (
        before["assets"][0]["quote_ts_ns"]
        == json.loads(latest["signal_json"])["assets"][0]["quote"]["quote_ts_ns"]
    )
    assert before["reasons"] == ["observed"] and before["decision_assets"] == json.loads(
        latest["assets_json"]
    )
    assert {"signal_json", "assets_json", "reasons_json", "raw_sha256"}.isdisjoint(before)
    assert conn.queries[-1][1] == (2,)
    assert (await service.signals(999))["limit"] == 200
    # A projected revision is never inferred from another row if integrity is lost.
    latest["revision"] = 3
    assert (await service.signals(2))["status"] == "unavailable"
    latest["revision"] = 2
    latest["signal_json"] = " " + latest["signal_json"]
    assert (await service.signals(2))["status"] == "unavailable"


async def test_failing_query_does_not_publish_partial_postgres_snapshot(
    postgres: tuple[FakeReader, AsyncMock], monitor: list[str]
) -> None:
    conn, _ = postgres
    conn.decisions.append(_decision(1, _NOW - 2 * _NS))
    conn.fail_quarantine = True
    service = IntelReadService(paper_read_dsn=_DSN)
    funnel = await service.funnel()
    assert funnel["post_dedup"] is None and funnel["quarantine_count"] is None
    assert "fixture-private" not in repr(funnel)
    assert monitor and funnel["questdb"][0]["decision"] == "REJECTED_FAKE"
    assert conn.terminated == 1


@pytest.mark.parametrize("error_type", [asyncpg.InvalidPasswordError, TimeoutError])
async def test_driver_diagnostics_are_not_exposed(
    postgres: tuple[FakeReader, AsyncMock], error_type: type[Exception]
) -> None:
    _, connect = postgres
    service = IntelReadService(paper_read_dsn=_DSN)
    connect.side_effect = error_type(f"credentials {_DSN}")
    result = await service.signals()
    assert (
        result["status"] == "unavailable" and result["error"] == "Intel PostgreSQL read unavailable"
    )
    assert "fixture-private" not in repr(result)


def test_intel_markout_reads_only_a_precomputed_report(tmp_path: Path) -> None:
    report = tmp_path / "markout.json"
    gates = tmp_path / "gates.md"
    gates.write_text("| G4 Markout | PENDING |\n")
    service = IntelReadService(markout_report_path=report, autopilot_status_path=gates)
    assert service.markout()["status"] == "unavailable"
    empty = evaluate_markouts([], [], durable_input=True)
    report.write_text(json.dumps(empty))
    result = service.markout()
    assert result["status"] == "unmeasured" and result["source"] == "precomputed_report"
    assert result["report"] == empty
    assert result["report"]["survivorship_bias_status"] == SURVIVORSHIP_BIAS_STATUS
    assert result["gates"] == {"G4": "PENDING"}
    assert "path" not in result
    report.write_text(json.dumps({**empty, "total_measured": 1}))
    assert service.markout()["status"] == "degraded"
    report.write_text('{"ok":true,"summary":{}}')
    assert service.markout()["status"] == "historical"
    report.write_text(
        '{"schema_version":"intel-markout-v2","ok":true,"status":"study_only",'
        '"scope":{"received_scope":"unknown_legacy"},"summary":{}}'
    )
    assert service.markout()["status"] == "historical"
    report.write_text('{"ok":false}')
    assert service.markout()["status"] == "degraded"
