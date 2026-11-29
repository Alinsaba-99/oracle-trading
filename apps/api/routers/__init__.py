"""Select the API surface for the process's immutable operating mode."""

from fastapi import APIRouter, Depends

from apps.api.auth import require_permission


def build_router(*, paper_mode: bool) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    if paper_mode:
        from . import paper

        router.include_router(paper.router)
        return router

    from . import ga, intel, intelligence, performance, stream, trades

    router.include_router(
        performance.router, dependencies=[Depends(require_permission("performance", "read"))]
    )
    router.include_router(ga.router, dependencies=[Depends(require_permission("ga_runs", "read"))])
    router.include_router(trades.router)
    router.include_router(
        stream.router, dependencies=[Depends(require_permission("positions", "read"))]
    )
    router.include_router(
        intelligence.router, dependencies=[Depends(require_permission("intelligence", "write"))]
    )
    router.include_router(intel.router)
    return router
