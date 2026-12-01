"""Restart-safe AC-09 protocol for the disposable pending-order simulator only.

There is no broker submit/cancel method. Admission durably reserves an intent
before the simulator can see it; reconciliation consumes order observations.
All transitions and ledger writes share the PAPER account's PostgreSQL lock.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

import asyncpg

from core.domain.broker import BrokerFill
from core.domain.mode import OracleMode
from core.domain.promotion_manifest import (
    DISPOSABLE_BROKER,
    PromotionApproval,
    PromotionContext,
    PromotionManifest,
    canonical_sha256,
)
from core.paper_execution_repository import (
    PaperAccountTransaction,
    PaperExecutionRepository,
    PaperStateError,
)

type Role = Literal["champion", "challenger"]
type Side = Literal["buy", "sell"]
type BrokerStatus = Literal["PENDING", "FILLED", "CANCELLED", "REJECTED"]

_FIXTURE_DSN = re.compile(
    r"postgresql://oracle_paper_writer:fixture-(?P<run>[0-9a-f]{24})"
    r"@127\.0\.0\.1:(?P<port>[0-9]{4,5})/oracle_test_(?P=run)"
)


@dataclass(frozen=True)
class RolloutIntent:
    intent_id: UUID
    client_order_id: str
    strategy_id: str
    rollout_role: Role
    instrument_id: str
    side: Side
    quantity: Decimal


@dataclass(frozen=True)
class BrokerObservation:
    client_order_id: str
    broker_order_id: str
    instrument_id: str
    side: Side
    quantity: Decimal
    status: BrokerStatus
    fill: BrokerFill | None = None


@dataclass(frozen=True)
class BrokerSnapshot:
    account_id: UUID
    orders: tuple[BrokerObservation, ...]


class RollbackController:
    def __init__(
        self, repository: PaperExecutionRepository, approvals: Mapping[str, PromotionApproval]
    ) -> None:
        self._repository = repository
        self._approvals = dict(approvals)

    @classmethod
    @asynccontextmanager
    async def open_disposable(
        cls, *, dsn: str, account_id: UUID, approvals: Mapping[str, PromotionApproval]
    ) -> AsyncIterator[RollbackController]:
        match = _FIXTURE_DSN.fullmatch(dsn)
        if not match or not 1024 < int(match["port"]) <= 65535 or int(match["port"]) == 5432:
            raise PaperStateError("Rollback requires the disposable simulator database")
        repo = await PaperExecutionRepository.create(
            dsn=dsn, account_id=str(account_id), rollout_only=True
        )
        try:
            yield cls(repo, approvals)
        finally:
            await repo.close()

    @staticmethod
    def supports_manifest(manifest: PromotionManifest) -> bool:
        return manifest.mode is OracleMode.PAPER and manifest.broker == DISPOSABLE_BROKER

    def _require_account(self, account_id: UUID) -> None:
        if account_id != self._repository.account_id:
            raise PaperStateError("Rollback controller is scoped to one paper account")

    def _authorized(
        self,
        manifest: PromotionManifest,
        runtime: PromotionContext,
        state: asyncpg.Record,
        role: Role,
    ) -> bool:
        now = datetime.now(UTC)
        approval = self._approvals.get(state[f"{role}_manifest_digest"])
        return (
            approval is not None
            and self.supports_manifest(manifest)
            and manifest.account_id == str(self._repository.account_id)
            and manifest.strategy_id == state[f"{role}_id"]
            and manifest.manifest_digest == state[f"{role}_manifest_digest"]
            and manifest.time_window.contains(now)
            and approval.approves(manifest, at=now)
            and manifest.matches(runtime)
        )

    async def admit_intent(
        self, intent: RolloutIntent, manifest: PromotionManifest, runtime: PromotionContext
    ) -> bool:
        """Reserve once before simulation; denied/duplicate intents write no orders."""
        account = self._repository.account_id
        async with self._repository.rollout_transaction() as (conn, ledger, state):
            role = {"CHALLENGER_ACTIVE": "challenger", "CHAMPION_ONLY": "champion"}.get(
                state["state"]
            )
            if (
                role != intent.rollout_role
                or intent.strategy_id != state[f"{intent.rollout_role}_id"]
            ):
                return False
            if not self._authorized(manifest, runtime, state, intent.rollout_role):
                await _pause(conn, account, "manifest_invalid")
                return False
            qty = intent.quantity
            if (
                intent.instrument_id not in manifest.instruments
                or intent.side not in {"buy", "sell"}
                or not intent.client_order_id.strip()
                or len(intent.client_order_id) > 128
                or not qty.is_finite()
                or not 0 < qty < Decimal("1000000000000")
                or qty != qty.quantize(Decimal("0.00000001"))
            ):
                return False
            if not await _ledger_clean(ledger):
                await _pause(conn, account, "ledger_drift")
                return False
            inserted = await conn.fetchval(
                """INSERT INTO public.inflight_orders (
                       intent_id,account_id,client_order_id,strategy_id,rollout_role,
                       instrument_id,side,quantity,state
                   ) SELECT $1,$2,$3,$4,$5,$6,$7,$8,'UNKNOWN'
                     WHERE NOT EXISTS (
                         SELECT 1 FROM public.orders WHERE account_id=$2 AND client_order_id=$3
                     ) ON CONFLICT DO NOTHING RETURNING true""",
                intent.intent_id,
                account,
                intent.client_order_id,
                intent.strategy_id,
                intent.rollout_role,
                intent.instrument_id,
                intent.side,
                qty,
            )
            if (
                inserted is True
                and role == "champion"
                and state["blocked_at"]
                and not state["resumed_at"]
            ):
                # The transition alone is not t_safe_resume: an intent must commit.
                await conn.execute(
                    """UPDATE public.promotion_rollout_state
                       SET resumed_at=clock_timestamp(),updated_at=clock_timestamp()
                       WHERE account_id=$1""",
                    account,
                )
            return inserted is True

    async def initiate_rollback(self, account_id: UUID) -> bool:
        """After commit, no new challenger intents can pass the admission lock."""
        self._require_account(account_id)
        async with self._repository.rollout_transaction() as (conn, _, state):
            if state["state"] != "CHALLENGER_ACTIVE":
                return False
            await conn.execute(
                """UPDATE public.promotion_rollout_state
                   SET state='DRAINING_CHALLENGER',blocked_at=clock_timestamp(),
                       resumed_at=NULL,updated_at=clock_timestamp()
                   WHERE account_id=$1""",
                account_id,
            )
            return True

    async def reconcile_inflight(self, account_id: UUID, broker_snapshot: BrokerSnapshot) -> int:
        """Resolve snapshot matches only; unknown/missing truth never implies cancellation."""
        self._require_account(account_id)
        if broker_snapshot.account_id != account_id:
            raise PaperStateError("Broker snapshot belongs to another account")
        by_client = {order.client_order_id: order for order in broker_snapshot.orders}
        if len(by_client) != len(broker_snapshot.orders) or len(by_client) != len(
            {order.broker_order_id for order in broker_snapshot.orders}
        ):
            raise PaperStateError("Broker snapshot identities are ambiguous")
        async with self._repository.rollout_transaction() as (conn, ledger, _):
            if not await _ledger_clean(ledger):
                await _pause(conn, account_id, "ledger_drift")
                return 0
            rows = await conn.fetch(
                """SELECT * FROM public.inflight_orders WHERE account_id=$1
                   AND state IN ('PENDING','UNKNOWN') ORDER BY created_at,intent_id""",
                account_id,
            )
            matches = [
                (row, by_client[row["client_order_id"]])
                for row in rows
                if row["client_order_id"] in by_client
            ]
            try:
                async with conn.transaction():
                    observations = [(_fill_timestamp(order), row, order) for row, order in matches]
                    observations.sort(key=lambda item: item[0] or datetime.min.replace(tzinfo=UTC))
                    resolved = 0
                    for timestamp, row, order in observations:
                        resolved += await _settle(conn, ledger, row, order, timestamp)
                    return resolved
            except (
                PaperStateError,
                ValueError,
                asyncpg.IntegrityConstraintViolationError,
                asyncpg.DataError,
            ):
                # The savepoint rolls back all attempted effects; PAUSED commits separately.
                await _pause(conn, account_id, "broker_or_ledger_conflict")
                return 0

    async def attempt_resume_champion(
        self,
        account_id: UUID,
        champion_manifest: PromotionManifest,
        runtime_fingerprint: PromotionContext,
    ) -> Literal["CHAMPION_ONLY", "PAUSED"]:
        self._require_account(account_id)
        async with self._repository.rollout_transaction() as (conn, ledger, state):
            if state["state"] == "PAUSED":
                return "PAUSED"  # No implicit unpause or --force.
            if state["state"] != "DRAINING_CHALLENGER":
                raise PaperStateError("Champion resume requires an initiated rollback")
            reason = None
            if await conn.fetchval(
                """SELECT EXISTS (SELECT 1 FROM public.inflight_orders
                   WHERE account_id=$1 AND state IN ('PENDING','UNKNOWN'))""",
                account_id,
            ):
                reason = "unresolved_orders"
            elif not await _ledger_clean(ledger):
                reason = "ledger_drift"
            elif not self._authorized(champion_manifest, runtime_fingerprint, state, "champion"):
                reason = "manifest_invalid"
            if reason is not None:
                await _pause(conn, account_id, reason)
                return "PAUSED"
            await conn.execute(
                """UPDATE public.promotion_rollout_state
                   SET state='CHAMPION_ONLY',updated_at=clock_timestamp() WHERE account_id=$1""",
                account_id,
            )
            return "CHAMPION_ONLY"


async def _pause(conn: asyncpg.Connection, account_id: UUID, reason: str) -> None:
    await conn.execute(
        """UPDATE public.promotion_rollout_state
           SET state='PAUSED',pause_reason=$2,updated_at=clock_timestamp()
           WHERE account_id=$1 AND state<>'PAUSED'""",
        account_id,
        reason,
    )


async def _ledger_clean(ledger: PaperAccountTransaction) -> bool:
    try:
        await ledger.reconcile()
    except PaperStateError:
        return False
    return True


def _fill_timestamp(order: BrokerObservation) -> datetime | None:
    if order.status not in {"PENDING", "FILLED", "CANCELLED", "REJECTED"} or (
        (order.status == "FILLED") != (order.fill is not None)
    ):
        raise PaperStateError("Unexpected broker outcome")
    if order.fill is None:
        return None
    at = datetime.fromisoformat(order.fill.filled_at)
    if at.tzinfo is None:
        raise PaperStateError("Broker fill time must be timezone-aware")
    return at.astimezone(UTC)


async def _settle(
    conn: asyncpg.Connection,
    ledger: PaperAccountTransaction,
    row: asyncpg.Record,
    order: BrokerObservation,
    timestamp: datetime | None,
) -> bool:
    if (
        not order.broker_order_id.startswith("fixture:")
        or row["broker_order_id"] not in (None, order.broker_order_id)
        or (row["instrument_id"], row["side"], row["quantity"])
        != (order.instrument_id, order.side, order.quantity)
    ):
        raise PaperStateError("Broker snapshot does not match the admitted intent")
    if order.fill is not None and timestamp is not None:
        if (order.fill.broker_order_id, order.fill.quantity) != (
            order.broker_order_id,
            order.quantity,
        ):
            raise PaperStateError("Only a confirmed full fill can enter the PAPER ledger")
        fill = order.fill.model_copy(update={"filled_at": timestamp.isoformat()})
        digest = canonical_sha256(
            [
                "ac09.disposable.v1",
                str(row["intent_id"]),
                order.instrument_id,
                order.side,
                str(order.quantity),
                row["strategy_id"],
            ]
        )
        prior = await ledger.find(order.client_order_id, digest)
        if prior is None:
            await ledger.record(
                client_order_id=order.client_order_id,
                request_hash=digest,
                instrument_id=order.instrument_id,
                side=order.side,
                strategy_id=row["strategy_id"],
                source="system",
                fill=fill,
                _reconciled_at=timestamp,
            )
        elif prior.fill != fill:
            raise PaperStateError("Broker fill differs from the existing PAPER receipt")
    terminal = order.status != "PENDING"
    await conn.execute(
        """UPDATE public.inflight_orders SET state=$2,broker_order_id=$3,
           resolved_at=CASE WHEN $4 THEN clock_timestamp() ELSE NULL END
           WHERE intent_id=$1
               AND (state IS DISTINCT FROM $2 OR broker_order_id IS DISTINCT FROM $3)""",
        row["intent_id"],
        f"RECONCILED_{order.status}" if terminal else "PENDING",
        order.broker_order_id,
        terminal,
    )
    return terminal
