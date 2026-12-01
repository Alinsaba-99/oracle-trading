"""AC-09: PostgreSQL disposable + pending simulator, never an external broker."""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from time import perf_counter_ns
from uuid import UUID, uuid4

import asyncpg
import pytest

from core.domain.broker import BrokerFill
from core.domain.guard import PROMOTION_MISMATCH, PROMOTION_UNAPPROVED, ModeGuardError, guard
from core.domain.mode import OracleMode
from core.domain.promotion_manifest import PromotionApproval, PromotionContext, PromotionManifest
from core.paper_execution_repository import (
    PaperExecutionRepository,
    PaperStateError,
    create_paper_account,
)
from execution.rollback_controller import (
    BrokerObservation,
    BrokerSnapshot,
    Role,
    RollbackController,
    RolloutIntent,
)
from tests.fixtures.promotion import (
    approval,
    commit_fixture,
    fixture_checkout,
    git_fixture,
    make_manifest,
)
from tests.integration.disposable import PostgresTestEndpoints

pytestmark = pytest.mark.integration


class DisposablePendingBroker:
    """In-memory only; venue survives when the controller's DB pool is destroyed."""

    def __init__(self, account: UUID) -> None:
        self.account = account
        self.orders: dict[str, BrokerObservation] = {}
        self.submissions: Counter[str] = Counter()

    def submit_once(self, intent: RolloutIntent) -> None:
        client = intent.client_order_id
        self.submissions[client] += 1
        assert self.submissions[client] == 1
        self.orders[client] = BrokerObservation(
            client,
            f"fixture:{intent.intent_id}",
            intent.instrument_id,
            intent.side,
            intent.quantity,
            "PENDING",
        )

    def snapshot(self, *known: str) -> BrokerSnapshot:
        return BrokerSnapshot(self.account, tuple(self.orders[key] for key in known))

    def fill(self, client: str) -> BrokerFill:
        prior = self.orders[client]
        fill = BrokerFill(
            broker_order_id=prior.broker_order_id,
            fill_id=str(uuid4()),
            quantity=prior.quantity,
            price=Decimal(100),
            commission=Decimal("0.25"),
            filled_at=datetime.now(UTC).isoformat(),
        )
        self.orders[client] = replace(prior, status="FILLED", fill=fill)
        return fill


@dataclass(frozen=True)
class Scenario:
    endpoints: PostgresTestEndpoints
    account: UUID
    champion: PromotionManifest
    champion_runtime: PromotionContext
    challenger: PromotionManifest
    challenger_runtime: PromotionContext

    def open(self, approvals: Mapping[str, PromotionApproval] | None = None):
        return RollbackController.open_disposable(
            dsn=self.endpoints.paper_dsn,
            account_id=self.account,
            approvals=approvals
            if approvals is not None
            else {m.manifest_digest: approval(m) for m in (self.champion, self.challenger)},
        )

    def intent(self, key: str, role: Role) -> RolloutIntent:
        return RolloutIntent(uuid4(), key, role, role, "SPY", "buy", Decimal(2))

    async def state(self) -> dict:
        async with _connection(self.endpoints.reader_dsn) as conn:
            return dict(
                await conn.fetchrow(
                    "SELECT * FROM public.promotion_rollout_state WHERE account_id=$1", self.account
                )
            )

    async def snapshot(self) -> dict[str, dict]:
        # Include MVCC xmin: UPDATE of an identical value is still a rewrite.
        sql = {
            "inflight_orders": ("intent_id::text", "t.account_id=$1"),
            "orders": ("order_id::text", "t.account_id=$1"),
            "fills": ("fill_id::text", "t.account_id=$1"),
            "paper_cash_entries": ("t.fill_id::text || ':' || t.component", "t.account_id=$1"),
            "outbox": (
                "outbox_id::text",
                "EXISTS (SELECT 1 FROM public.orders o "
                "WHERE o.account_id=$1 AND o.order_id::text=t.aggregate_id)",
            ),
        }
        async with (
            _connection(self.endpoints.reader_dsn) as conn,
            conn.transaction(isolation="repeatable_read", readonly=True),
        ):
            return {
                table: {
                    row[0]: (row[1], row[2])
                    for row in await conn.fetch(
                        f"SELECT {key},t.xmin::text,to_jsonb(t)::text "
                        f"FROM public.{table} t WHERE {scope}",
                        self.account,
                    )
                }
                for table, (key, scope) in sql.items()
            }


