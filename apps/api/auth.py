"""FastAPI dependencies for authenticated, resource-scoped API requests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from core.auth import Role, identify_api_key, role_allows


def authenticate(request: Request) -> Role | None:
    roles = request.app.state.api_key_roles
    if not roles and request.app.state.allow_keyless_dev:
        return None
    role = identify_api_key(request.headers.get("X-API-Key", ""), roles)
    if role is None:
        raise HTTPException(401, "Invalid or missing X-API-Key")
    return role


Principal = Annotated[Role | None, Depends(authenticate)]


def require_permission(
    resource: str, action: str, *, allow_keyless_dev: bool = True
) -> Callable[[Role | None], None]:
    """Enforce a declared permission before the endpoint touches its data store."""

    def check(role: Principal) -> None:
        if role is None:
            if allow_keyless_dev:
                return
            raise HTTPException(401, "API key required")
        if not role_allows(role, resource, action):
            raise HTTPException(403, "Forbidden")

    return check
