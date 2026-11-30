"""Transactional, append-only PostgreSQL storage for the Intel observer."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict, dataclass
from enum import StrEnum
from hashlib import sha256
from typing import Protocol
from uuid import UUID

import asyncpg
from intel_contracts import canonical_bytes

from .contracts import ReceivedSignal
from .gate import AdvisoryAction, AdvisoryDecision, ConfluenceStatus, IntelAdvisoryGate
from .reader import _role_check_sql

_PG_TIMEOUT_S = 5.0
_WRITER_ROLE_SQL = _role_check_sql(writer=True)
_FORCE_DURABLE_COMMIT = "SET LOCAL synchronous_commit = 'on'"
_LOCK_SIGNAL = "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended($1, 0))"
_SAME_REVISION = """
SELECT raw_sha256, signal_json::text AS signal_json FROM intel_shadow.decisions
WHERE signal_id = $1 AND revision = $2
"""
_LATEST_REVISION = """
SELECT revision FROM intel_shadow.decisions WHERE signal_id = $1
ORDER BY revision DESC LIMIT 1
"""
_INSERT_DECISION = """
INSERT INTO intel_shadow.decisions (
    signal_id, revision, ts_event_ns, ts_ingest_ns, ts_triaged_ns, ts_published_ns,
    ts_received_ns, decision_time_ns, expires_at_ns, action, confluence_status,
    confidence, advisory_multiplier, quote_synthetic, reasons_json, assets_json,
    raw_sha256, signal_json
) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18)
ON CONFLICT (signal_id, revision) DO NOTHING
RETURNING revision
"""
_INSERT_QUARANTINE = """
INSERT INTO intel_shadow.quarantine (subject, ts_received_ns, reason, payload_head, payload_sha256)
VALUES ($1,$2,$3,$4,$5)
ON CONFLICT (subject, payload_sha256) DO NOTHING
RETURNING quarantine_id
"""


class WriterRoleError(RuntimeError):
    """Missing Intel append grants or an unsafe PostgreSQL writer identity."""


class PersistOutcome(StrEnum):
    DECISION = "decision"
    DUPLICATE = "duplicate"
    DUPLICATE_EQUIVALENT = "duplicate_equivalent"
    STALE_REVISION = "stale_revision"
    HASH_MISMATCH = "same_revision_hash_mismatch"
    POISON = "poison"
    DUPLICATE_POISON = "duplicate_poison"


@dataclass(frozen=True, slots=True)
class PersistResult:
    outcome: PersistOutcome
    decision: AdvisoryDecision | None = None
    quarantine_inserted: bool = False

    @property
    def terminate(self) -> bool:
        return self.outcome in {
            PersistOutcome.POISON,
            PersistOutcome.DUPLICATE_POISON,
            PersistOutcome.HASH_MISMATCH,
        }


class ShadowRepository(Protocol):
    """Returning successfully means the disposition has been durably committed."""

    async def persist_signal(
        self, received: ReceivedSignal, *, subject: str, clock_ns: Callable[[], int]
    ) -> PersistResult: ...

    async def quarantine(
        self, payload: bytes, *, subject: str, ts_received_ns: int, reason: str
    ) -> PersistResult: ...


class _DatabaseConnection(Protocol):
    def transaction(self, *, isolation: str) -> AbstractAsyncContextManager[object]: ...

    async def execute(self, query: str, *args: object) -> str: ...

    async def fetchrow(self, query: str, *args: object) -> Mapping[str, object] | None: ...

    async def fetchval(self, query: str, *args: object) -> object: ...


class _DatabasePool(Protocol):
    def acquire(self, *, timeout: float) -> AbstractAsyncContextManager[_DatabaseConnection]: ...

    async def close(self) -> None: ...


async def _verify_writer(conn: _DatabaseConnection) -> None:
    if await conn.fetchval(_WRITER_ROLE_SQL) is not True:
        raise WriterRoleError("Intel persistence requires a dedicated append-only database role")


class PostgresShadowRepository:
    def __init__(self, pool: _DatabasePool, *, gate: IntelAdvisoryGate | None = None) -> None:
        self._pool = pool
        self._gate = gate if gate is not None else IntelAdvisoryGate()

    @classmethod
    async def create(cls, dsn: str) -> PostgresShadowRepository:
        pool = await asyncpg.create_pool(
            dsn=dsn,
            min_size=1,
            max_size=4,
            timeout=_PG_TIMEOUT_S,
            command_timeout=_PG_TIMEOUT_S,
            server_settings={"search_path": "pg_catalog", "row_security": "off"},
        )
        try:
            async with pool.acquire(timeout=_PG_TIMEOUT_S) as conn:
                await _verify_writer(conn)
        except BaseException:
            pool.terminate()
            raise
        return cls(pool)

    async def close(self) -> None:
        await self._pool.close()

    async def persist_signal(
        self, received: ReceivedSignal, *, subject: str, clock_ns: Callable[[], int]
    ) -> PersistResult:
        """Classify and persist under a per-signal lock with no cache or expiry-based dedup.

        Same revision and same canonical JSON is a no-op even if the wire was
        re-encoded. Different canonical content for the same revision is poison.
        First receipt/decision and raw hash are never overwritten. All writers
        must acquire the per-signal xact lock before reading or inserting revisions.
        """
        signal = received.signal
        signal_id = UUID(signal.signal_id)
        # asyncpg awaits COMMIT on normal context exit (including early
        # returns); statement or commit failures propagate to the runner.
        async with (
            self._pool.acquire(timeout=_PG_TIMEOUT_S) as conn,
            conn.transaction(isolation="read_committed"),
        ):
            # Check on the connection doing the write, not just at startup:
            # a pooled connection or its grants can change during a soak.
            await _verify_writer(conn)
            await conn.execute(_FORCE_DURABLE_COMMIT)
            await conn.execute(_LOCK_SIGNAL, f"oracle:intel_shadow:{signal.signal_id}")
            existing = await conn.fetchrow(_SAME_REVISION, signal_id, signal.revision)
            if existing is not None:
                return await self._existing(conn, existing, received, subject)
            latest = await conn.fetchval(_LATEST_REVISION, signal_id)
            if latest is not None and not isinstance(latest, int):
                raise RuntimeError("Unexpected revision type in Intel decisions")
            decision_time_ns = clock_ns()
            if decision_time_ns < received.ts_received_ns:
                # Never invent a corrected wall-clock value or acknowledge a
                # disposition that couldn't be timed reliably.
                raise RuntimeError("Intel decision clock regressed after receipt")
            if latest is not None and signal.revision < latest:
                outcome = PersistOutcome.STALE_REVISION
                decision = AdvisoryDecision(
                    AdvisoryAction.IGNORED_STALE_REVISION,
                    ConfluenceStatus.NOT_EVALUATED,
                    0.0,
                    decision_time_ns,
                    ("older_than_persisted_revision", f"latest_revision:{latest}"),
                )
            else:
                outcome = PersistOutcome.DECISION
                decision = self._gate.evaluate(signal, decision_time_ns=decision_time_ns)
            inserted = await conn.fetchval(
                _INSERT_DECISION,
                signal_id,
                signal.revision,
                signal.ts_event_ns,
                signal.ts_ingest_ns,
                signal.ts_triaged_ns,
                signal.ts_published_ns,
                received.ts_received_ns,
                decision.decision_time_ns,
                signal.expires_at_ns,
                decision.action.value,
                decision.confluence_status.value,
                decision.confidence,
                decision.advisory_multiplier,
                received.quote_synthetic,
                canonical_bytes(decision.reasons).decode("utf-8"),
                canonical_bytes([asdict(asset) for asset in decision.assets]).decode("utf-8"),
                received.raw_sha256,
                received.signal_json,
            )
            if inserted is not None:
                return PersistResult(outcome, decision)
            # Defensive if an unsupported external writer raced this insert.
            existing = await conn.fetchrow(_SAME_REVISION, signal_id, signal.revision)
            if existing is None:
                raise RuntimeError("Conflicting Intel revision is not readable")
            return await self._existing(conn, existing, received, subject)

    async def quarantine(
        self, payload: bytes, *, subject: str, ts_received_ns: int, reason: str
    ) -> PersistResult:
        async with (
            self._pool.acquire(timeout=_PG_TIMEOUT_S) as conn,
            conn.transaction(isolation="read_committed"),
        ):
            await _verify_writer(conn)
            await conn.execute(_FORCE_DURABLE_COMMIT)
            inserted = await self._quarantine_row(
                conn, payload[:512], subject, ts_received_ns, reason, sha256(payload).hexdigest()
            )
        outcome = PersistOutcome.POISON if inserted else PersistOutcome.DUPLICATE_POISON
        return PersistResult(outcome, quarantine_inserted=inserted)

    async def _existing(
        self,
        conn: _DatabaseConnection,
        existing: Mapping[str, object],
        received: ReceivedSignal,
        subject: str,
    ) -> PersistResult:
        if existing["raw_sha256"] == received.raw_sha256:
            return PersistResult(PersistOutcome.DUPLICATE)
        if existing["signal_json"] == received.signal_json:
            return PersistResult(PersistOutcome.DUPLICATE_EQUIVALENT)
        inserted = await self._quarantine_row(
            conn,
            received.payload_head,
            subject,
            received.ts_received_ns,
            "same_revision_hash_mismatch",
            received.raw_sha256,
        )
        return PersistResult(PersistOutcome.HASH_MISMATCH, quarantine_inserted=inserted)

    @staticmethod
    async def _quarantine_row(
        conn: _DatabaseConnection,
        payload_head: bytes,
        subject: str,
        ts_received_ns: int,
        reason: str,
        payload_sha256: str,
    ) -> bool:
        return (
            await conn.fetchval(
                _INSERT_QUARANTINE, subject, ts_received_ns, reason, payload_head, payload_sha256
            )
            is not None
        )
