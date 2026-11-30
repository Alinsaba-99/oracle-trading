"""Read-only Intel Bridge control-plane endpoints."""

from __future__ import annotations

from typing import cast

from fastapi import APIRouter, Depends, Query, Request

from apps.api.auth import require_permission
from apps.api.services.intel_service import IntelReadService

router = APIRouter(prefix="/intel", tags=["intel"])


def _service(request: Request) -> IntelReadService:
    return cast(IntelReadService, request.app.state.intel_service)


@router.get("/health", dependencies=[Depends(require_permission("intel", "read"))])
async def health(request: Request) -> dict[str, object]:
    return await _service(request).health()


@router.get("/funnel", dependencies=[Depends(require_permission("intel", "read"))])
async def funnel(
    request: Request, window: str = Query("24h", pattern="^(1h|24h|7d)$")
) -> dict[str, object]:
    return await _service(request).funnel(window)


@router.get("/signals", dependencies=[Depends(require_permission("intel", "read"))])
async def signals(request: Request, limit: int = Query(50, ge=1, le=200)) -> dict[str, object]:
    return await _service(request).signals(limit)


@router.get("/markout", dependencies=[Depends(require_permission("intel", "read"))])
def markout(request: Request) -> dict[str, object]:
    return _service(request).markout()
