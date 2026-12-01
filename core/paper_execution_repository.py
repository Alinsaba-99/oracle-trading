"""Canonical PostgreSQL state for fully filled, long-only paper cash orders.

A simulated venue has no external side effects. The database transaction is
therefore the commit point for the order, fill, cash journal, position and
outbox event. The simulator is disposable; recovery reads this state directly.
This is not the legacy ``oms_orders`` adapter or a live broker protocol.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID, uuid4

import asyncpg

from core.domain.broker import BrokerFill

PROMOTION_SCHEMA_VERSION = 4
PROMOTION_MIGRATION = "004_promotion_rollback_state.sql"
_PAPER_MIGRATIONS = {
    2: "002_paper_execution_state.sql",
    PROMOTION_SCHEMA_VERSION: PROMOTION_MIGRATION,
}
_QUANTUM = Decimal("0.00000001")
_ZERO = Decimal(0)
_NUMERIC_LIMIT = Decimal("1000000000000")


class PaperStateError(RuntimeError):
    """Paper state is unavailable or does not reconcile; deny order entry."""


class PaperOrderConflictError(ValueError):
    """A client order id was reused for a different request."""


class PaperCashLimitError(ValueError):
    """The simulated fill would exceed available cash or closeable inventory."""


@dataclass(frozen=True)
class PaperAccountState:
    initial_cash: Decimal
    cash: Decimal
    positions: dict[str, Decimal]
    entry_prices: dict[str, Decimal]
    updated_at: datetime


@dataclass(frozen=True)
class PaperRecordedExecution:
    order_id: UUID
    request_hash: str
    fill: BrokerFill


class PaperExecutionRepository:
    """Owns a pool for one explicitly provisioned paper account."""

    def __init__(self, pool: asyncpg.Pool, account_id: UUID, *, readonly: bool = False) -> None:
        self._pool = pool
        self.account_id = account_id
        self._readonly = readonly

    @classmethod
    async def create(
        cls,
        *,
        dsn: str,
        account_id: str,
        readonly: bool = False,
        require_reader_role: bool = False,
        rollout_only: bool = False,
    ) -> PaperExecutionRepository:
        if (require_reader_role and not readonly) or (rollout_only and readonly):
            raise ValueError("Inconsistent paper repository role")
        try:
            parsed_id = UUID(account_id)
        except ValueError as exc:
            raise PaperStateError("ORACLE_PAPER_ACCOUNT_ID must be a UUID") from exc
        pool = await asyncpg.create_pool(
            dsn=dsn, min_size=1, max_size=4, timeout=5, command_timeout=5
        )
        repository = cls(pool, parsed_id, readonly=readonly)
        started = False
        try:
            async with pool.acquire(timeout=5) as conn:
                await check_paper_schema(conn)
                if require_reader_role:
                    await _check_reader_role(conn)
            if rollout_only:
                async with repository.rollout_transaction():
                    pass  # Recovery must be able to persist PAUSED even if the ledger is dirty.
            else:
                await repository.recover()
            started = True
            return repository
        finally:
            if not started:
                await pool.close()

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def account_transaction(self) -> AsyncIterator[PaperAccountTransaction]:
        """Lock writers by account and give readers a consistent read-only snapshot."""
        async with self._locked_account() as (_, tx):
            await tx.reconcile()
            yield tx

    @asynccontextmanager
    async def rollout_transaction(
        self,
    ) -> AsyncIterator[tuple[asyncpg.Connection, PaperAccountTransaction, asyncpg.Record]]:
        """Lock an explicitly provisioned rollout without implicitly healing ledger drift."""
        if self._readonly:
            raise PaperStateError("Rollout transactions require a writer")
        async with self._locked_account() as (conn, ledger):
            state = await conn.fetchrow(
                "SELECT * FROM public.promotion_rollout_state WHERE account_id=$1 FOR UPDATE",
                self.account_id,
            )
            if state is None:
                raise PaperStateError("Rollout account must be provisioned by the migration owner")
            yield conn, ledger, state

    @asynccontextmanager
    async def _locked_account(
        self,
    ) -> AsyncIterator[tuple[asyncpg.Connection, PaperAccountTransaction]]:
        # Rollout uses the same account lock, even when the ledger is dirty: it
        # must be able to commit PAUSED without a ledger-mutating transaction.
        sql = """SELECT initial_balance, current_balance, updated_at
                 FROM public.accounts WHERE account_id=$1 AND account_type='paper'
                 AND mode='paper' AND status='active' AND currency='USD'"""
        if not self._readonly:
            sql += " FOR UPDATE"
        async with (
            self._pool.acquire(timeout=5) as conn,
            conn.transaction(
                isolation="repeatable_read" if self._readonly else "read_committed",
                readonly=self._readonly,
            ),
        ):
            account = await conn.fetchrow(sql, self.account_id)
            if account is None:
                raise PaperStateError("An active USD paper account must be provisioned explicitly")
            yield conn, PaperAccountTransaction(conn, self.account_id, account)

    async def recover(self) -> PaperAccountState:
        """Check persisted state at startup or on demand; never resubmit an order."""
        async with self.account_transaction() as tx:
            return await tx.state()


async def check_paper_schema(conn: asyncpg.Connection) -> None:
    count = await conn.fetchval(
        """SELECT count(*) FROM public.schema_migrations m
           JOIN unnest($1::int[], $2::text[]) AS r(version, filename)
               USING (version, filename)""",
        list(_PAPER_MIGRATIONS),
        list(_PAPER_MIGRATIONS.values()),
    )
    if count != len(_PAPER_MIGRATIONS):
        raise PaperStateError("Apply the paper PostgreSQL migrations before starting")


async def _check_reader_role(conn: asyncpg.Connection) -> None:
    can_write = await conn.fetchval(
        """SELECT has_schema_privilege(current_schema(), 'CREATE')
               OR has_database_privilege(current_database(), 'CREATE')
               OR EXISTS (
                   SELECT 1 FROM unnest($1::text[]) AS t(name)
                   WHERE has_table_privilege(t.name, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
                      OR has_any_column_privilege(t.name, 'INSERT,UPDATE')
               )""",
        [
            "accounts",
            "orders",
            "fills",
            "positions",
            "outbox",
            "paper_cash_entries",
            "schema_migrations",
            "promotion_rollout_state",
            "inflight_orders",
        ],
    )
    if can_write is not False:
        raise PaperStateError("Paper API requires a dedicated SELECT-only database role")


class PaperAccountTransaction:
    """Account-scoped reads and writes on the locked connection."""

    def __init__(self, conn: asyncpg.Connection, account_id: UUID, account: asyncpg.Record) -> None:
        self._conn = conn
        self._account_id = account_id
        self._account = account

    async def state(self) -> PaperAccountState:
        rows = await self._conn.fetch(
            """SELECT instrument_id, quantity, avg_entry_price FROM positions
               WHERE account_id=$1 AND quantity>0""",
            self._account_id,
        )
        return PaperAccountState(
            initial_cash=self._account["initial_balance"],
            cash=self._account["current_balance"],
            positions={row["instrument_id"]: row["quantity"] for row in rows},
            entry_prices={row["instrument_id"]: row["avg_entry_price"] for row in rows},
            updated_at=self._account["updated_at"],
        )

    async def reconcile(self) -> None:
        """Compare order/fill, fill/position and fill/cash journal independently."""
        consistent = await self._conn.fetchval(
            """
            WITH fills_by_order AS (
                SELECT order_id, count(*) n, sum(quantity) quantity,
                       min(price) price, min(fill_id::text) fill_id,
                       bool_and(f.account_id=$1) correct_account
                FROM fills f WHERE f.account_id=$1 OR EXISTS (
                    SELECT 1 FROM orders o WHERE o.order_id=f.order_id AND o.account_id=$1
                ) GROUP BY order_id
            ), net AS (
                SELECT o.instrument_id,
                       sum(CASE WHEN o.side='buy' THEN f.quantity ELSE -f.quantity END) qty
                FROM fills f JOIN orders o USING (order_id) WHERE f.account_id=$1
                GROUP BY o.instrument_id
            ), account_positions AS (
                SELECT instrument_id, quantity, side, avg_entry_price FROM positions
                WHERE account_id=$1
            ), journal AS (
                SELECT coalesce(sum(amount),0) delta FROM paper_cash_entries WHERE account_id=$1
            )
            SELECT a.current_balance = a.initial_balance + journal.delta
                AND NOT EXISTS (
                    SELECT 1 FROM orders o LEFT JOIN fills_by_order f USING (order_id)
                    WHERE o.account_id=$1 AND (
                        o.status<>'filled' OR o.order_type<>'market' OR o.paper_request_hash IS NULL
                        OR f.n IS DISTINCT FROM 1 OR NOT f.correct_account
                        OR o.broker_order_id IS NULL
                        OR o.quantity IS DISTINCT FROM f.quantity
                        OR o.filled_quantity IS DISTINCT FROM f.quantity
                        OR o.avg_fill_price IS DISTINCT FROM f.price
                        OR NOT EXISTS (
                            SELECT 1 FROM outbox x WHERE x.aggregate_id=o.order_id::text
                            AND x.event_type='paper.execution.committed'
                            AND x.aggregate_type='order'
                            AND x.payload->>'order_id'=o.order_id::text
                            AND x.payload->>'fill_id'=f.fill_id
                        )
                    )
                )
                AND NOT EXISTS (
                    SELECT 1 FROM account_positions p FULL JOIN net n USING (instrument_id)
                    WHERE coalesce(p.quantity,0) <> coalesce(n.qty,0)
                        OR (p.quantity>0 AND p.side IS DISTINCT FROM 'long')
                        OR (coalesce(p.quantity,0)>0 AND coalesce(p.avg_entry_price,0)<=0)
                )
                AND NOT EXISTS (
                    SELECT 1 FROM fills f JOIN orders o USING (order_id)
                    LEFT JOIN paper_cash_entries n ON n.fill_id=f.fill_id AND n.component='notional'
                    LEFT JOIN paper_cash_entries c
                        ON c.fill_id=f.fill_id AND c.component='commission'
                    WHERE (f.account_id=$1 OR n.account_id=$1 OR c.account_id=$1) AND (
                        o.account_id IS DISTINCT FROM $1 OR f.account_id IS DISTINCT FROM $1
                        OR n.account_id IS DISTINCT FROM $1 OR c.account_id IS DISTINCT FROM $1
                        OR f.broker_fill_id IS NULL OR f.commission<0
                        OR n.amount IS DISTINCT FROM round(
                            CASE WHEN o.side='buy' THEN -f.price*f.quantity
                                 ELSE f.price*f.quantity END, 8
                        ) OR c.amount IS DISTINCT FROM -f.commission
                    )
                )
            FROM accounts a CROSS JOIN journal WHERE a.account_id=$1
            """,
            self._account_id,
        )
        if consistent is not True:
            raise PaperStateError("Paper reconciliation failed; orders are blocked")

    async def orders(self, order_id: UUID | None = None) -> list[dict[str, object]]:
        """Read up to 50 orders scoped to the reconciled account."""
        rows = await self._conn.fetch(
            """SELECT order_id, side, instrument_id, quantity, status, avg_fill_price
               FROM orders WHERE account_id=$1 AND ($2::uuid IS NULL OR order_id=$2)
               ORDER BY submitted_at DESC, order_id LIMIT 50""",
            self._account_id,
            order_id,
        )
        return [dict(row) for row in rows]

    async def find(self, client_order_id: str, request_hash: str) -> PaperRecordedExecution | None:
        row = await self._conn.fetchrow(
            """SELECT o.order_id,o.paper_request_hash,o.broker_order_id,
                      f.broker_fill_id,f.quantity,f.price,f.commission,f.fill_time
               FROM orders o JOIN fills f USING (order_id)
               WHERE o.account_id=$1 AND o.client_order_id=$2""",
            self._account_id,
            client_order_id,
        )
        if row is None:
            return None
        if row["paper_request_hash"] != request_hash:
            raise PaperOrderConflictError("Client order id already belongs to a different request")
        if row["broker_fill_id"] is None or row["broker_order_id"] is None:
            raise PaperStateError("Existing paper order has incomplete broker references")
        return PaperRecordedExecution(
            row["order_id"],
            request_hash,
            BrokerFill(
                broker_order_id=row["broker_order_id"],
                fill_id=row["broker_fill_id"],
                quantity=row["quantity"],
                price=row["price"],
                commission=row["commission"],
                filled_at=row["fill_time"].isoformat(),
            ),
        )

    async def record(
        self,
        *,
        client_order_id: str,
        request_hash: str,
        instrument_id: str,
        side: str,
        strategy_id: str,
        source: str,
        fill: BrokerFill,
        _reconciled_at: datetime | None = None,
    ) -> PaperRecordedExecution:
        """Append a full fill; failure rolls back the containing transaction."""
        if _reconciled_at is None and await self._conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM public.promotion_rollout_state WHERE account_id=$1)",
            self._account_id,
        ):
            raise PaperStateError("PAPER v1 cannot write a rollout-managed account")
        qty, price, commission = fill.quantity, fill.price, fill.commission
        if (
            side not in {"buy", "sell"}
            or not all(value.is_finite() for value in (qty, price, commission))
            or qty <= 0
            or price <= 0
            or commission < 0
            or any(
                abs(value) >= _NUMERIC_LIMIT or value != value.quantize(_QUANTUM)
                for value in (qty, price, commission)
            )
        ):
            raise PaperStateError("Invalid or unrepresentable simulated fill")

        conn, account = self._conn, self._account_id
        position = await conn.fetchrow(
            """SELECT quantity,avg_entry_price FROM positions WHERE account_id=$1
               AND instrument_id=$2""",
            account,
            instrument_id,
        )
        prev_qty = position["quantity"] if position else _ZERO
        avg = (position["avg_entry_price"] or _ZERO) if position else _ZERO
        selling = side == "sell"
        new_qty = prev_qty - qty if selling else prev_qty + qty
        notional = (qty * price).quantize(_QUANTUM, rounding=ROUND_HALF_UP)
        cash_delta = (notional if selling else -notional) - commission
        new_cash = self._account["current_balance"] + cash_delta
        if (
            new_qty < 0
            or new_cash < 0
            or abs(new_cash) >= _NUMERIC_LIMIT
            or abs(new_qty) >= _NUMERIC_LIMIT
        ):
            raise PaperCashLimitError("Insufficient paper cash or long inventory")
        realized = (price - avg) * qty if selling else _ZERO
        new_avg = avg if selling else (avg * prev_qty + qty * price) / new_qty
        if abs(realized) >= _NUMERIC_LIMIT or (
            new_qty > 0 and (new_avg <= 0 or new_avg >= _NUMERIC_LIMIT)
        ):
            raise PaperCashLimitError("Paper position result exceeds NUMERIC(20,8)")

        order_id = uuid4()
        await conn.execute(
            """INSERT INTO orders (
                order_id,account_id,client_order_id,broker_order_id,instrument_id,side,
                order_type,quantity,filled_quantity,avg_fill_price,status,source,strategy_id,
                submitted_at,filled_at,paper_request_hash
            ) VALUES ($1,$2,$3,$4,$5,$6,'market',$7,$7,$8,'filled',$9,$10,now(),
                      coalesce($12,now()),$11)""",
            order_id,
            account,
            client_order_id,
            f"paper:{order_id}" if _reconciled_at is None else fill.broker_order_id,
            instrument_id,
            side,
            qty,
            price,
            source,
            strategy_id or None,
            request_hash,
            _reconciled_at,
        )
        fill_id = UUID(fill.fill_id)
        await conn.execute(
            """INSERT INTO fills (fill_id,order_id,account_id,broker_fill_id,quantity,
                                  price,commission,realized_pnl,idempotency_key,fill_time)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,coalesce($10,now()))""",
            fill_id,
            order_id,
            account,
            fill.fill_id,
            qty,
            price,
            commission,
            realized,
            client_order_id,
            _reconciled_at,
        )
        await conn.execute(
            """INSERT INTO paper_cash_entries(fill_id,account_id,component,amount)
               VALUES ($1,$2,'notional',$3),($1,$2,'commission',$4)""",
            fill_id,
            account,
            notional if selling else -notional,
            -commission,
        )
        updated = await conn.fetchrow(
            """UPDATE accounts SET current_balance=current_balance+$2,updated_at=now(),
                                  version=version+1 WHERE account_id=$1
               RETURNING initial_balance,current_balance,updated_at""",
            account,
            cash_delta,
        )
        if updated is None:
            raise PaperStateError("Locked paper account disappeared")
        self._account = updated
        if new_qty == 0:
            await conn.execute(
                "DELETE FROM positions WHERE account_id=$1 AND instrument_id=$2",
                account,
                instrument_id,
            )
        else:
            await conn.execute(
                """INSERT INTO positions(account_id,instrument_id,side,quantity,avg_entry_price,
                                         realized_pnl)
                   VALUES ($1,$2,'long',$3,$4,$5)
                   ON CONFLICT (account_id,instrument_id) DO UPDATE
                   SET quantity=EXCLUDED.quantity, avg_entry_price=EXCLUDED.avg_entry_price,
                       realized_pnl=positions.realized_pnl+EXCLUDED.realized_pnl, as_of=now()""",
                account,
                instrument_id,
                new_qty,
                new_avg,
                realized,
            )
        await conn.execute(
            """INSERT INTO outbox (aggregate_type,aggregate_id,event_type,payload)
               VALUES ('order',$1,'paper.execution.committed',
                       jsonb_build_object('order_id',$1::text,'fill_id',$2::text))""",
            str(order_id),
            str(fill_id),
        )
        await self.reconcile()
        saved = await self.find(client_order_id, request_hash)
        if saved is None:
            raise PaperStateError("Persisted fill is missing before commit")
        return saved


async def create_paper_account(*, dsn: str, account_id: str, initial_balance: Decimal) -> None:
    """Explicit provisioning; runtime never creates an account implicitly."""
    if (
        not initial_balance.is_finite()
        or not 0 < initial_balance < _NUMERIC_LIMIT
        or initial_balance != initial_balance.quantize(_QUANTUM)
    ):
        raise ValueError("initial_balance must be positive and fit NUMERIC(20,8)")
    conn = await asyncpg.connect(dsn=dsn, timeout=5, command_timeout=5)
    try:
        await check_paper_schema(conn)
        await conn.execute(
            """INSERT INTO accounts(account_id,account_type,mode,initial_balance,current_balance)
               VALUES ($1,'paper','paper',$2,$2)""",
            UUID(account_id),
            initial_balance,
        )
    finally:
        await conn.close()
