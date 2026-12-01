"""Read-only PostgreSQL connection shared by the Intel API and markout readers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Protocol

import asyncpg
import msgspec
from intel_contracts import ShockSignal, decode_as
from intel_contracts.vocab import HEX64_PATTERN

from .contracts import NEUTRAL_MULTIPLIER
from .gate import AdvisoryAction, AdvisoryAssetView, ConfluenceStatus

DECISION_COLUMNS = """
    signal_id::text AS signal_id, revision, ts_event_ns, ts_ingest_ns, ts_triaged_ns,
    ts_published_ns, ts_received_ns, decision_time_ns, expires_at_ns, action,
    confluence_status, confidence, advisory_multiplier, quote_synthetic, raw_sha256,
    reasons_json::text AS reasons_json, assets_json::text AS assets_json,
    signal_json::text AS signal_json
"""


class _PersistedDecision(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    signal_id: str
    revision: int
    ts_event_ns: int | None
    ts_ingest_ns: int
    ts_triaged_ns: int
    ts_published_ns: int
    ts_received_ns: int
    decision_time_ns: int
    expires_at_ns: int
    action: AdvisoryAction
    confluence_status: ConfluenceStatus
    confidence: float
    advisory_multiplier: float
    quote_synthetic: bool | None
    raw_sha256: str
    reasons_json: str
    assets_json: str
    signal_json: str


class StoredDecision(msgspec.Struct, frozen=True):
    signal: ShockSignal
    action: AdvisoryAction
    confluence_status: ConfluenceStatus
    ts_received_ns: int
    decision_time_ns: int
    quote_synthetic: bool | None
    advisory_multiplier: float
    confidence: float
    raw_sha256: str
    reasons: tuple[str, ...]
    assets: tuple[AdvisoryAssetView, ...]


def decode_decision_row(row: Mapping[str, object]) -> StoredDecision:
    """Validate the stored canonical wire bytes and the separately persisted verdict."""
    stored = msgspec.convert(row, type=_PersistedDecision, strict=True)
    signal = decode_as(stored.signal_json, ShockSignal, require_canonical=True)
    copies = (
        "signal_id",
        "revision",
        "ts_event_ns",
        "ts_ingest_ns",
        "ts_triaged_ns",
        "ts_published_ns",
        "expires_at_ns",
    )
    if any(getattr(stored, key) != getattr(signal, key) for key in copies):
        raise ValueError("Intel decision does not match its canonical signal")
    if (
        not 0 <= stored.ts_received_ns <= stored.decision_time_ns <= 2**63 - 1
        or not 0.0 <= stored.confidence <= 1.0
        or stored.advisory_multiplier != NEUTRAL_MULTIPLIER
        or HEX64_PATTERN.fullmatch(stored.raw_sha256) is None
    ):
        raise ValueError("Invalid persisted Intel decision metadata")
    reasons = msgspec.json.decode(stored.reasons_json, type=tuple[str, ...], strict=True)
    gate_views = msgspec.json.decode(
        stored.assets_json, type=tuple[AdvisoryAssetView, ...], strict=True
    )
    signal_keys = {(a.ticker, a.venue_track, a.hop) for a in signal.assets}
    view_keys = {(a.ticker, a.venue_track, a.hop) for a in gate_views}
    if len(view_keys) != len(gate_views) or not view_keys <= signal_keys:
        raise ValueError("Persisted Intel gate views do not match the signal assets")
    return StoredDecision(
        signal,
        stored.action,
        stored.confluence_status,
        stored.ts_received_ns,
        stored.decision_time_ns,
        stored.quote_synthetic,
        stored.advisory_multiplier,
        stored.confidence,
        stored.raw_sha256,
        reasons,
        gate_views,
    )


class ReaderUnavailableError(RuntimeError):
    """A configured read snapshot could not be opened or read safely."""


class ReaderRoleError(ReaderUnavailableError):
    """Missing Intel SELECT privileges or an unsafe, write-capable database role."""


class _ReaderConnection(Protocol):
    async def fetchval(self, query: str) -> object: ...


def _role_check_sql(*, writer: bool) -> str:
    """Use the same protected objects for the reader and the append-only writer."""
    return f"""