@asynccontextmanager
async def _connection(dsn: str) -> AsyncIterator[asyncpg.Connection]:
    conn = await asyncpg.connect(dsn, timeout=5, command_timeout=5)
    try:
        yield conn
    finally:
        await conn.close()


async def _scenario(
    endpoints: PostgresTestEndpoints, root: Path, *, expired: bool = False
) -> Scenario:
    fixture_checkout(root)
    account = uuid4()
    _, c_runtime, champion = make_manifest(
        root,
        mode=OracleMode.PAPER,
        account_id=str(account),
        strategy_id="champion",
        expired=expired,
    )
    _, x_runtime, challenger = make_manifest(
        root, mode=OracleMode.PAPER, account_id=str(account), strategy_id="challenger"
    )
    await create_paper_account(
        dsn=endpoints.migration_dsn, account_id=str(account), initial_balance=Decimal(10_000)
    )
    repo = await PaperExecutionRepository.create(dsn=endpoints.paper_dsn, account_id=str(account))
    try:
        async with repo.account_transaction() as tx:
            await tx.record(
                client_order_id="preexisting-v1",
                request_hash="a" * 64,
                instrument_id="SPY",
                side="buy",
                strategy_id="champion",
                source="system",
                fill=BrokerFill(
                    broker_order_id="fixture:seed",
                    fill_id=str(uuid4()),
                    quantity=Decimal(1),
                    price=Decimal(100),
                ),
            )
    finally:
        await repo.close()
    async with _connection(endpoints.migration_dsn) as conn:
        await conn.execute(
            """INSERT INTO public.promotion_rollout_state(
                   account_id,champion_id,challenger_id,champion_manifest_digest,challenger_manifest_digest,state
               ) VALUES($1,'champion','challenger',$2,$3,'CHALLENGER_ACTIVE')""",
            account,
            champion.manifest_digest,
            challenger.manifest_digest,
        )
    return Scenario(endpoints, account, champion, c_runtime, challenger, x_runtime)


@pytest.mark.parametrize(
    "change", ["commit", "tree", "lockfile", "policy", "dataset", "account", "digest"]
)
def test_manifest_tamper_rejected(
    change: str,
    tmp_path: Path,
    disposable_postgres: PostgresTestEndpoints,
    request: pytest.FixtureRequest,
) -> None:
    # This gate is only collected in the disposable run; guard has no DB/network operations.
    assert disposable_postgres.paper_dsn
    fixture_checkout(tmp_path)
    env, _, approved = make_manifest(tmp_path, mode=OracleMode.SHADOW)
    trusted = approval(approved)
    candidate = approved
    if change == "commit":
        commit_fixture(tmp_path, "different commit, same tree")
    elif change == "tree":
        (tmp_path / "code.txt").write_text("different source tree\n")
        git_fixture(tmp_path, "add", "code.txt")
        commit_fixture(tmp_path, "different tree")
    elif change == "lockfile":
        (tmp_path / "uv.lock").write_text("modified lock\n")
        git_fixture(tmp_path, "add", "uv.lock")
        commit_fixture(tmp_path, "different lock")
    elif change == "policy":
        (tmp_path / "fixtures/policy.txt").write_text("modified policy\n")
    elif change == "dataset":
        (tmp_path / "fixtures/data.txt").write_text("modified dataset\n")
    elif change == "account":
        env["ORACLE_SHADOW_ACCOUNT_ID"] = "other-account"
    else:
        candidate = approved.model_copy(update={"manifest_digest": "0" * 64})
    with pytest.raises(ModeGuardError) as rejection:
        guard(
            OracleMode.SHADOW, env=env, manifest=candidate, approval=trusted, runtime_root=tmp_path
        )
    expected = PROMOTION_UNAPPROVED if change == "digest" else PROMOTION_MISMATCH
    assert rejection.value.args[-1] == expected
    request.node.user_properties.append(("manifest_tamper_rejected", True))


