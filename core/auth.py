"""API Role-Based Access Control (RBAC) — scope-based authorization.

Defines roles and permissions for API endpoints.
Every API request must carry an API key that maps to a role.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from hmac import compare_digest


class Role(StrEnum):
    """General roles and separate, narrowly scoped operational roles."""

    READONLY = "readonly"
    """Can read data only. No trade operations."""

    RESEARCH = "research"
    """Can run analyses and backtests. No orders."""

    OPERATOR = "operator"
    """Can manage orders and positions. No account management."""

    ADMIN = "admin"
    """Full access including account management."""

    EMERGENCY = "emergency"
    """Can execute kill switch and flatten operations."""

    INTELLIGENCE = "intelligence"
    """Can publish observations but cannot read account data."""


@dataclass(frozen=True)
class Permission:
    """A single permission: resource + action."""

    resource: str
    action: str  # read, write, execute, admin


# ── Permission sets per role ────────────────────────────────────────

ROLE_PERMISSIONS: dict[Role, list[Permission]] = {
    Role.READONLY: [
        Permission("paper_account", "read"),
        Permission("performance", "read"),
        Permission("positions", "read"),
        Permission("trades", "read"),
        Permission("ga_runs", "read"),
        Permission("health", "read"),
        Permission("intel", "read"),
    ],
    Role.RESEARCH: [
        Permission("performance", "read"),
        Permission("positions", "read"),
        Permission("trades", "read"),
        Permission("ga_runs", "read"),
        Permission("ga_runs", "write"),
        Permission("backtest", "write"),
        Permission("health", "read"),
        Permission("intel", "read"),
    ],
    Role.OPERATOR: [
        Permission("paper_account", "read"),
        Permission("performance", "read"),
        Permission("positions", "read"),
        Permission("positions", "write"),
        Permission("trades", "read"),
        Permission("trades", "write"),
        Permission("orders", "read"),
        Permission("orders", "write"),
        Permission("ga_runs", "read"),
        Permission("health", "read"),
        Permission("intel", "read"),
    ],
    Role.ADMIN: [
        Permission("*", "*")  # Full access
    ],
    Role.EMERGENCY: [
        Permission("kill", "execute"),
        Permission("positions", "read"),
        Permission("health", "read"),
    ],
    Role.INTELLIGENCE: [Permission("intelligence", "write")],
}

# ── API key → role mapping ──────────────────────────────────────────
# In production, this should come from a secrets manager or database.
# For development, it's configured via environment variables.

# Format: ORACLE_API_KEY_ROLE_keyname=role
# Prefix: ORACLE_API_KEY_ROLE_
# Example: ORACLE_API_KEY_ROLE_ALICE=operator


def load_api_key_roles(
    *, primary_key: str | None = None, env: Mapping[str, str] | None = None
) -> dict[str, Role]:
    """Load a keyring without ever including key values in diagnostics."""
    source = os.environ if env is None else env
    roles: dict[str, Role] = {}
    prefix = "ORACLE_API_KEY_ROLE_"
    primary = source.get("ORACLE_API_KEY", "") if primary_key is None else primary_key
    if primary.strip():
        roles[primary] = Role.ADMIN

    for name, value in source.items():
        if not name.startswith(prefix):
            continue
        try:
            role = Role(value.strip().lower())
        except ValueError:
            raise ValueError("Invalid configured API role") from None
        key = source.get(f"ORACLE_API_KEY_{name[len(prefix) :]}", "")
        if not key.strip():
            raise ValueError("A configured API role has no key")
        if key in roles:
            raise ValueError("API keys must be distinct across principals")
        roles[key] = role
    return roles


class AuthorizationError(PermissionError):
    """Raised when an API request lacks required permissions."""


def identify_api_key(api_key: str, roles: Mapping[str, Role]) -> Role | None:
    """Authenticate a key without comparing directly or disclosing which key matched."""
    if not api_key:
        return None
    presented = api_key.encode()
    matched = None
    for configured_key, role in roles.items():
        if compare_digest(presented, configured_key.encode()):
            matched = role
    return matched


def role_allows(role: Role, resource: str, action: str) -> bool:
    return any(
        perm.resource in ("*", resource) and perm.action in ("*", action)
        for perm in ROLE_PERMISSIONS.get(role, [])
    )


def authorize(api_key: str, resource: str, action: str) -> Role:
    """Authenticate using the environment keyring and check a permission."""
    role = identify_api_key(api_key, load_api_key_roles())
    if role is None:
        raise AuthorizationError("Unknown or missing API key")
    if not role_allows(role, resource, action):
        raise AuthorizationError(f"Role '{role}' not authorized for '{action}' on '{resource}'")
    return role


_GENERAL_ROLES = (Role.READONLY, Role.RESEARCH, Role.OPERATOR)


def require_role(api_key: str, required_role: Role) -> Role:
    """Scoped service/emergency roles never inherit general-role authority."""
    role = identify_api_key(api_key, load_api_key_roles())
    if role is None:
        raise AuthorizationError("Unknown or missing API key")
    if role in (Role.ADMIN, required_role) or (
        role in _GENERAL_ROLES
        and required_role in _GENERAL_ROLES
        and _GENERAL_ROLES.index(role) >= _GENERAL_ROLES.index(required_role)
    ):
        return role
    raise AuthorizationError(f"API key has role '{role}' but '{required_role}' is required")
