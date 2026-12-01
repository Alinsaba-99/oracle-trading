"""Ten typed, bounded local tools; no trading or arbitrary execution capability."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
from dataclasses import asdict
from datetime import date
from hmac import compare_digest
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, StrictInt, StringConstraints
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from analytics.research.registry import DEFAULT_REGISTRY, ResearchArtifactRegistry, TestKind
from apps.mcp.drafts import DraftRefusedError, read_snapshot, save_draft
from audit.radar import is_verified_gap
from audit.repo_health import ROOT, ac_matrix, import_graph
from audit.verification import Verification, run_check
from core.config.storage import PostgresDsn, find_dsn
from intel_bridge.markout import DEFAULT_REPORT_PATH
from intel_bridge.reader import ReaderUnavailableError, reader_connection

type Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]
type Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2500)]
type QueryLimit = Annotated[StrictInt, Field(ge=1, le=200)]
type ProposalLoc = Annotated[StrictInt, Field(ge=1, le=300)]
type Gap = Annotated[str, StringConstraints(pattern=r"^(?:AC-0[1-9]|AUDIT-ORPHAN-BASELINE)$")]
_READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
_WRITE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
)
_DRAFT = "draft only; no code is changed, no trading mode can be enabled"


class OracleMCP(FastMCP):
    """Reject extra inputs and keep validation/storage/driver diagnostics out of results."""

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        tool = next((tool for tool in await self.list_tools() if tool.name == name), None)
        if tool is None or not isinstance(arguments, dict):
            raise ToolError("Unknown oracle tool")
        if set(arguments) - set(tool.inputSchema.get("properties", {})):
            raise ToolError("Unexpected tool argument")
        try:
            return await super().call_tool(name, arguments)
        except (ToolError, OSError, ValueError):
            raise ToolError("Oracle tool refused invalid input or unavailable evidence") from None


def _snapshot(root: Path, relative: str, schema: str) -> dict[str, Any]:
    try:
        report = read_snapshot(root, relative)
        if not isinstance(report, dict) or report.get("schema_version") != schema:
            raise ValueError("Unexpected report schema")
    except (OSError, ValueError, RecursionError):
        return {"status": "UNAVAILABLE", "report": None}
    return {"status": "AVAILABLE", "report": report}


def _secrets() -> tuple[str, ...]:
    return tuple(
        value
        for name, value in os.environ.items()
        if value
        and (name == "LLM_KEY" or re.search(r"(?:DSN|TOKEN|SECRET|PASSWORD|API_KEY)$", name))
    )


def _redact(value: object, secrets: tuple[str, ...]) -> object:
    if isinstance(value, str):
        # Drop key blocks entirely, including a malformed block without an end marker.
        if re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", value):
            return "[REDACTED]"
        for secret in sorted(set(secrets), key=lambda s: (-len(s), s)):
            value = value.replace(secret, "[REDACTED]")
        # Avoid publishing arbitrary URI credentials that were persisted in an artifact.
        value = re.sub(r"(?i)([a-z][a-z0-9+.-]*://)[^/\s]*@", r"\1[REDACTED]@", value)
        value = re.sub(r"(?i)(?:ghp_|github_pat_|sk-)[A-Za-z0-9_-]{8,}", "[REDACTED]", value)
        value = re.sub(
            r"(?i)(\b(?:api[_-]?key|password|token|secret)\s*[:=]\s*|\bBearer\s+)\S+",
            r"\1[REDACTED]",
            value,
        )
        return value
    if isinstance(value, list):
        return [_redact(item, secrets) for item in value]
    if isinstance(value, dict):
        return {
            _redact(k, secrets): "[REDACTED]"
            if re.fullmatch(r"(?i).*(?:password|secret|token|api[_-]?key|dsn)", k)
            else _redact(v, secrets)
            for k, v in value.items()
        }
    return value


def _redacted_report(value: dict[str, Any]) -> dict[str, Any]:
    redacted = _redact(value, _secrets())
    if not isinstance(redacted, dict):
        raise ToolError("Invalid report response")
    return redacted


def create_server(root: Path = ROOT, *, port: int = 8765) -> OracleMCP:
    server = OracleMCP(
        "oracle-mcp",
        host="127.0.0.1",
        port=port,
        max_request_body_size=64 * 1024,
        instructions="Read-only evidence and unreviewed local drafts; no trading authority.",
    )
    verification_lock = asyncio.Lock()

    @server.tool(annotations=_READ)
    def oracle_health_snapshot() -> dict[str, Any]:
        """Return the published deterministic health checkpoint, not live state."""
        return _redacted_report(_snapshot(root, "reports/health/latest.json", "oracle.health.v1"))

    @server.tool(annotations=_READ)
    def oracle_ac_matrix() -> dict[str, Any]:
        """Enumerate open promotion criteria with artifact hashes, without claiming approval."""
        return _redacted_report(ac_matrix(root))

    @server.tool(annotations=_READ)
    def oracle_import_graph() -> dict[str, Any]:
        """Read the static first-party import graph, no execution of imported modules."""
        return _redacted_report(import_graph(root))

    @server.tool(annotations=_READ)
    async def oracle_intel_status() -> dict[str, Any]:
        """Read only Intel decision/quarantine counts with the verified PostgreSQL reader."""
        unknown = {
            "status": "UNAVAILABLE",
            "decisions": None,
            "last_received_ns": None,
            "quarantine": None,
            "advisory_multiplier": 1.0,
        }
        try:
            async with reader_connection(find_dsn(PostgresDsn.PAPER_READER)) as conn:
                row = await conn.fetchrow("""SELECT count(*) AS decisions,
                    max(ts_received_ns) AS last_received_ns,
                    (SELECT count(*) FROM intel_shadow.quarantine) AS quarantine
                    FROM intel_shadow.decisions""")
            if row is None:
                return unknown
        except ReaderUnavailableError:
            return unknown
        return {**unknown, **dict(row), "status": "AVAILABLE"}

    @server.tool(annotations=_READ)
    def oracle_markout_report() -> dict[str, Any]:
        """Read precomputed markouts; there is no price fetch or database writer fallback."""
        result = _snapshot(root, DEFAULT_REPORT_PATH, "intel-markout-v2")
        report = result["report"]
        if report is not None:
            count = report.get("total_measured")
            if type(count) is not int or count < 0 or report.get("ok") is not (count > 0):
                return {"status": "HISTORICAL_OR_INVALID", "report": None}
        return _redacted_report(result)

    @server.tool(annotations=_READ)
    def oracle_research_query(
        test_kind: TestKind, hypothesis_id: Slug | None = None, limit: QueryLimit = 50
    ) -> dict[str, Any]:
        """Query at most 200 trials within exactly one kind (alpha or veto). No SQL input."""
        path = root / DEFAULT_REGISTRY
        rows = (
            None
            if path.is_symlink() or path.parent.is_symlink()
            else ResearchArtifactRegistry(path).list_trials(
                test_kind, hypothesis_id=hypothesis_id, limit=limit
            )
        )
        return _redacted_report(
            {
                "status": "UNAVAILABLE" if rows is None else "AVAILABLE",
                "test_kind": test_kind,
                "trials": [asdict(row) for row in rows] if rows is not None else None,
            }
        )

    @server.tool(annotations=_READ)
    def oracle_radar_deltas(
        date_utc: Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")],
    ) -> dict[str, Any]:
        """Read structural GitHub metadata already reviewed by the radar; no network request."""
        day = date.fromisoformat(date_utc).isoformat()
        return _redacted_report(
            _snapshot(root, f"reports/radar/{day}-deltas.json", "oracle.radar.v1")
        )

    @server.tool(annotations=_WRITE)
    async def oracle_run_verification(check: Verification) -> dict[str, Any]:
        """Run one fixed local check in a private network namespace; returns only status/counts."""
        if verification_lock.locked():
            return {"check": check.value, "status": "BUSY", "exit_code": None, "counts": {}}
        async with verification_lock:
            return dict(await asyncio.to_thread(run_check, root, check, isolate=True))

    @server.tool(annotations=_WRITE)
    def oracle_draft_adr(slug: Slug, title: Text, context: Text, decision: Text) -> dict[str, str]:
        """Write a new human-review ADR draft, never an accepted decision or overwrite."""
        try:
            path = save_draft(
                root,
                slug,
                proposal=False,
                secrets=_secrets(),
                text=f"# {title}\n\n**DRAFT — review required**\n\n"
                f"## Context\n{context}\n\n## Proposed decision\n{decision}\n",
            )
        except DraftRefusedError as exc:
            raise ToolError(str(exc)) from None
        return {"path": path, "status": _DRAFT}

    @server.tool(annotations=_WRITE)
    def oracle_propose_refactor_plan(
        slug: Slug,
        category: Literal["PRUNE", "HARDEN", "EXTRACT"],
        target_gap_id: Gap,
        estimated_loc: ProposalLoc,
        new_core_deps: Annotated[StrictInt, Field(ge=0, le=0)],
        rationale: Text,
    ) -> dict[str, str]:
        """Write an unreviewed plan for an open gap; <=300 LOC, no new core deps, 3/week."""
        if not is_verified_gap(root, target_gap_id):
            raise ToolError("No independently verifiable open gap")
        try:
            path = save_draft(
                root,
                slug,
                proposal=True,
                secrets=_secrets(),
                text=json.dumps(
                    {
                        "category": category,
                        "target_gap_id": target_gap_id,
                        "estimated_loc": estimated_loc,
                        "new_core_deps": new_core_deps,
                        "rationale": rationale,
                    },
                    ensure_ascii=False,
                ),
            )
        except DraftRefusedError as exc:
            raise ToolError(str(exc)) from None
        return {"path": path, "status": _DRAFT}

    return server


def sse_application(server: OracleMCP, token: str) -> ASGIApp:
    """Require a distinct bearer for both SSE streams and message posts."""
    if not re.fullmatch(r"[A-Za-z0-9_.~-]{24,256}", token):
        raise ValueError("SSE requires a private ORACLE_MCP_SSE_TOKEN")
    app = server.sse_app()
    expected = b"Bearer " + token.encode("ascii")

    async def authenticated(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            auth = [value for name, value in scope["headers"] if name == b"authorization"]
            if len(auth) != 1 or not compare_digest(auth[0], expected):
                await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(
                    scope, receive, send
                )
                return
        await app(scope, receive, send)

    return authenticated


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transport", choices=("stdio", "sse"), default="stdio")
    parser.add_argument("--port", type=int, default=8765, help="Loopback SSE port (never public)")
    args = parser.parse_args()
    if not 1025 <= args.port <= 65535:
        parser.error("SSE requires a port in 1025..65535")
    server = create_server(port=args.port)
    if args.transport == "stdio":
        server.run("stdio")
        return
    import uvicorn

    try:
        app = sse_application(server, os.environ.get("ORACLE_MCP_SSE_TOKEN", ""))
    except ValueError as exc:
        parser.error(str(exc))
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
