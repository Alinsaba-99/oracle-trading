"""AC-02: passive Intel alongside the durable PAPER risk and execution path."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import asyncpg
import pytest

from alerting.events import Alerter
from alerting.types import AlertEvent, AlertKind
from application.contracts import OrderIntent
from core.paper_execution_repository import (
    PaperExecutionRepository,
    PaperStateError,
    create_paper_account,
)
from execution.application_service import ExecutionReceipt, PaperExecutionApplicationService
from execution.brokers.paper import PaperBroker
from execution.order_manager.types import OrderRequest
from execution.runner import PaperRunner, PaperRunnerConfig
from execution.store import ExecutionStore
from tests.integration.disposable import PostgresTestEndpoints, postgres_endpoints

if TYPE_CHECKING:
    from intel_bridge.shadow_runner import IntelShadowRunner
    from tests.integration.intel_stack import IntelTestStack

pytestmark = pytest.mark.integration

_START_NS = 1_796_049_060_001_949_000
_NS = 1_000_000_000
_SYMBOLS = ("SPY", "QQQ")
_CASH = Decimal("100000")


@dataclass(frozen=True)
class Tick:
    ns: int
    prices: tuple[Decimal, Decimal]
    orders: tuple[tuple[str, str, str, int], ...]


_TICKS = (
    Tick(
        _START_NS,
        (Decimal(100), Decimal(200)),
        (("quant-open", "SPY", "buy", 4), ("quant-cap-veto", "QQQ", "buy", 60)),
    ),
    Tick(
        _START_NS + _NS,
        (Decimal(120), Decimal(200)),
        (
            ("quant-reduce", "SPY", "sell", 1),
            ("quant-short-veto", "SPY", "sell", 4),
            ("quant-diversify", "QQQ", "buy", 2),
        ),
    ),
    Tick(_START_NS + 2 * _NS, (Decimal(130), Decimal(220)), (("quant-trim", "QQQ", "sell", 1),)),
)


@dataclass
class Tape:
    """Only the exogenous market/quant data is synthetic; the runner does the rest."""

    ticks: tuple[Tick, ...] = _TICKS
    price_available: bool = True
    tick: int = -1
    signal_calls: int = 0
    starts: list[float] = field(default_factory=list)

    async def get_prices(self, symbols: list[str]) -> dict[str, Decimal]:
        assert tuple(symbols) == _SYMBOLS
        self.starts.append(asyncio.get_running_loop().time())
        self.tick += 1
        assert self.tick < len(self.ticks)
        prices = dict(zip(symbols, self.ticks[self.tick].prices, strict=True))
        if not self.price_available:
            del prices["SPY"]
        return prices

    async def generate_intents(
        self, *, symbols: list[str], prices: dict[str, Decimal], positions: dict[str, Decimal]
    ) -> list[OrderIntent]:
        assert tuple(symbols) == _SYMBOLS and positions.keys() <= prices.keys()
        self.signal_calls += 1
        return [
            OrderIntent(symbol, side, Decimal(qty), prices[symbol], "ac-02-frozen", intent_id=key)
            for key, symbol, side, qty in self.ticks[self.tick].orders
        ]


class RecordingService(PaperExecutionApplicationService):
    """Record the actual runner → service calls and their unmodified risk receipts."""

    def __init__(self, repository: PaperExecutionRepository, tape: Tape) -> None:
        super().__init__(PaperBroker(), repository=repository)
        self.tape = tape
        self.emitted: list[dict[str, object]] = []

    async def submit(
        self,
        request: OrderRequest,
        *,
        reference_prices: dict[str, Decimal],
        positions: dict[str, Decimal] | None = None,
    ) -> ExecutionReceipt:
        receipt = await super().submit(
            request, reference_prices=reference_prices, positions=positions
        )
        assert receipt.order.request_id == request.request_id
        price = reference_prices.get(request.instrument_id)
        self.emitted.append(
            {
                "ns": self.tape.ticks[self.tape.tick].ns,
                "intent_id": request.request_id,
                "instrument": request.instrument_id,
                "side": request.side,
                "quantity": str(request.quantity),
                "reference_price": str(price) if price is not None else None,
                "risk_status": receipt.order.status,
                "risk_error": receipt.order.error,
                "replayed": receipt.replayed,
                "fills": [
                    [str(fill.quantity), str(fill.price), str(fill.commission)]
                    for fill in receipt.fills
                ],
            }
        )
        return receipt


class DisposableRunner(PaperRunner):
    async def _install_signal_handlers(self) -> None:
        # The test owns this task, not pytest's process-level SIGINT/SIGTERM handlers.
        pass


@asynccontextmanager
async def _paper_runner(
    pg: PostgresTestEndpoints,
    account: UUID,
    path: Path,
    tape: Tape,
    *,
    interval: float = 0.01,
    alerter: Alerter | None = None,
) -> AsyncIterator[tuple[DisposableRunner, RecordingService]]:
    repo = await PaperExecutionRepository.create(dsn=pg.paper_dsn, account_id=str(account))
    service = RecordingService(repo, tape)
    runner = DisposableRunner(
        PaperRunnerConfig(
            db_path=str(path), symbols=list(_SYMBOLS), tick_interval_s=interval, heartbeat_cycle_s=1
        ),
        price_provider=tape,
        signal_source=tape,
        execution_service=service,
        alerter=alerter,
    )
    try:
        await runner.setup()
        yield runner, service
    finally:
        try:
            await runner.shutdown()
        finally:
            await repo.close()


async def _new_account(pg: PostgresTestEndpoints) -> UUID:
    account = uuid4()
    await create_paper_account(dsn=pg.migration_dsn, account_id=str(account), initial_balance=_CASH)
    return account


# All financial relations guarded from the Intel role. Capture full rows with the
# independent SELECT-only role, including outbox rows with NO associated order.
_KEYS = {
    "accounts": "account_id",
    "orders": "order_id",
    "fills": "fill_id",
    "positions": "position_id",
    "paper_cash_entries": "fill_id,component",
    "outbox": "outbox_id",
    "account_snapshots": "snapshot_id",
}
_APPEND = ("orders", "fills", "paper_cash_entries", "outbox", "account_snapshots")
type Snapshot = dict[str, list[dict[str, Any]]]


async def _snapshot(pg: PostgresTestEndpoints) -> Snapshot:
    conn = await asyncpg.connect(pg.reader_dsn, timeout=3, command_timeout=3)
    try:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            assert await conn.fetchval("SELECT current_user") == "oracle_reader"
            return {
                table: [
                    json.loads(row[0], parse_float=Decimal)
                    for row in await conn.fetch(
                        f"SELECT to_jsonb(t)::text FROM public.{table} t ORDER BY {key}"
                    )
                ]
                for table, key in _KEYS.items()
            }
    finally:
        await conn.close()


def _split(snapshot: Snapshot, account: UUID) -> tuple[Snapshot, Snapshot]:
    order_ids = {o["order_id"] for o in snapshot["orders"] if o["account_id"] == str(account)}
    own: Snapshot = {table: [] for table in _KEYS}
    other: Snapshot = {table: [] for table in _KEYS}
    for table, rows in snapshot.items():
        for row in rows:
            belongs = (
                row["aggregate_id"] in order_ids
                if table == "outbox"
                else row["account_id"] == str(account)
            )
            (own if belongs else other)[table].append(row)
    return own, other


# Normalize only independently generated UUIDs / DB-clock timestamps when
# comparing fresh accounts. Validate UUID-bearing links before substitution;
# retain every financial field (Decimals serialized as exact strings), version,
# lifecycle/error field and event payload. Same-account checks use raw rows.
_DB_TIMES = {
    "accounts": ("created_at", "updated_at"),
    "orders": ("created_at", "submitted_at", "filled_at", "updated_at"),
    "fills": ("fill_time",),
    "positions": ("as_of",),
    "outbox": ("created_at", "updated_at"),
}


def _canonical(own: Snapshot, committed: list[str]) -> Snapshot:
    orders = {o["order_id"]: o["client_order_id"] for o in own["orders"]}
    fills = {f["fill_id"]: orders[f["order_id"]] for f in own["fills"]}
    assert len(set(orders.values())) == len(orders) and len(set(fills.values())) == len(fills)
    assert set(orders.values()) == set(fills.values()) == set(committed)
    result: Snapshot = {table: [] for table in _KEYS}
    for table, rows in own.items():
        for original in rows:
            row = {k: v for k, v in original.items() if k not in _DB_TIMES.get(table, ())}
            if "account_id" in row:
                row["account_id"] = "stage1-account"
            if table == "orders":
                assert row["broker_order_id"] == f"paper:{original['order_id']}"
                row["order_id"] = orders[original["order_id"]]
                row["broker_order_id"] = f"paper:{row['order_id']}"
            elif table == "fills":
                assert row["broker_fill_id"] == original["fill_id"]
                row["order_id"] = orders[original["order_id"]]
                row["fill_id"] = row["broker_fill_id"] = fills[original["fill_id"]]
            elif table == "positions":
                row["position_id"] = row["instrument_id"]
            elif table == "paper_cash_entries":
                row["fill_id"] = fills[original["fill_id"]]
            elif table == "outbox":
                payload = original["payload"]
                assert payload["order_id"] == original["aggregate_id"]
                key = orders[original["aggregate_id"]]
                assert fills[payload["fill_id"]] == key
                row["payload"] = {**payload, "order_id": key, "fill_id": key}
                row["outbox_id"] = row["aggregate_id"] = key
            result[table].append(row)
    assert result["account_snapshots"] == []
    for table, column in {
        "orders": "order_id",
        "fills": "fill_id",
        "outbox": "aggregate_id",
    }.items():
        result[table].sort(key=lambda row, column=column: committed.index(row[column]))
    result["positions"].sort(key=lambda row: row["instrument_id"])
    result["paper_cash_entries"].sort(
        key=lambda row: (committed.index(row["fill_id"]), row["component"])
    )
    return result


def _encoded(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


async def _replay(pg: PostgresTestEndpoints, account: UUID, path: Path) -> str:
    own, outside = _split(await _snapshot(pg), account)
    [initial] = own["accounts"]
    assert initial["initial_balance"] == initial["current_balance"] == _CASH
    assert initial["version"] == 1 and not any(own[table] for table in _KEYS if table != "accounts")
    committed: list[str] = []
    ledger = [_canonical(own, committed)]
    async with _paper_runner(pg, account, path, Tape()) as (runner, service):
        for index, tick in enumerate(_TICKS, start=1):
            next_index = len(service.emitted)
            cycle = await runner._run_one_cycle()
            assert cycle.cycle_index == index and not cycle.missing_prices
            assert cycle.intents_submitted == cycle.intents_with_price == len(tick.orders)
            emitted = service.emitted[next_index:]
            fills = [str(row["intent_id"]) for row in emitted if row["risk_status"] == "filled"]
            assert len(cycle.fills) == len(fills)
            committed.extend(fills)
            after, after_outside = _split(await _snapshot(pg), account)
            assert outside == after_outside
            for table in _APPEND:
                assert all(row in after[table] for row in own[table]), table
            # Preserve the independently committed order (commits are sequential
            # within a tick). Never sort filled intents by stable request id.
            orders = sorted(after["orders"], key=lambda o: o["submitted_at"])
            assert [row["client_order_id"] for row in orders] == committed
            assert len({row["submitted_at"] for row in orders}) == len(committed)
            assert len(after["paper_cash_entries"]) == 2 * len(committed)
            assert len(after["outbox"]) == len(committed)
            own = after
            ledger.append(_canonical(own, committed))
    return _encoded({"emitted": service.emitted, "ledger": ledger})


def _assert_positive_control(output: str) -> None:
    observed = json.loads(output)
    rows = observed["emitted"]
    assert [
        (
            row["ns"],
            row["intent_id"],
            row["instrument"],
            row["side"],
            row["quantity"],
            row["reference_price"],
        )
        for row in rows
    ] == [
        (tick.ns, key, symbol, side, str(quantity), str(tick.prices[_SYMBOLS.index(symbol)]))
        for tick in _TICKS
        for key, symbol, side, quantity in tick.orders
    ]
    assert [row["risk_status"] for row in rows] == [
        "filled",
        "rejected",
        "filled",
        "rejected",
        "filled",
        "filled",
    ]
    assert rows[1]["risk_error"].startswith("Order notional exceeds paper cap")
    assert rows[3]["risk_error"] == "Sell order would open or increase a short position"
    assert not any(row["replayed"] for row in rows)
    final = observed["ledger"][-1]
    assert Decimal(final["accounts"][0]["current_balance"]) == Decimal("99539.43")
    assert [(r["instrument_id"], Decimal(r["quantity"])) for r in final["positions"]] == [
        ("QQQ", Decimal(1)),
        ("SPY", Decimal(3)),
    ]


def _assert_no_intel_imports() -> None:
    assert not {name.partition(".")[0] for name in sys.modules} & {
        "intel_bridge",
        "intel_contracts",
        "oracle_intel",
        "nats",
    }


async def _control_child(pg: PostgresTestEndpoints, path: Path) -> None:
    _assert_no_intel_imports()
    account = await _new_account(pg)
    output = await _replay(pg, account, path)
    _assert_no_intel_imports()
    print(output)


@pytest.fixture(scope="module")
def frozen_control(
    disposable_postgres: PostgresTestEndpoints, tmp_path_factory: pytest.TempPathFactory
) -> str:
    # No pytest collection/conftest, Intel module, NATS import or endpoint in the
    # control process. Carry only synthetic harness credentials in its environment,
    # never on the command line. The child repeats the harness endpoint preflight.
    pg = disposable_postgres
    scratch = tmp_path_factory.mktemp("stage1-control")
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "tests.integration.test_intel_stage1_equivalence",
            str(scratch / "paper.db"),
        ],
        cwd=Path(__file__).resolve().parents[2],
        env={
            "HOME": str(scratch),
            "TMPDIR": str(scratch),
            "TZ": "UTC",
            "LANG": "C.UTF-8",
            "UV_NO_ENV_FILE": "1",
            "PYTHON_DOTENV_DISABLED": "1",
            "UV_OFFLINE": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "POLARS_MAX_THREADS": "4",
            "OMP_NUM_THREADS": "1",
            "ORACLE_MODE": "paper",
            "ORACLE_PAPER_API_KEY": "stage1-fixture-only",
            "ORACLE_TEST_RUN_ID": urlsplit(pg.paper_dsn).path.removeprefix("/oracle_test_"),
            "ORACLE_TEST_PAPER_DSN": pg.paper_dsn,
            "ORACLE_TEST_MIGRATION_DSN": pg.migration_dsn,
            "ORACLE_TEST_READER_DSN": pg.reader_dsn,
            "ORACLE_TEST_INTEL_DSN": pg.intel_dsn,
        },
        text=True,
        capture_output=True,
        check=False,
        timeout=25,
    )
    diagnostic = result.stderr
    for dsn in (pg.paper_dsn, pg.migration_dsn, pg.reader_dsn, pg.intel_dsn):
        diagnostic = diagnostic.replace(dsn, "<disposable-dsn>")
    assert result.returncode == 0, diagnostic
    output = result.stdout.strip()
    _assert_positive_control(output)
    return output


def _record_digest(request: pytest.FixtureRequest, output: str) -> None:
    request.node.user_properties.append(
        ("ac02_ledger_sha256", sha256(_encoded(json.loads(output)["ledger"]).encode()).hexdigest())
    )
    request.node.user_properties.append(("ac02_trace_sha256", sha256(output.encode()).hexdigest()))


def test_stage1_unloaded_control(frozen_control: str, request: pytest.FixtureRequest) -> None:
    _record_digest(request, frozen_control)


@pytest.fixture
def paper_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORACLE_MODE", "paper")
    monkeypatch.setenv("ORACLE_PAPER_API_KEY", "stage1-fixture-only")


@dataclass
class BrokerLink:
    """Test-owned observer-side TCP path; the fixture broker itself is never stopped."""

    url: str = field(default="", repr=False)
    blackhole: bool = False
    sockets: set[asyncio.StreamWriter] = field(default_factory=set)
    dropped_pull: asyncio.Event = field(default_factory=asyncio.Event)

    async def forward(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, from_observer: bool
    ) -> None:
        try:
            while data := await reader.read(64 * 1024):
                if not self.blackhole:
                    writer.write(data)
                    await writer.drain()
                elif from_observer and b"$JS.API.CONSUMER.MSG.NEXT." in data:
                    self.dropped_pull.set()
        except ConnectionError:
            pass  # Expected when the test aborts the transport.
        finally:
            writer.close()

    def disconnect(self) -> None:
        for writer in self.sockets:
            writer.transport.abort()


@asynccontextmanager
async def _broker_link(server_url: str) -> AsyncIterator[BrokerLink]:
    broker = urlsplit(server_url)  # Endpoint was preflighted by disposable_nats.
    assert broker.hostname == "127.0.0.1" and broker.port is not None and broker.username
    link = BrokerLink()
    tasks: set[asyncio.Task[None]] = set()

    async def connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        link.sockets.add(writer)
        try:
            upstream, socket = await asyncio.open_connection("127.0.0.1", broker.port)
            link.sockets.add(socket)
            try:
                await asyncio.gather(
                    link.forward(reader, socket, from_observer=True),
                    link.forward(upstream, writer, from_observer=False),
                )
            finally:
                socket.close()
        finally:
            writer.close()

    def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        tasks.add(asyncio.create_task(connect(reader, writer)))

    server = await asyncio.start_server(accept, host="127.0.0.1", port=0)
    try:
        [listener] = server.sockets
        proxy_port = listener.getsockname()[1]
        link.url = f"nats://{broker.username}@127.0.0.1:{proxy_port}"
        yield link
    finally:
        server.close()
        link.disconnect()
        await asyncio.gather(*tasks)
        await server.wait_closed()


@asynccontextmanager
async def _observer(stack: IntelTestStack, link: BrokerLink) -> AsyncIterator[IntelShadowRunner]:
    # Deliberately lazy: the clean control child executes the same PAPER code
    # without even importing intel_bridge or the NATS client.
    from nats import connect

    from intel_bridge.shadow_runner import IntelShadowRunner

    connection = await connect(link.url, allow_reconnect=False, connect_timeout=3)
    try:
        runner = IntelShadowRunner(
            connection, stack.repository, clock=lambda: _START_NS, quote_synthetic=True
        )
        assert await runner.start(), runner.last_error
        try:
            yield runner
        finally:
            await runner.stop()
    finally:
        await connection.close()


async def _stage(
    case: str, stack: IntelTestStack, runner: IntelShadowRunner, pg: PostgresTestEndpoints
) -> None:
    from intel_contracts import SIGNALS_STREAM, quote_from_book
    from intel_contracts.vocab import MAX_EXECUTABLE_STALENESS_SEC
    from msgspec.structs import replace

    from intel_bridge.contracts import decode_shock_signal
    from intel_bridge.reader import reader_connection
    from intel_bridge.repository import PersistOutcome
    from tests.unit.test_intel_bridge import fixture_payload, make_signal_at

    base = decode_shock_signal(fixture_payload())
    age = int(MAX_EXECUTABLE_STALENESS_SEC) + 1 if case == "stale" else 1
    # Target the same instrument the quant tape buys and later reduces, with a
    # different quote and opposite signed edge to make accidental coupling visible.
    book = quote_from_book(
        ticker="SPY",
        venue_track="DIRECT_EQUITY_ETF",
        session_state="RTH",
        quote_ts_ns=base.ts_published_ns - age * _NS,
        bid=150.0,
        ask=151.0,
        now_ns=base.ts_published_ns,
    )
    signal = make_signal_at(base, [replace(base.assets[0], ticker="SPY", quote=book)])
    assert (
        signal.ts_published_ns < _START_NS < signal.expires_at_ns
        and signal.assets[0].expected_sign == -1
    )
    poison = b"{fixture-malformed-shock"
    expected_action = None
    expected_outcome = None
    if case == "poison":
        ack = await stack.jetstream.publish("intel.shock.SPY", poison)
        expected_outcome = PersistOutcome.POISON
    elif case != "empty":
        ack = await stack.publish(signal)
        expected_outcome = PersistOutcome.DECISION
        expected_action = "DEFERRED_QUOTE" if case == "stale" else "ACCEPTED_ENTRY"
    if expected_outcome is not None:
        assert not ack.duplicate and ack.seq == 1 and ack.stream == SIGNALS_STREAM
        async with asyncio.timeout(3):
            [result] = await runner.poll_once()
        assert result.outcome is expected_outcome
        async with asyncio.timeout(3):
            while True:
                info = await stack.jetstream.consumer_info(SIGNALS_STREAM, "trading")
                if info.ack_floor and info.ack_floor.stream_seq == ack.seq:
                    assert info.num_pending == info.num_ack_pending == 0
                    break
                await asyncio.sleep(0.01)
    else:
        info = await stack.jetstream.stream_info(SIGNALS_STREAM)
        assert info.state.messages == 0 and runner.subscribed

    async with reader_connection(pg.reader_dsn) as conn:
        decisions = [
            dict(r)
            for r in await conn.fetch(
                "SELECT signal_id, revision, action, advisory_multiplier, ts_received_ns, "
                "decision_time_ns, assets_json::text FROM intel_shadow.decisions"
            )
        ]
        quarantine = [
            tuple(r)
            for r in await conn.fetch(
                "SELECT subject, reason, payload_sha256, ts_received_ns "
                "FROM intel_shadow.quarantine"
            )
        ]
    if expected_action:
        [row] = decisions
        assert (row["signal_id"], row["revision"], row["action"], row["advisory_multiplier"]) == (
            UUID(signal.signal_id),
            signal.revision,
            expected_action,
            1.0,
        )
        assert row["ts_received_ns"] == row["decision_time_ns"] == _START_NS
        [asset] = json.loads(row["assets_json"])
        assert asset["ticker"] == "SPY"
        assert (asset["executable"], asset["reason"]) == (
            (False, "stale_quote") if case == "stale" else (True, None)
        )
    else:
        assert decisions == []
    assert quarantine == (
        [("intel.shock.SPY", "invalid_shock_payload", sha256(poison).hexdigest(), _START_NS)]
        if case == "poison"
        else []
    )
    health = runner.watchdog.health(now_ns=_START_NS)
    reasons = {"empty": ("no_durable_signal",), "poison": ("no_durable_signal", "poison_delivery")}
    assert health.reasons == reasons.get(case, ()) and health.advisory_multiplier == 1.0
    assert health.degraded is bool(health.reasons)


async def _assert_disconnected(runner: IntelShadowRunner) -> None:
    async with asyncio.timeout(3):
        while runner.connection.is_connected:
            await asyncio.sleep(0.01)
    assert await runner.poll_once() == [] and not runner.subscribed
    health = runner.watchdog.health(now_ns=_START_NS)
    assert health.degraded and health.reasons == ("nats_disconnected",)
    assert health.advisory_multiplier == 1.0


@pytest.mark.usefixtures("paper_mode")
@pytest.mark.parametrize("case", ["healthy", "empty", "stale", "poison", "degraded"])
async def test_stage1_equivalence(
    case: str,
    frozen_control: str,
    disposable_postgres: PostgresTestEndpoints,
    disposable_nats: str,
    intel_stack: IntelTestStack,
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    pg = disposable_postgres
    account = await _new_account(pg)
    before_intel = await _snapshot(pg)
    async with _broker_link(disposable_nats) as link, _observer(intel_stack, link) as observer:
        await _stage(case, intel_stack, observer, pg)
        if case == "degraded":
            link.disconnect()
            await _assert_disconnected(observer)
        assert await _snapshot(pg) == before_intel  # Raw, database-wide bridge-only delta.
        pull = asyncio.create_task(observer.poll_once())
        try:
            output = await _replay(pg, account, tmp_path / "paper.db")
        finally:
            pull.cancel()
            await asyncio.gather(pull, return_exceptions=True)
        if case != "degraded":
            assert observer.subscribed and observer.connection.is_connected
        after_paper = await _snapshot(pg)
    assert await _snapshot(pg) == after_paper  # Observer teardown also has zero financial delta.
    assert json.loads(output) == json.loads(frozen_control)
    _record_digest(request, output)
    request.node.user_properties.extend(
        [("ac02_bridge_only_financial_delta", 0), ("ac02_stage_condition", case)]
    )


@dataclass
class AlertRecorder:
    events: list[AlertEvent] = field(default_factory=list)

    def send(self, event: AlertEvent) -> None:
        self.events.append(event)


@pytest.mark.usefixtures("paper_mode")
async def test_stage1_financial_damage_fails_closed(
    disposable_postgres: PostgresTestEndpoints,
    disposable_nats: str,
    intel_stack: IntelTestStack,
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    pg = disposable_postgres
    account = await _new_account(pg)
    prices = (Decimal(120), Decimal(205))
    planned = (("valid-buy", "SPY", "buy", 1), ("valid-sell", "SPY", "sell", 2))
    positive = Tick(_START_NS + _NS, prices, planned)
    fault_ticks = tuple(
        Tick(
            _START_NS + i * _NS, prices, tuple((f"{key}-{i}", s, d, q) for key, s, d, q in planned)
        )
        for i in range(2, 6)
    )
    tape = Tape(ticks=(_TICKS[0], positive, *fault_ticks))
    alerts = AlertRecorder()
    before_intel = await _snapshot(pg)
    async with _broker_link(disposable_nats) as link, _observer(intel_stack, link) as observer:
        await _stage("healthy", intel_stack, observer, pg)
        assert await _snapshot(pg) == before_intel
        async with _paper_runner(
            pg, account, tmp_path / "paper.db", tape, alerter=Alerter([alerts])
        ) as (runner, service):
            assert len((await runner._run_one_cycle()).fills) == 1
            assert len((await runner._run_one_cycle()).fills) == 2
            assert [row["risk_status"] for row in service.emitted[-2:]] == ["filled", "filled"]
            healthy = await _snapshot(pg)
            assert (await service.paper_state()).positions == {"SPY": Decimal(3)}

            # A reduction safe with the healthy snapshot must not use a made-up
            # market price when the held symbol loses its quote.
            tape.price_available = False
            with pytest.raises(
                RuntimeError, match="Missing simulated quotes for held paper positions"
            ):
                await runner._run_one_cycle()
            reduction = OrderRequest(
                request_id="missing-market-sell",
                instrument_id="SPY",
                side="sell",
                quantity=Decimal(2),
                source="paper_strategy",
            )
            deny = await service.submit(reduction, reference_prices={"QQQ": prices[1]})
            assert deny.order.status == "rejected" and deny.order.order_id == "" and not deny.fills
            assert deny.order.error == "A finite, positive simulated market price is required"
            assert tape.signal_calls == 2 and await _snapshot(pg) == healthy
            tape.price_available = True
            service.emitted.clear()

            # Alter an actual durable position through the disposable writer.
            # The original fills, account and journal stay committed; the newly
            # inconsistent inventory must never be taken as a reducible position.
            conn = await asyncpg.connect(pg.paper_dsn, timeout=3, command_timeout=3)
            try:
                assert (
                    await conn.execute(
                        "UPDATE public.positions SET quantity=quantity+1 "
                        "WHERE account_id=$1 AND instrument_id='SPY'",
                        account,
                    )
                    == "UPDATE 1"
                )
            finally:
                await conn.close()
            damaged = await _snapshot(pg)
            owned, _ = _split(damaged, account)
            assert owned["positions"][0]["quantity"] == Decimal(4)
            assert damaged != healthy
            for table in _KEYS.keys() - {"positions"}:
                assert damaged[table] == healthy[table]
            for key, symbol, side, qty in planned:
                candidate = OrderRequest(
                    request_id=f"damaged-{key}",
                    instrument_id=symbol,
                    side=side,
                    quantity=Decimal(qty),
                    source="paper_strategy",
                )
                with pytest.raises(PaperStateError, match="Paper reconciliation failed"):
                    await service.submit(
                        candidate, reference_prices=dict(zip(_SYMBOLS, prices, strict=True))
                    )

            # Exercise the actual supervisor stop, not a test-defined latch or
            # a mocked reconciliation function. The same valid quant tape and
            # clean market now cannot emit *any* new intent.
            async with asyncio.timeout(3):
                assert await runner.run() == 2
            assert tape.tick == 5 and tape.signal_calls == 2 and not service.emitted
            assert observer.subscribed and not observer.watchdog.health(now_ns=_START_NS).degraded
            assert await _snapshot(pg) == damaged
    kill = [event for event in alerts.events if event.kind is AlertKind.KILL_SWITCH]
    assert len(kill) == 1 and kill[0].payload["actor"] == "paper-runner-supervisor"
    assert "3 consecutive cycle failures" in kill[0].payload["reason"]
    store = ExecutionStore(str(tmp_path / "paper.db"))
    try:
        failures = store.list_audit(kind="cycle_error")
        assert [e.payload["consecutive_failures"] for e in failures] == [3, 2, 1]
        assert all("reconciliation failed" in e.payload["error"] for e in failures)
    finally:
        store.close()
    request.node.user_properties.extend(
        [("ac02_financial_delta_after_injected_damage", 0), ("ac02_supervisor_exit", 2)]
    )


@pytest.mark.usefixtures("paper_mode")
async def test_stage1_nats_outage_does_not_block_paper_cadence(
    disposable_postgres: PostgresTestEndpoints,
    disposable_nats: str,
    intel_stack: IntelTestStack,
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    pg = disposable_postgres
    account = await _new_account(pg)
    tape = Tape()
    tick_interval_s = 0.10
    gap_budget_s = 0.70
    run_budget_s = 2.0  # Below the observer's unmodified 5 s JetStream fetch timeout.
    path = tmp_path / "paper.db"
    before_intel = await _snapshot(pg)
    async with _broker_link(disposable_nats) as link, _observer(intel_stack, link) as observer:
        await _stage("healthy", intel_stack, observer, pg)
        assert await _snapshot(pg) == before_intel
        async with _paper_runner(pg, account, path, tape, interval=tick_interval_s) as (
            runner,
            service,
        ):
            assert observer.connection.is_connected and observer.subscribed
            link.blackhole = True
            pull = asyncio.create_task(observer.poll_once())
            try:
                async with asyncio.timeout(2):
                    await link.dropped_pull.wait()
                assert not pull.done(), (
                    "the real JetStream pull must be blocked by the transport fault"
                )
                now = asyncio.get_running_loop().time
                started = now()
                async with asyncio.timeout(run_budget_s):
                    assert await runner.run(max_cycles=len(_TICKS)) == 0
                elapsed = now() - started
                assert not pull.done(), "PAPER must complete before Intel's blocked pull returns"
                assert elapsed < run_budget_s and len(tape.starts) == len(_TICKS)
                gaps = [b - a for a, b in zip(tape.starts[:-1], tape.starts[1:], strict=True)]
                assert all(tick_interval_s <= gap < gap_budget_s for gap in gaps), gaps
                assert [r["risk_status"] for r in service.emitted] == [
                    "filled",
                    "rejected",
                    "filled",
                    "rejected",
                    "filled",
                    "filled",
                ]
            finally:
                pull.cancel()
                await asyncio.gather(pull, return_exceptions=True)
            after = await _snapshot(pg)
            own, _ = _split(after, account)
            assert len(own["orders"]) == len(own["fills"]) == len(own["outbox"]) == 4
            link.disconnect()
            await _assert_disconnected(observer)
            assert await _snapshot(pg) == after
    store = ExecutionStore(str(path))
    try:
        cycles = store.list_audit(kind="cycle_end")
        assert [e.payload["cycle_index"] for e in cycles] == [3, 2, 1]
        assert len(store.list_audit(kind="heartbeat")) == 3
        assert store.list_audit(kind="cycle_error") == []
    finally:
        store.close()
    request.node.user_properties.extend(
        [
            ("ac02_runner_cycles_during_outage", len(tape.starts)),
            ("ac02_runner_cadence_s", tick_interval_s),
            ("ac02_runner_elapsed_s", f"{elapsed:.6f}"),
            ("ac02_runner_elapsed_budget_s", run_budget_s),
            ("ac02_runner_max_gap_s", f"{max(gaps):.6f}"),
            ("ac02_runner_gap_budget_s", gap_budget_s),
        ]
    )


if __name__ == "__main__":
    asyncio.run(_control_child(postgres_endpoints(dict(os.environ)), Path(sys.argv[1])))