WITH policy AS (
    SELECT {"TRUE" if writer else "FALSE"} AS can_append
), reachable_roles AS (
    SELECT oid, rolname, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls
    FROM pg_catalog.pg_roles
    -- MEMBER is intentionally conservative: reject writer/owner membership even
    -- if its privileges are not inherited by default or SET ROLE is restricted.
    WHERE rolname IN (current_user, session_user)
       OR pg_catalog.pg_has_role(session_user, oid, 'MEMBER')
), db AS (
    SELECT oid, datdba FROM pg_catalog.pg_database WHERE datname = current_database()
), schemas AS (
    SELECT oid, nspowner, nspname FROM pg_catalog.pg_namespace
    WHERE nspname IN ('public', 'intel_shadow')
), protected_tables AS (
    SELECT c.oid, c.relowner, c.relkind, c.relacl, s.nspname
    FROM pg_catalog.pg_class AS c JOIN schemas AS s ON s.oid = c.relnamespace
    WHERE (s.nspname = 'intel_shadow' AND c.relname IN ('decisions', 'quarantine'))
       OR (s.nspname = 'public' AND c.relname IN (
            'accounts', 'orders', 'fills', 'positions', 'paper_cash_entries',
            'outbox', 'schema_migrations', 'account_snapshots'
       ))
), quarantine_sequence AS (
    SELECT c.oid, c.relowner
    FROM pg_catalog.pg_class AS c JOIN schemas AS s ON s.oid = c.relnamespace
    WHERE s.nspname = 'intel_shadow' AND c.relkind = 'S'
      AND c.relname = 'quarantine_quarantine_id_seq'
)
SELECT pg_catalog.current_setting('transaction_read_only') =
       CASE WHEN policy.can_append THEN 'off' ELSE 'on' END
   AND pg_catalog.has_database_privilege(current_user, db.oid, 'CONNECT')
   AND EXISTS (
       SELECT 1 FROM schemas
       WHERE nspname = 'intel_shadow' AND pg_catalog.has_schema_privilege(oid, 'USAGE')
   )
   AND (
       SELECT count(*) = 2 FROM protected_tables
       WHERE nspname = 'intel_shadow' AND relkind IN ('r', 'p')
         AND pg_catalog.has_table_privilege(oid, 'SELECT')
         AND (NOT policy.can_append OR pg_catalog.has_table_privilege(oid, 'INSERT'))
   )
   AND (NOT policy.can_append OR EXISTS (
       SELECT 1 FROM quarantine_sequence WHERE pg_catalog.has_sequence_privilege(oid, 'USAGE')
   ))
   AND NOT EXISTS (
       SELECT 1 FROM reachable_roles AS r
       WHERE r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls
          -- Reject global mutation privileges even before the paper tables exist.
          OR r.rolname IN (
              'pg_write_all_data', 'pg_maintain', 'pg_write_server_files',
              'pg_execute_server_program'
          )
          OR r.oid = db.datdba OR pg_catalog.has_database_privilege(r.oid, db.oid, 'CREATE')
          OR EXISTS (
              SELECT 1 FROM schemas AS s
              WHERE r.oid = s.nspowner OR pg_catalog.has_schema_privilege(r.oid, s.oid, 'CREATE')
          )
          OR EXISTS (
              SELECT 1 FROM protected_tables AS t
              WHERE r.oid = t.relowner
                 OR pg_catalog.has_table_privilege(
                     r.oid, t.oid, 'UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'
                 )
                 -- MAINTAIN was added in PostgreSQL 17. Check its ACL directly
                 -- so the same policy still runs on PostgreSQL 16.
                 OR EXISTS (
                     SELECT 1 FROM pg_catalog.aclexplode(t.relacl) AS grant_entry
                     WHERE grant_entry.privilege_type = 'MAINTAIN'
                       AND (grant_entry.grantee = 0 OR
                            pg_catalog.pg_has_role(r.oid, grant_entry.grantee, 'MEMBER'))
                 )
                 OR pg_catalog.has_any_column_privilege(r.oid, t.oid, 'UPDATE,REFERENCES')
                 OR ((t.nspname = 'public' OR NOT policy.can_append) AND (
                     pg_catalog.has_table_privilege(r.oid, t.oid, 'INSERT')
                     OR pg_catalog.has_any_column_privilege(r.oid, t.oid, 'INSERT')
                 ))
          )
          OR EXISTS (
              SELECT 1 FROM quarantine_sequence AS seq
              WHERE r.oid = seq.relowner
                 OR pg_catalog.has_sequence_privilege(r.oid, seq.oid, 'UPDATE')
                 OR (NOT policy.can_append AND
                     pg_catalog.has_sequence_privilege(r.oid, seq.oid, 'USAGE'))
          )
   )
FROM db CROSS JOIN policy
"""


_READER_ROLE_SQL = _role_check_sql(writer=False)


async def verify_reader(conn: _ReaderConnection) -> None:
    """Require a read-only transaction and Intel SELECT-only grants.

    Check the active transaction plus database/schema/table grants and ownership,
    including reachable roles and grants to PUBLIC. A missing migration fails closed.
    """
    if await conn.fetchval(_READER_ROLE_SQL) is not True:
        raise ReaderRoleError("Intel reads require a dedicated SELECT-only database role")


@asynccontextmanager
async def reader_connection(
    dsn: str | None, *, timeout_s: float = 5.0
) -> AsyncIterator[asyncpg.Connection]:
    """Open a bounded read-only snapshot using an explicit ORACLE_PAPER_READ_DSN.

    Callers supply only the reader DSN. Check the role on the same transaction
    that serves data; read-only mode is defense in depth, not a substitute for
    the grant check. Do not expose asyncpg's potentially sensitive diagnostics.
    """
    dsn = dsn.strip() if dsn else ""
    if not dsn:
        raise ReaderUnavailableError("ORACLE_PAPER_READ_DSN is not configured")
    try:
        async with asyncio.timeout(timeout_s):
            conn = await asyncpg.connect(
                dsn=dsn,
                timeout=timeout_s,
                command_timeout=timeout_s,
                server_settings={
                    "default_transaction_read_only": "on",
                    "search_path": "pg_catalog",
                    "row_security": "off",
                },
            )
            try:
                async with conn.transaction(isolation="repeatable_read", readonly=True):
                    await verify_reader(conn)
                    yield conn
            finally:
                # There is no write to flush; close even if a deadline/cancellation fired.
                conn.terminate()
    except (
        asyncpg.PostgresError,
        asyncpg.InterfaceError,
        asyncpg.InternalClientError,
        OSError,
        ValueError,
    ):
        raise ReaderUnavailableError("Intel PostgreSQL read unavailable") from None
