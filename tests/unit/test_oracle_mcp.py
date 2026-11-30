"""Local MCP contract tests: no live services and no real credentials."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from socket import AF_INET, SOCK_STREAM, socket
from unittest.mock import AsyncMock

import asyncpg
import httpx
import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp.exceptions import ToolError

from apps.mcp import server
from audit import verification

TOOLS = {
    "oracle_health_snapshot",
    "oracle_ac_matrix",
    "oracle_import_graph",
    "oracle_intel_status",
    "oracle_markout_report",
    "oracle_research_query",
    "oracle_radar_deltas",
    "oracle_run_verification",
    "oracle_draft_adr",
    "oracle_propose_refactor_plan",
}


async def _result(app: server.OracleMCP, tool: str, **args: object) -> dict:
    _, result = await app.call_tool(tool, args)
    return result


@pytest.fixture
def local_repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "docs/ADR").mkdir(parents=True)
    (tmp_path / "docs/ACCEPTANCE_CRITERIA_LIVE_PROMOTION.md").write_text(
        "### AC-01 — Fixture\n**Stato:** APERTO.\n### AC-02 — Fixture\n**Stato:** CHIUSO.\n"
    )
    return tmp_path


async def test_surface_has_ten_typed_tools_and_no_sql_or_command() -> None:
    app = server.create_server()
    tools = {tool.name: tool for tool in await app.list_tools()}
    assert set(tools) == TOOLS
    assert all(t.inputSchema["type"] == "object" and t.outputSchema for t in tools.values())
    assert [t.name for t in tools.values() if not t.annotations.readOnlyHint] == [
        "oracle_run_verification",
        "oracle_draft_adr",
        "oracle_propose_refactor_plan",
    ]
    for args in (
        {"sql": "SELECT 1"},
        {"test_kind": "all"},
        {"test_kind": "alpha", "limit": True},
        {"test_kind": "veto", "limit": 201},
    ):
        with pytest.raises(ToolError):
            await _result(app, "oracle_research_query", **args)
    for name in ("oracle_ac_matrix", "oracle_import_graph", "oracle_intel_status"):
        with pytest.raises(ToolError):
            await _result(app, name, file="not-an-allowed-argument")


async def test_verify_closes_argv_and_env_and_discards_raw_output(
    local_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    secret = "fixture-verification-secret"
    monkeypatch.setenv("ORACLE_FUNDED_API_KEY", secret)

    class Completed:
        def wait(self, *, timeout):
            assert timeout == 600
            return 0

    def spawn(argv, *, cwd, env, stdout, stderr, stdin, start_new_session):
        assert cwd == local_repo and start_new_session
        assert secret not in env.values() and "ORACLE_FUNDED_API_KEY" not in env
        assert env["UV_NO_ENV_FILE"] == env["PYTHON_DOTENV_DISABLED"] == "1"
        assert argv[:4] == ["/usr/bin/unshare", "-Urnm", "/bin/bash", "-p"]
        assert argv[4] == str(local_repo / "ops/verification_namespace.sh")
        assert stderr == verification.subprocess.STDOUT and stdin == verification.subprocess.DEVNULL
        stdout.write(
            f"unexpected raw diagnostics {secret}\n31 passed, 2 skipped in 2.2s\n".encode()
        )
        calls.append(argv[5:])
        return nullcontext(Completed())

    monkeypatch.setattr(verification.subprocess, "Popen", spawn)
    app = server.create_server(local_repo)
    for check in verification.Verification:
        result = await _result(app, "oracle_run_verification", check=check.value)
        assert result["exit_code"] == 0 and secret not in json.dumps(result)
    assert [(Path(argv[0]).name, argv[1:]) for argv in calls] == [
        ("ruff", ["check", "--no-cache", "."]),
        ("mypy", ["--strict", *verification.STRICT_PATHS]),
        ("lint-imports", ["--no-cache"]),
        ("pytest", ["-m", "not integration", "-q", "-rs"]),
        (Path(sys.executable).name, ["scripts/audit_repo_health.py"]),
    ]
    for args in (
        {"check": "bash"},
        {"check": "ruff; cat something"},
        {"check": "ruff", "args": ["--help"]},
    ):
        with pytest.raises(ToolError):
            await _result(app, "oracle_run_verification", **args)
    assert len(calls) == 5


async def test_draft_paths_quota_limits_and_credential_redaction(
    local_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = server.create_server(local_repo)
    adr = {
        "slug": "read-only",
        "title": "Review",
        "context": "Evidence missing",
        "decision": "Record a draft",
    }
    result = await _result(app, "oracle_draft_adr", **adr)
    assert result["path"] == "docs/ADR/drafts/read-only.md"
    content = (local_repo / result["path"]).read_text()
    assert "DRAFT" in content
    for bad in (
        {},
        {"slug": "../outside"},
        {"slug": "C:\\code"},
        {"slug": "secret", "context": "token=fixture-value"},
    ):
        with pytest.raises(ToolError):
            await _result(app, "oracle_draft_adr", **{**adr, **bad})
    assert (local_repo / result["path"]).read_text() == content

    proposal = {
        "slug": "first",
        "category": "HARDEN",
        "target_gap_id": "AC-01",
        "estimated_loc": 300,
        "new_core_deps": 0,
        "rationale": "Compare stable retry evidence",
    }
    for bad in (
        {"category": "APPLY"},
        {"estimated_loc": 301},
        {"estimated_loc": True},
        {"new_core_deps": 1},
        {"new_core_deps": False},
        {"target_gap_id": "AC-02"},
        {"slug": "a/b"},
        {"rationale": "postgresql://foo:pass@localhost/secret"},
    ):
        with pytest.raises(ToolError):
            await _result(app, "oracle_propose_refactor_plan", **{**proposal, **bad})
    for slug in ("first", "second", "third"):
        saved = await _result(app, "oracle_propose_refactor_plan", **{**proposal, "slug": slug})
        assert saved["path"].startswith("reports/proposals/")
        assert (
            json.loads((local_repo / saved["path"]).read_bytes())["status"]
            == "DRAFT_REVIEW_REQUIRED"
        )
    with pytest.raises(ToolError):
        await _result(app, "oracle_propose_refactor_plan", **{**proposal, "slug": "fourth"})
    assert len(list((local_repo / "reports/proposals").glob("*.json"))) == 3

    secret = "café-not-a-real-key"
    monkeypatch.setenv("LLM_KEY", secret)
    directory = local_repo / "reports/health"
    directory.mkdir()
    (directory / "latest.json").write_text(
        json.dumps(
            {
                "schema_version": "oracle.health.v1",
                "message": secret,
                "database_password": "duck",
                "url": "postgresql://a:private@fixture/db",
            }
        )
    )
    response = json.dumps(await _result(app, "oracle_health_snapshot"), ensure_ascii=False)
    assert "REDACTED" in response and not any(s in response for s in (secret, "duck", "a:private"))


async def test_writes_and_reads_refuse_symlinked_directories(local_repo: Path) -> None:
    out = local_repo / "outside"
    out.mkdir()
    (local_repo / "docs/ADR/drafts").symlink_to(out, target_is_directory=True)
    reports = local_repo / "reports"
    reports.symlink_to(out, target_is_directory=True)
    (out / "health").mkdir()
    (out / "health/latest.json").write_text('{"schema_version":"oracle.health.v1"}')
    app = server.create_server(local_repo)
    assert (await _result(app, "oracle_health_snapshot"))["status"] == "UNAVAILABLE"
    with pytest.raises(ToolError):
        await _result(
            app,
            "oracle_draft_adr",
            slug="name",
            title="Title",
            context="Context",
            decision="Decision",
        )
    with pytest.raises(ToolError):
        await _result(
            app,
            "oracle_propose_refactor_plan",
            slug="name",
            category="PRUNE",
            target_gap_id="AC-01",
            estimated_loc=2,
            new_core_deps=0,
            rationale="Not permitted",
        )
    assert not list(out.glob("*.md")) and not (out / "proposals").exists()


async def test_intel_uses_only_the_reader_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    connect = AsyncMock(side_effect=AssertionError("Must not connect without reader"))
    monkeypatch.setattr(asyncpg, "connect", connect)
    monkeypatch.delenv("ORACLE_PAPER_READ_DSN", raising=False)
    monkeypatch.setenv("ORACLE_PAPER_POSTGRES_DSN", "writer-should-not-be-seen")
    app = server.create_server()
    assert (await _result(app, "oracle_intel_status"))["decisions"] is None
    connect.assert_not_awaited()
    calls = []

    @asynccontextmanager
    async def reader(dsn: str) -> AsyncIterator:
        calls.append(dsn)
        yield FakeConnection()

    class FakeConnection:
        async def fetchrow(self, sql: str) -> dict:
            assert sql.strip().startswith("SELECT") and "FROM intel_shadow.decisions" in sql
            return {"decisions": 0, "last_received_ns": None, "quarantine": 0}

    monkeypatch.setattr(server, "reader_connection", reader)
    monkeypatch.setenv("ORACLE_PAPER_READ_DSN", "postgresql://reader:synthetic@reader.invalid/db")
    report = await _result(app, "oracle_intel_status")
    assert len(calls) == 1 and calls[0] == os.environ["ORACLE_PAPER_READ_DSN"]
    assert report == {
        "status": "AVAILABLE",
        "decisions": 0,
        "last_received_ns": None,
        "quarantine": 0,
        "advisory_multiplier": 1.0,
    }


async def test_stdio_entrypoint_handshake(tmp_path: Path) -> None:
    command = Path(sys.executable).with_name("oracle-mcp")
    assert command.is_file()
    params = StdioServerParameters(
        command=str(command),
        args=["--transport", "stdio"],
        cwd=str(tmp_path),
        env={"UV_NO_ENV_FILE": "1", "PYTHON_DOTENV_DISABLED": "1", "ORACLE_PAPER_READ_DSN": ""},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        assert {tool.name for tool in (await session.list_tools()).tools} == TOOLS
        result = (await session.call_tool("oracle_ac_matrix", {})).structuredContent
        assert result and len(result["criteria"]) == 9 and result["promotion"] == "DISABLED"


async def test_sse_needs_bearer_on_both_routes() -> None:
    app = server.create_server()
    assert (
        app.settings.host == "127.0.0.1"
        and app.settings.transport_security.enable_dns_rebinding_protection
    )
    with pytest.raises(ValueError, match="ORACLE_MCP_SSE_TOKEN"):
        server.sse_application(app, "")
    token = "fixture-not-a-real-sse-token"
    transport = httpx.ASGITransport(app=server.sse_application(app, token))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as client:
        assert (await client.get("/sse")).status_code == 401
        assert (await client.post("/messages/")).status_code == 401
        # Auth succeeds and the protocol handler rejects the missing session id.
        response = await client.post("/messages/", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 400


async def test_sse_handshake_over_private_ephemeral_loopback() -> None:
    token = "fixture-token-private-loopback"
    with socket(AF_INET, SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        app = server.sse_application(server.create_server(port=port), token)
        worker = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        )
        background = asyncio.create_task(worker.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not worker.started:
                    if background.done():
                        await background
                        pytest.fail("The SSE test server did not start")
                    await asyncio.sleep(0.01)
                async with (
                    sse_client(
                        f"http://127.0.0.1:{port}/sse", headers={"Authorization": f"Bearer {token}"}
                    ) as (read, write),
                    ClientSession(read, write) as session,
                ):
                    await session.initialize()
                    assert {tool.name for tool in (await session.list_tools()).tools} == TOOLS
        finally:
            worker.should_exit = True
            await asyncio.wait_for(background, timeout=5)