async def test_rollback_pending_unknown_restart_then_clean_resume(
    disposable_postgres: PostgresTestEndpoints, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    s = await _scenario(disposable_postgres, tmp_path)
    broker = DisposablePendingBroker(s.account)
    pending, unknown, cancelled = (
        s.intent(key, "challenger") for key in ("pending", "unknown", "cancelled")
    )
    champion = s.intent("first-champion", "champion")
    challenger = s.intent("denied-challenger", "challenger")
    async with s.open() as ctrl:
        for intent in (pending, unknown, cancelled):
            assert await ctrl.admit_intent(intent, s.challenger, s.challenger_runtime)
            broker.submit_once(intent)
            assert not await ctrl.admit_intent(intent, s.challenger, s.challenger_runtime)
        assert (
            await ctrl.reconcile_inflight(s.account, broker.snapshot("pending", "cancelled")) == 0
        )
        before = await s.snapshot()
        async with _connection(s.endpoints.reader_dsn) as conn:
            assert dict(
                await conn.fetch(
                    "SELECT client_order_id,state FROM inflight_orders WHERE account_id=$1",
                    s.account,
                )
            ) == {"pending": "PENDING", "unknown": "UNKNOWN", "cancelled": "PENDING"}
        started_ns = perf_counter_ns()
        assert await ctrl.initiate_rollback(s.account)
        blocked_ns = perf_counter_ns()
        assert not await ctrl.admit_intent(challenger, s.challenger, s.challenger_runtime)
        assert not await ctrl.admit_intent(champion, s.champion, s.champion_runtime)
        assert await s.snapshot() == before
        blocked = await s.state()
        assert blocked["state"] == "DRAINING_CHALLENGER" and blocked["blocked_at"] is not None

    filled = broker.fill("pending"), broker.fill("unknown")
    broker.orders["cancelled"] = replace(broker.orders["cancelled"], status="CANCELLED")
    # A new controller with a new PG pool, same persistent account and broker truth.
    async with s.open() as restarted:
        assert not await restarted.initiate_rollback(s.account)
        assert not await restarted.admit_intent(challenger, s.challenger, s.challenger_runtime)
        assert not await restarted.admit_intent(champion, s.champion, s.champion_runtime)
        snapshot = broker.snapshot("unknown", "cancelled", "pending")
        assert await restarted.reconcile_inflight(s.account, snapshot) == 3
        settled = await s.snapshot()
        assert await restarted.reconcile_inflight(s.account, snapshot) == 0
        assert await s.snapshot() == settled
        for table, added in (("orders", 2), ("fills", 2), ("paper_cash_entries", 4), ("outbox", 2)):
            assert before[table].items() <= settled[table].items()
            assert len(settled[table]) - len(before[table]) == added
        assert {fill.fill_id for fill in filled} == set(settled["fills"]) - set(before["fills"])
        async with _connection(s.endpoints.reader_dsn) as conn:
            orders = await conn.fetch(
                "SELECT client_order_id,broker_order_id,filled_at FROM orders WHERE account_id=$1 "
                "AND client_order_id IN ('pending','unknown') ORDER BY client_order_id",
                s.account,
            )
            assert [(o["broker_order_id"], o["filled_at"].isoformat()) for o in orders] == [
                (fill.broker_order_id, fill.filled_at) for fill in filled
            ]
            assert dict(
                await conn.fetch(
                    "SELECT client_order_id,state FROM inflight_orders WHERE account_id=$1",
                    s.account,
                )
            ) == {
                "pending": "RECONCILED_FILLED",
                "unknown": "RECONCILED_FILLED",
                "cancelled": "RECONCILED_CANCELLED",
            }
            assert await conn.fetchval(
                "SELECT current_balance FROM accounts WHERE account_id=$1", s.account
            ) == Decimal("9499.50")
        assert broker.submissions == {"pending": 1, "unknown": 1, "cancelled": 1}
        assert (
            await restarted.attempt_resume_champion(s.account, s.champion, s.champion_runtime)
            == "CHAMPION_ONLY"
        )
        assert (await s.state())["resumed_at"] is None
        assert await restarted.admit_intent(champion, s.champion, s.champion_runtime)
        resumed_ns = perf_counter_ns()
        broker.submit_once(champion)
        assert not await restarted.admit_intent(challenger, s.challenger, s.challenger_runtime)
        after = await s.state()
        assert after["blocked_at"] == blocked["blocked_at"] < after["resumed_at"]
        assert after["state"] == "CHAMPION_ONLY" and after["pause_reason"] is None
    assert 0 < blocked_ns - started_ns < resumed_ns - started_ns
    request.node.user_properties.extend(
        [
            ("t_block_ms", (blocked_ns - started_ns) / 1_000_000),
            ("t_safe_resume_ms", (resumed_ns - started_ns) / 1_000_000),
            ("ledger_rewrites", 0),
            ("duplicate_fills", 0),
            ("duplicate_resubmissions", 0),
        ]
    )


@pytest.mark.parametrize(
    "failure,reason",
    [
        ("unknown", "unresolved_orders"),
        ("drift", "ledger_drift"),
        ("expired", "manifest_invalid"),
        ("runtime", "manifest_invalid"),
        ("approval", "manifest_invalid"),
        ("broker_mismatch", "broker_or_ledger_conflict"),
    ],
)
async def test_dirty_or_invalid_champion_stays_paused(
    failure: str,
    reason: str,
    disposable_postgres: PostgresTestEndpoints,
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    s = await _scenario(disposable_postgres, tmp_path, expired=failure == "expired")
    broker = DisposablePendingBroker(s.account)
    async with s.open() as ctrl:
        if failure in ("unknown", "broker_mismatch"):
            intent = s.intent("in-flight", "challenger")
            assert await ctrl.admit_intent(intent, s.challenger, s.challenger_runtime)
            broker.submit_once(intent)
        assert await ctrl.initiate_rollback(s.account)
    if failure == "drift":
        async with _connection(s.endpoints.migration_dsn) as conn:
            await conn.execute(
                "UPDATE public.positions SET quantity=quantity+1 WHERE account_id=$1", s.account
            )
    runtime = s.champion_runtime
    if failure == "runtime":
        runtime = runtime.model_copy(update={"artifact_digest": "b" * 64})
    before = await s.snapshot()
    async with s.open({} if failure == "approval" else None) as restarted:
        if failure == "unknown":
            assert await restarted.reconcile_inflight(s.account, broker.snapshot()) == 0
        elif failure == "broker_mismatch":
            broker.fill("in-flight")
            broker.orders["in-flight"] = replace(broker.orders["in-flight"], instrument_id="QQQ")
            assert await restarted.reconcile_inflight(s.account, broker.snapshot("in-flight")) == 0
        assert await restarted.attempt_resume_champion(s.account, s.champion, runtime) == "PAUSED"
        assert not await restarted.admit_intent(
            s.intent("denied", "champion"), s.champion, s.champion_runtime
        )
        assert not await restarted.admit_intent(
            s.intent("denied", "challenger"), s.challenger, s.challenger_runtime
        )
    after = await s.state()
    assert (after["state"], after["pause_reason"], after["resumed_at"]) == ("PAUSED", reason, None)
    assert await s.snapshot() == before
    if failure in ("unknown", "drift", "broker_mismatch"):
        request.node.user_properties.append(("paused_on_dirty_reconcile", True))


async def test_rollout_roles_are_least_privilege(
    disposable_postgres: PostgresTestEndpoints, tmp_path: Path
) -> None:
    s = await _scenario(disposable_postgres, tmp_path)
    write_privs = "INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER"
    for table in ("public.promotion_rollout_state", "public.inflight_orders"):
        async with _connection(s.endpoints.reader_dsn) as conn:
            assert await conn.fetchval("SELECT has_table_privilege($1,'SELECT')", table) is True
            assert (
                await conn.fetchval(
                    "SELECT has_table_privilege($1,$2) "
                    "OR has_any_column_privilege($1,'INSERT, UPDATE, REFERENCES')",
                    table,
                    write_privs,
                )
                is False
            )
        async with _connection(s.endpoints.intel_dsn) as conn:
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.fetch(f"SELECT * FROM {table}")
        async with _connection(s.endpoints.migration_dsn) as conn:
            # Use the owner's OID lookup: Intel cannot even resolve public names.
            assert (
                await conn.fetchval(
                    "SELECT has_table_privilege('oracle_intel_shadow_writer', "
                    "$1::text::regclass,$2) "
                    "OR has_any_column_privilege('oracle_intel_shadow_writer',$1::text::regclass,"
                    "'SELECT, INSERT, UPDATE, REFERENCES')",
                    table,
                    f"SELECT, {write_privs}",
                )
                is False
            )
    # PAPER v1 cannot append to the rollout account through its ordinary writer path.
    repo = await PaperExecutionRepository.create(
        dsn=s.endpoints.paper_dsn, account_id=str(s.account)
    )
    try:
        async with repo.account_transaction() as ledger:
            with pytest.raises(PaperStateError, match="rollout-managed"):
                await ledger.record(
                    client_order_id="bypass",
                    request_hash="a" * 64,
                    instrument_id="SPY",
                    side="buy",
                    strategy_id="champion",
                    source="cli",
                    fill=BrokerFill(
                        broker_order_id="fixture:bypass",
                        fill_id=str(uuid4()),
                        quantity=Decimal(1),
                        price=Decimal(100),
                    ),
                )
    finally:
        await repo.close()
