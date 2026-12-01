"""Real PostgreSQL tests for canonical durable PAPER order execution.

Use the disposable harness. Schema and roles are provisioned before tests, so
an order writer never needs DDL or role-management privileges.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest

from core.paper_execution_repository import (
    PaperAccountTransaction,
    PaperExecutionRepository,
    PaperOrderConflictError,
    PaperStateError,
    create_paper_account,
)
from execution.application_service import ExecutionReceipt, PaperExecutionApplicationService
from execution.brokers.paper import PaperBroker
from execution.order_manager.types import OrderRequest
from tests.integration.disposable import PostgresTestEndpoints

pytestmark = pytest.mark.integration


@pytest.fixture
def new_account(
    disposable_postgres: PostgresTestEndpoints,
) -> Callable[[], Awaitable[tuple[str, str]]]:
    async def create() -> tuple[str, str]:
        account_id = str(uuid4())
        await create_paper_account(
            dsn=disposable_postgres.migration_dsn,
            account_id=account_id,
            initial_balance=Decimal("100000"),
        )
        # Each test owns these UUIDs; whole-cluster disposal replaces row deletion.
        return disposable_postgres.paper_dsn, account_id

    return create


@pytest.fixture
async def paper_account(new_account: Callable[[], Awaitable[tuple[str, str]]]) -> tuple[str, str]:
    return await new_account()


async def _snapshot(
    dsn: str, account_id: str, *, all_outbox: bool = False
) -> dict[str, list[dict]]:
    """Read complete rows, not only counts, for all relations a fill can mutate."""
    conn = await asyncpg.connect(dsn)
    try:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            account = UUID(account_id)
            queries = {
                "accounts": "SELECT * FROM public.accounts WHERE account_id=$1",
                "orders": "SELECT * FROM public.orders WHERE account_id=$1 ORDER BY order_id",
                "fills": "SELECT * FROM public.fills WHERE account_id=$1 ORDER BY fill_id",
                "positions": "SELECT * FROM public.positions WHERE account_id=$1 "
                "ORDER BY instrument_id",
                "paper_cash_entries": "SELECT * FROM public.paper_cash_entries WHERE account_id=$1 "
                "ORDER BY fill_id, component",
                "outbox": "SELECT * FROM public.outbox WHERE aggregate_id IN ("
                "SELECT order_id::text FROM public.orders WHERE account_id=$1) ORDER BY outbox_id",
            }
            return {
                name: [dict(row) for row in await conn.fetch(sql, account)]
                if name != "outbox" or not all_outbox
                else [
                    dict(row)
                    for row in await conn.fetch("SELECT * FROM public.outbox ORDER BY outbox_id")
                ]
                for name, sql in queries.items()
            }
    finally:
        await conn.close()


def _receipt_identity(receipt: ExecutionReceipt) -> tuple[object, ...]:
    assert len(receipt.fills) == 1
    fill = receipt.fills[0]
    assert fill.broker_order_id == receipt.order.broker_order_id
    assert receipt.order.order_id and fill.fill_id and fill.broker_order_id and fill.filled_at
    return (
        receipt.order.order_id,
        fill.fill_id,
        fill.broker_order_id,
        fill.filled_at,
        fill.quantity,
        fill.price,
        fill.commission,
    )


@asynccontextmanager
async def _service(dsn: str, account_id: str) -> AsyncIterator[PaperExecutionApplicationService]:
    repository = await PaperExecutionRepository.create(dsn=dsn, account_id=account_id)
    service = PaperExecutionApplicationService(PaperBroker(), repository=repository)
    try:
        await service.start()
        yield service
    finally:
        await service.close()
        await repository.close()


@asynccontextmanager
async def _fail_after_paper_write(
    migration_dsn: str, account_id: str, table: str, event: str
) -> AsyncIterator[None]:
    """Install a fixture-only AFTER trigger that raises for exactly one account."""
    account = UUID(account_id)
    name = f"fixture_paper_fault_{account.hex}"
    # Table and event are fixed test parameters; the interpolated account is a UUID.
    condition = (
        f"EXISTS (SELECT 1 FROM public.orders WHERE account_id = '{account}'::uuid "
        "AND order_id::text = NEW.aggregate_id)"
        if table == "outbox"
        else f"NEW.account_id = '{account}'::uuid"
    )
    conn = await asyncpg.connect(migration_dsn)
    try:
        await conn.execute(f"""
            CREATE FUNCTION public.{name}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF {condition} THEN
                    RAISE EXCEPTION 'injected PostgreSQL fault after {table} write';
                END IF;
                RETURN NULL;
            END;
            $$;
            CREATE TRIGGER {name} AFTER {event} ON public.{table}
                FOR EACH ROW EXECUTE FUNCTION public.{name}();
        """)
        try:
            yield
        finally:
            await conn.execute(f"""
                DROP TRIGGER {name} ON public.{table};
                DROP FUNCTION public.{name}();
            """)
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_committed_paper_execution_survives_service_restart(
    paper_account: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    dsn, account_id = paper_account
    monkeypatch.setenv("ORACLE_MODE", "paper")
    monkeypatch.setenv("ORACLE_PAPER_API_KEY", "integration-test-key")
    monkeypatch.delenv("ORACLE_FUNDED_API_KEY", raising=False)
    monkeypatch.delenv("ORACLE_FUNDED_BROKER_TOKEN", raising=False)
    monkeypatch.setenv("ORACLE_PAPER_POSTGRES_DSN", dsn)
    monkeypatch.setenv("ORACLE_PAPER_ACCOUNT_ID", account_id)

    request = OrderRequest(
        request_id="integration-order-1",
        instrument_id="SPY",
        side="buy",
        quantity=Decimal("5"),
        source="cli",
    )
    async with _service(dsn, account_id) as service:
        first = await service.submit(request, reference_prices={"SPY": Decimal("100")})
        assert first.order.status == "filled"
        assert len(first.fills) == 1

    after_commit = await _snapshot(dsn, account_id, all_outbox=True)
    async with _service(dsn, account_id) as restarted:
        duplicate = await restarted.submit(request, reference_prices={"SPY": Decimal("999")})
        assert duplicate.replayed is True
        assert _receipt_identity(first) == _receipt_identity(duplicate)
        assert (await restarted.paper_state()).positions == {"SPY": Decimal("5")}

    assert await _snapshot(dsn, account_id, all_outbox=True) == after_commit
    account_rows = await _snapshot(dsn, account_id)
    assert [
        len(account_rows[k])
        for k in ("orders", "fills", "positions", "paper_cash_entries", "outbox")
    ] == [1, 1, 1, 2, 1]


@pytest.mark.asyncio
async def test_transaction_rolls_back_if_post_write_reconciliation_fails(
    paper_account: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    dsn, account_id = paper_account
    monkeypatch.setenv("ORACLE_MODE", "paper")
    monkeypatch.setenv("ORACLE_PAPER_API_KEY", "integration-test-key")
    monkeypatch.delenv("ORACLE_FUNDED_API_KEY", raising=False)
    monkeypatch.delenv("ORACLE_FUNDED_BROKER_TOKEN", raising=False)
    monkeypatch.setenv("ORACLE_PAPER_POSTGRES_DSN", dsn)
    monkeypatch.setenv("ORACLE_PAPER_ACCOUNT_ID", account_id)
    original = PaperAccountTransaction.reconcile
    calls = 0

    async def fail_after_writes(self: PaperAccountTransaction) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected failure after database writes")
        await original(self)

    request = OrderRequest(
        request_id="integration-rollback-1",
        instrument_id="AAPL",
        side="buy",
        quantity=Decimal("3"),
        source="cli",
    )
    async with _service(dsn, account_id) as service:
        with monkeypatch.context() as patch:
            patch.setattr(PaperAccountTransaction, "reconcile", fail_after_writes)
            with pytest.raises(RuntimeError, match="injected failure"):
                await service.submit(request, reference_prices={"AAPL": Decimal("200")})
            assert calls == 2

    repo = await PaperExecutionRepository.create(dsn=dsn, account_id=account_id)
    try:
        async with repo.account_transaction() as tx:
            assert await tx.find("integration-rollback-1", "unused") is None
        state = await repo.recover()
        assert state.cash == Decimal("100000")
        assert state.positions == {}
    finally:
        await repo.close()


@pytest.mark.parametrize(
    ("table", "event"),
    [
        pytest.param("orders", "INSERT", id="order"),
        pytest.param("fills", "INSERT", id="fill"),
        pytest.param("paper_cash_entries", "INSERT", id="cash"),
        pytest.param("accounts", "UPDATE", id="cash-balance"),
        pytest.param("positions", "INSERT OR UPDATE", id="position"),
        pytest.param("outbox", "INSERT", id="outbox"),
    ],
)
async def test_transaction_rolls_back_after_each_paper_write(
    paper_account: tuple[str, str],
    disposable_postgres: PostgresTestEndpoints,
    monkeypatch: pytest.MonkeyPatch,
    table: str,
    event: str,
) -> None:
    dsn, account_id = paper_account
    monkeypatch.setenv("ORACLE_MODE", "paper")
    monkeypatch.setenv("ORACLE_PAPER_API_KEY", "integration-test-key")
    seed = OrderRequest(
        request_id="seed-before-fault",
        instrument_id="SPY",
        side="buy",
        quantity=Decimal(2),
        source="cli",
    )
    request = seed.model_copy(update={"request_id": "rollback-at-write", "quantity": Decimal(3)})
    async with _service(dsn, account_id) as service:
        assert (
            await service.submit(seed, reference_prices={"SPY": Decimal(100)})
        ).order.status == "filled"
        state_before = await service.paper_state()
        before = await _snapshot(dsn, account_id, all_outbox=True)
        async with _fail_after_paper_write(
            disposable_postgres.migration_dsn, account_id, table, event
        ):
            with pytest.raises(
                asyncpg.RaiseError, match=f"injected PostgreSQL fault after {table} write"
            ):
                await service.submit(request, reference_prices={"SPY": Decimal(200)})
            assert await _snapshot(dsn, account_id, all_outbox=True) == before

    async with _service(dsn, account_id) as restarted:
        assert await restarted.paper_state() == state_before
    assert await _snapshot(dsn, account_id, all_outbox=True) == before


async def test_retry_replays_receipt_after_post_commit_fault(
    paper_account: tuple[str, str],
    disposable_postgres: PostgresTestEndpoints,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dsn, account_id = paper_account
    reader_dsn = disposable_postgres.reader_dsn
    monkeypatch.setenv("ORACLE_MODE", "paper")
    monkeypatch.setenv("ORACLE_PAPER_API_KEY", "integration-test-key")
    request = OrderRequest(
        request_id="lost-committed-receipt",
        instrument_id="SPY",
        side="buy",
        quantity=Decimal(2),
        source="cli",
    )
    before = await _snapshot(reader_dsn, account_id, all_outbox=True)
    committed_receipt: ExecutionReceipt | None = None
    async with _service(dsn, account_id) as service:
        real_submit = service._submit_durable

        async def lose_receipt(
            request: OrderRequest, prices: dict[str, Decimal]
        ) -> ExecutionReceipt:
            nonlocal committed_receipt
            # _submit_durable exits the real PostgreSQL transaction before returning.
            committed_receipt = await real_submit(request, prices)
            raise RuntimeError("injected failure after commit before returning receipt")

        with monkeypatch.context() as patch:
            patch.setattr(service, "_submit_durable", lose_receipt)
            with pytest.raises(RuntimeError, match="injected failure after commit"):
                await service.submit(request, reference_prices={"SPY": Decimal(100)})

        # A separate connection must see the commit before the writer shuts down.
        after_commit = await _snapshot(reader_dsn, account_id, all_outbox=True)
    assert committed_receipt is not None and not committed_receipt.replayed
    assert committed_receipt.order.status == "filled"
    (order,) = after_commit["orders"]
    (fill,) = after_commit["fills"]
    assert _receipt_identity(committed_receipt) == (
        str(order["order_id"]),
        fill["broker_fill_id"],
        order["broker_order_id"],
        fill["fill_time"].isoformat(),
        fill["quantity"],
        fill["price"],
        fill["commission"],
    )
    assert len(after_commit["paper_cash_entries"]) == 2
    (position,) = after_commit["positions"]
    assert position["quantity"] == request.quantity
    (account,) = after_commit["accounts"]
    assert account["current_balance"] == Decimal("99799.90")
    assert account["version"] == before["accounts"][0]["version"] + 1
    outbox = after_commit["outbox"]
    (event,) = [row for row in outbox if row["aggregate_id"] == str(order["order_id"])]
    assert event["event_type"] == "paper.execution.committed"
    assert [row for row in outbox if row != event] == before["outbox"]

    async with _service(dsn, account_id) as restarted:
        replay = await restarted.submit(request, reference_prices={"SPY": Decimal(999)})
        assert replay == replace(committed_receipt, replayed=True)
    assert await _snapshot(reader_dsn, account_id, all_outbox=True) == after_commit


async def test_cli_and_runner_use_same_postgres_account(
    paper_account: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from application.contracts import OrderIntent
    from apps.cli.trade_commands import handle_trade_list, handle_trade_submit
    from execution.runner import PaperRunner, PaperRunnerConfig

    dsn, account_id = paper_account
    monkeypatch.setenv("ORACLE_MODE", "paper")
    monkeypatch.setenv("ORACLE_PAPER_API_KEY", "integration-test-key")
    monkeypatch.setenv("ORACLE_PAPER_POSTGRES_DSN", dsn)
    monkeypatch.setenv("ORACLE_PAPER_ACCOUNT_ID", account_id)
    args = argparse.Namespace(
        instrument="SPY",
        side="buy",
        qty=Decimal("2"),
        client_order_id="command-1",
        reference_price=Decimal(100),
        order_type="market",
        time_in_force="day",
        price=None,
        algo=None,
        algo_config=None,
        dry_run=False,
    )
    assert await asyncio.gather(handle_trade_submit(args), handle_trade_submit(args)) == [0, 0]
    assert "Existing receipt returned" in capsys.readouterr().out
    assert await handle_trade_list(argparse.Namespace()) == 0
    assert "SPY | filled" in capsys.readouterr().out

    class PriceProvider:
        async def get_prices(self, symbols: list[str]) -> dict[str, Decimal]:
            return dict.fromkeys(symbols, Decimal(100))

    class SyntheticSignal:
        async def generate_intents(
            self, *, symbols: list[str], prices: dict[str, Decimal], positions: dict[str, Decimal]
        ) -> list[OrderIntent]:
            assert symbols == ["SPY"]
            assert positions == {"SPY": Decimal(_expected_start)}
            return [
                OrderIntent(
                    "SPY",
                    "buy",
                    Decimal(1),
                    prices["SPY"],
                    strategy="fixture",
                    intent_id="runner-fixture-1",
                )
            ]

    # Exercise the worker's writer composition with an injected fixture,
    # never by enabling a research strategy in the smoke entrypoint.
    for _expected_start, expected_fills in [(2, 1), (3, 0)]:
        async with _service(dsn, account_id) as service:
            cfg = PaperRunnerConfig(db_path=str(tmp_path / "paper.db"), symbols=["SPY"])
            runner = PaperRunner(
                cfg,
                price_provider=PriceProvider(),
                signal_source=SyntheticSignal(),
                execution_service=service,
            )
            await runner.setup()
            try:
                cycle = await runner._run_one_cycle()
                assert len(cycle.fills) == expected_fills
                assert cycle.equity == Decimal("99999.85")
                before_restart = await service.paper_state()
                assert before_restart.positions == {"SPY": Decimal(3)}
                assert before_restart.cash == Decimal("99699.85")
            finally:
                await runner.shutdown()


@pytest.mark.parametrize(
    "override",
    [
        {"side": "sell"},
        {"quantity": Decimal(3)},
        {"instrument_id": "AAPL"},
        {"source": "paper_strategy"},
        {"strategy_id": "other-strategy"},
    ],
    ids=["side", "quantity", "instrument", "source", "strategy"],
)
async def test_same_key_with_different_payload_has_zero_effects(
    paper_account: tuple[str, str], monkeypatch: pytest.MonkeyPatch, override: dict[str, object]
) -> None:
    dsn, account = paper_account
    monkeypatch.setenv("ORACLE_MODE", "paper")
    monkeypatch.setenv("ORACLE_PAPER_API_KEY", "integration-test-key")
    request = OrderRequest(
        request_id="conflicting-key",
        instrument_id="SPY",
        side="buy",
        quantity=Decimal(2),
        source="cli",
    )
    reference = {"SPY": Decimal(100), "AAPL": Decimal(200)}
    async with _service(dsn, account) as service:
        assert (await service.submit(request, reference_prices=reference)).order.status == "filled"
        before = await _snapshot(dsn, account, all_outbox=True)
        with pytest.raises(PaperOrderConflictError):
            await service.submit(request.model_copy(update=override), reference_prices=reference)
        assert await _snapshot(dsn, account, all_outbox=True) == before


async def test_same_key_is_independent_and_reconciliation_is_account_scoped(
    new_account: Callable[[], Awaitable[tuple[str, str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    dsn, first_account = await new_account()
    _, second_account = await new_account()
    monkeypatch.setenv("ORACLE_MODE", "paper")
    monkeypatch.setenv("ORACLE_PAPER_API_KEY", "integration-test-key")
    request = OrderRequest(
        request_id="shared-key", instrument_id="SPY", side="buy", quantity=Decimal(2), source="cli"
    )
    second_empty = await _snapshot(dsn, second_account)
    assert all(
        not second_empty[name]
        for name in ("orders", "fills", "positions", "paper_cash_entries", "outbox")
    )
    async with _service(dsn, first_account) as first:
        receipt = await first.submit(request, reference_prices={"SPY": Decimal(100)})
        assert receipt.order.status == "filled"
    assert await _snapshot(dsn, second_account) == second_empty
    first_after = await _snapshot(dsn, first_account)
    async with _service(dsn, second_account) as second:
        assert (await second.paper_state()).positions == {}
        other = await second.submit(request, reference_prices={"SPY": Decimal(200)})
        assert other.order.status == "filled" and not other.replayed
        assert _receipt_identity(other)[:3] != _receipt_identity(receipt)[:3]
        assert (await second.paper_state()).cash == Decimal("99599.80")
    assert await _snapshot(dsn, first_account) == first_after
    second_after = await _snapshot(dsn, second_account)
    for name, count in (
        ("orders", 1),
        ("fills", 1),
        ("positions", 1),
        ("paper_cash_entries", 2),
        ("outbox", 1),
    ):
        assert len(first_after[name]) == len(second_after[name]) == count
        assert first_after[name] != second_after[name]
    assert {row["client_order_id"] for row in first_after["orders"] + second_after["orders"]} == {
        "shared-key"
    }

    # Only corruption of the selected account should block its recovery.
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(
            "UPDATE outbox SET payload=payload-'fill_id' WHERE aggregate_id=$1",
            receipt.order.order_id,
        )
    finally:
        await conn.close()
    with pytest.raises(PaperStateError, match="reconciliation failed"):
        async with _service(dsn, first_account):
            pytest.fail("Inconsistent account must not open")
    assert await _snapshot(dsn, second_account) == second_after
    async with _service(dsn, second_account) as second:
        assert (await second.paper_state()).positions == {"SPY": Decimal(2)}


async def test_api_reads_ledger_with_select_only_role_and_fails_closed_on_drift(
    paper_account: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    disposable_postgres: PostgresTestEndpoints,
) -> None:
    from apps.api.config import APISettings
    from apps.api.main import create_app

    dsn, account_id = paper_account
    monkeypatch.setenv("ORACLE_MODE", "paper")
    monkeypatch.setenv("ORACLE_PAPER_API_KEY", "integration-test-key")
    request = OrderRequest(
        request_id="seed-for-api",
        instrument_id="SPY",
        side="buy",
        quantity=Decimal(2),
        source="cli",
    )
    async with _service(dsn, account_id) as service:
        receipt = await service.submit(request, reference_prices={"SPY": Decimal(100)})
        assert receipt.order.status == "filled"
    # The read API needs no execution secret, and rejects an owner/writer DSN.
    monkeypatch.delenv("ORACLE_PAPER_API_KEY")
    monkeypatch.setenv("ORACLE_API_KEY_ROLE_VIEWER", "readonly")
    monkeypatch.setenv("ORACLE_API_KEY_VIEWER", "fixture-viewer")
    headers = {"X-API-Key": "fixture-viewer"}
    writer_app = create_app(APISettings(paper_read_dsn=dsn, paper_account_id=account_id))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=writer_app), base_url="http://local-test"
    ) as client:
        assert (await client.get("/api/ready")).status_code == 503
        unavailable = await client.get("/api/v1/paper/account", headers=headers)
        assert unavailable.status_code == 503
        assert unavailable.json() == {"detail": "Paper account unavailable"}

    app = create_app(
        APISettings(paper_read_dsn=disposable_postgres.reader_dsn, paper_account_id=account_id)
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local-test"
    ) as client:
        assert (await client.get("/api/ready")).status_code == 200
        response = await client.get("/api/v1/paper/account", headers=headers)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        snapshot = response.json()
        assert snapshot["source"] == "postgresql"
        assert Decimal(snapshot["cash"]) == Decimal("99799.90")
        assert snapshot["positions"] == [
            {"instrument_id": "SPY", "quantity": "2.00000000", "entry_price": "100.05000000"}
        ]
        assert [r["order_id"] for r in snapshot["recent_orders"]] == [receipt.order.order_id]
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(
                "UPDATE accounts SET current_balance=current_balance+1 WHERE account_id=$1",
                UUID(account_id),
            )
        finally:
            await conn.close()
        assert (await client.get("/api/ready")).status_code == 503
        response = await client.get("/api/v1/paper/account", headers=headers)
        assert response.status_code == 503
        assert response.json() == {"detail": "Paper account unavailable"}
        counters = (await client.get("/metrics")).text
        assert 'oracle_api_paper_probe_total{result="ok"} 1' in counters
        assert 'oracle_api_paper_probe_total{result="failed"} 1' in counters
