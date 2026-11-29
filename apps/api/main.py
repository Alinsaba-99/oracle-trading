"""Oracle Dashboard API — FastAPI application composition root."""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from apps.api.config import APISettings, verify_auth_bind_safety
from apps.api.routers import build_router
from apps.api.services.intel_service import IntelReadService
from apps.api.services.paper_service import PAPER_READ_ERRORS, PaperReader
from core.auth import load_api_key_roles
from core.domain.guard import check_credential_isolation, current_mode, guard
from core.domain.mode import OracleMode

logger = logging.getLogger(__name__)


class SafeJSONEncoder:
    """Replace non-finite research metrics with JSON null."""

    @staticmethod
    def clean(obj: Any) -> Any:
        if isinstance(obj, float) and not math.isfinite(obj):
            return None
        if isinstance(obj, dict):
            return {k: SafeJSONEncoder.clean(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [SafeJSONEncoder.clean(v) for v in obj]
        return obj


class SafeJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return super().render(SafeJSONEncoder.clean(content))


def create_app(settings: APISettings | None = None) -> FastAPI:
    settings = settings if settings is not None else APISettings()
    mode = current_mode()
    if mode is not OracleMode.PAPER:
        guard(mode)
    if mode not in {OracleMode.RESEARCH, OracleMode.REPLAY, OracleMode.PAPER}:
        raise SystemExit("This API does not serve shadow, evaluation or funded accounts")
    if mode is OracleMode.PAPER and check_credential_isolation():
        raise SystemExit("Higher-authority credentials are forbidden in the paper API")

    # PAPER is a read-only projection here. It requires HTTP principals and a
    # read-only DSN, never the execution process's paper key or writer DSN.
    roles = load_api_key_roles(primary_key=settings.api_key)
    verify_auth_bind_safety(settings, authenticated=bool(roles))
    if mode is OracleMode.PAPER and not roles:
        raise SystemExit("At least one API key is required for the paper API")
    if not roles:
        logger.warning("API authentication is disabled in the selected development profile")

    reader = PaperReader(settings.paper_read_dsn.strip(), settings.paper_account_id.strip())
    intel_service = IntelReadService(
        questdb_url=getattr(settings, "intel_questdb_url", "http://127.0.0.1:9000"),
        nats_monitor_url=getattr(settings, "intel_nats_monitor_url", "http://127.0.0.1:8222"),
        shadow_log_path=getattr(
            settings, "intel_shadow_log_path", "logs/intel_shadow/decisions.jsonl"
        ),
        runner_state_path=getattr(
            settings, "intel_runner_state_path", "../oracle-intel/.ig0/live/runner-state.json"
        ),
        autopilot_status_path=getattr(
            settings, "intel_autopilot_status_path", "docs/ORACLE_AUTOPILOT_STATUS.md"
        ),
    )
    interactive_docs = not roles and not settings.is_production and mode is not OracleMode.PAPER
    app = FastAPI(
        title="Oracle Dashboard API",
        version="0.1.0",
        docs_url="/api/docs" if interactive_docs else None,
        openapi_url="/api/openapi.json" if interactive_docs else None,
        redoc_url="/api/redoc" if interactive_docs else None,
        default_response_class=SafeJSONResponse,
    )
    app.state.api_key_roles = roles
    app.state.allow_keyless_dev = not settings.is_production and mode is not OracleMode.PAPER
    app.state.paper_reader = reader
    app.state.intel_service = intel_service
    app.state.requests_total = 0
    app.state.paper_probes_ok = 0
    app.state.paper_probes_failed = 0

    # This is a development convenience, not an authentication boundary.
    if settings.debug and mode is not OracleMode.PAPER:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.middleware("http")
    async def observe_response(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        app.state.requests_total += 1
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if request.url.path.startswith(("/api/v1/paper/", "/api/v1/intel/")):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "oracle-api"}

    @app.get("/api/ready")
    async def ready() -> JSONResponse:
        """Check serving readiness, not strategy or permission to trade."""
        available = True
        if mode is OracleMode.PAPER:
            try:
                # Opening the repository verifies migrations and reconciles this account.
                async with reader.repository():
                    pass
            except PAPER_READ_ERRORS:
                app.state.paper_probes_failed += 1
                available = False
            else:
                app.state.paper_probes_ok += 1
        return JSONResponse(
            {
                "status": "ok" if available else "unavailable",
                "service": "oracle-api",
                "mode": mode.value,
            },
            status_code=200 if available else 503,
        )

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        """Expose process-local counters without account identifiers or values."""
        return PlainTextResponse(
            "# HELP oracle_api_requests_total Requests received by this API process\n"
            "# TYPE oracle_api_requests_total counter\n"
            f"oracle_api_requests_total {app.state.requests_total}\n"
            "# HELP oracle_api_up API process is responding\n"
            "# TYPE oracle_api_up gauge\n"
            "oracle_api_up 1\n"
            "# HELP oracle_api_paper_probe_total Paper read-model readiness probes\n"
            "# TYPE oracle_api_paper_probe_total counter\n"
            f'oracle_api_paper_probe_total{{result="ok"}} {app.state.paper_probes_ok}\n'
            f'oracle_api_paper_probe_total{{result="failed"}} {app.state.paper_probes_failed}\n',
            media_type="text/plain; version=0.0.4",
        )

    app.include_router(build_router(paper_mode=mode is OracleMode.PAPER))

    frontend_dist = Path(__file__).resolve().parent.parent / "dashboard" / "dist"
    if (frontend_dist / "index.html").is_file():

        def spa_index() -> FileResponse:
            return FileResponse(frontend_dist / "index.html")

        for path in ("/", "/paper", "/trades", "/ga", "/intel"):
            app.add_api_route(path, spa_index, include_in_schema=False)
        if (frontend_dist / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=frontend_dist / "assets"), name="assets")
    return app


app = create_app()


def run() -> None:
    """Launch the API via ``uv run --frozen python -m apps.api.main``."""
    import uvicorn

    settings = APISettings()
    uvicorn.run("apps.api.main:app", host=settings.host, port=settings.port, reload=settings.debug)


if __name__ == "__main__":
    run()
