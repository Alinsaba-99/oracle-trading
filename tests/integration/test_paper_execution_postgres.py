"""Real PostgreSQL tests for canonical durable PAPER order execution.

Set ORACLE_TEST_PAPER_DSN to a disposable test database. The suite creates
its own account and verifies restart idempotency plus transactional rollback.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest

from core.paper_execution_repository import (
    PaperAccountTransaction,
    PaperExecutionRepository,
    PaperStateError,
    create_paper_account,
)
from execution.application_service import PaperExecutionApplicationService
from execution.brokers.paper import PaperBroker
from execution.order_manager.types import OrderRequest

_DSN = os.environ.get("ORACLE_TEST_PAPER_DSN", "").strip()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _DSN, reason="disposable PostgreSQL DSN not set"),
]


@pytest.fixture
async def paper_account() -> AsyncIterator[tuple[str, str]]:
    account_id = str(uuid4())
    assert _DSN
    from scripts.migrate_postgres import migrate

    await migrate(_DSN)
    await create_paper_account(dsn=_DSN, account_id=account_id, initial_balance=Decimal("100000"))
    try:
        yield _DSN, account_id
    finally:
        await _delete_account(_DSN, account_id)


async def _delete_account(dsn: str, account_id: str) -> None:
    conn = await asyncpg.connect(dsn)
    try:
        async with conn.transaction():
            await conn.execute(
                "DELETE FROM paper_cash_entries WHERE account_id=$1", UUID(account_id)
            )
            await conn.execute(
                "DELETE FROM outbox WHERE aggregate_id IN "
                "(SELECT order_id::text FROM orders WHERE account_id=$1)",
                UUID(account_id),
            )
            await conn.execute("DELETE FROM positions WHERE account_id=$1", UUID(account_id))
            await conn.execute("DELETE FROM fills WHERE account_id=$1", UUID(account_id))
            await conn.execute("DELETE FROM orders WHERE account_id=$1", UUID(account_id))
            await conn.execute("DELETE FROM accounts WHERE account_id=$1", UUID(account_id))
    finally:
        await conn.close()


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

    async with _service(dsn, account_id) as restarted:
        duplicate = await restarted.submit(request, reference_prices={"SPY": Decimal("999")})
        assert duplicate.replayed is True
        assert duplicate.order.order_id == first.order.order_id
        assert duplicate.fills == first.fills
        assert (await restarted.paper_state()).positions == {"SPY": Decimal("5")}

    conn = await asyncpg.connect(dsn)
    try:
        counts = await conn.fetchrow(
            """SELECT (SELECT count(*) FROM orders WHERE account_id=$1) orders,
                      (SELECT count(*) FROM fills WHERE account_id=$1) fills,
                      (SELECT count(*) FROM outbox WHERE aggregate_id=(
                         SELECT order_id::text FROM orders WHERE account_id=$1
                       ) AND event_type='paper.execution.committed') outbox""",
            UUID(account_id),
        )
        assert counts["orders"] == counts["fills"] == counts["outbox"] == 1
    finally:
        await conn.close()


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


async def test_reconciliation_is_scoped_to_the_configured_account(
    paper_account: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    dsn, first_account = paper_account
    second_account = str(uuid4())
    await create_paper_account(
        dsn=dsn, account_id=second_account, initial_balance=Decimal("100000")
    )
    monkeypatch.setenv("ORACLE_MODE", "paper")
    monkeypatch.setenv("ORACLE_PAPER_API_KEY", "integration-test-key")

    request = OrderRequest(
        request_id="shared-key", instrument_id="SPY", side="buy", quantity=Decimal(2), source="cli"
    )
    try:
        async with _service(dsn, first_account) as first:
            receipt = await first.submit(request, reference_prices={"SPY": Decimal(100)})
            assert receipt.order.status == "filled"

        async with _service(dsn, second_account) as second:
            assert (await second.paper_state()).positions == {}
            other = await second.submit(request, reference_prices={"SPY": Decimal(200)})
            assert other.order.status == "filled" and not other.replayed
            assert other.order.order_id != receipt.order.order_id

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
        async with _service(dsn, second_account) as second:
            assert (await second.paper_state()).positions == {"SPY": Decimal(2)}
    finally:
        await _delete_account(dsn, second_account)


@asynccontextmanager
async def _reader_dsn(dsn: str) -> AsyncIterator[str]:
    """Provision an actual SELECT-only identity in the disposable test database."""
    role = f"test_paper_reader_{uuid4().hex}"
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(f"CREATE ROLE {role} LOGIN NOSUPERUSER NOINHERIT")
        try:
            await conn.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
            await conn.execute(
                "GRANT SELECT ON accounts, orders, fills, positions, outbox, "
                f"paper_cash_entries, schema_migrations TO {role}"
            )
            url = urlsplit(dsn)
            query = dict(parse_qsl(url.query, keep_blank_values=True))
            query.pop("password", None)
            query["user"] = role
            # The hermetic test cluster permits local socket authentication.
            yield urlunsplit(
                url._replace(netloc=url.netloc.rsplit("@", 1)[-1], query=urlencode(query))
            )
        finally:
            await conn.execute(f"DROP OWNED BY {role}")
            await conn.execute(f"DROP ROLE {role}")
    finally:
        await conn.close()


async def test_api_reads_ledger_with_select_only_role_and_fails_closed_on_drift(
    paper_account: tuple[str, str], monkeypatch: pytest.MonkeyPatch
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
    owner_app = create_app(APISettings(paper_read_dsn=dsn, paper_account_id=account_id))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=owner_app), base_url="http://local-test"
    ) as client:
        assert (await client.get("/api/ready")).status_code == 503
        unavailable = await client.get("/api/v1/paper/account", headers=headers)
        assert unavailable.status_code == 503
        assert unavailable.json() == {"detail": "Paper account unavailable"}

    async with _reader_dsn(dsn) as reader:
        app = create_app(APISettings(paper_read_dsn=reader, paper_account_id=account_id))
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
