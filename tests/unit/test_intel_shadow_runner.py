"""JetStream and asyncpg doubles: transaction boundaries and redelivery behavior."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from typing import cast
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from intel_contracts import SIGNALS_STREAM, ShockSignal, canonical_bytes
from msgspec.structs import replace
from nats.js.api import AckPolicy, ConsumerConfig, ConsumerInfo, DeliverPolicy

from intel_bridge.contracts import INTEL_SHOCK_FILTER, decode_shock_signal
from intel_bridge.gate import AdvisoryAction, ConfluenceStatus
from intel_bridge.repository import PersistOutcome, PostgresShadowRepository
from intel_bridge.shadow_runner import IntelShadowRunner, _run, run_forever
from intel_bridge.watchdog import BridgeWatchdog
from tests.unit.test_intel_bridge import fixture_payload, make_signal_at

SUBJECT = "intel.shock.NVDA"
_GOOD_PAYLOAD = fixture_payload()
_GOOD_SIGNAL = decode_shock_signal(_GOOD_PAYLOAD)


@dataclass
class FakeMessage:
    trace: list[str]
    data: bytes = _GOOD_PAYLOAD
    subject: str = SUBJECT
    fail_settlement: bool = False
    acked: bool = False
    termed: bool = False

    async def ack(self) -> None:
        self.trace.append("ack")
        if self.fail_settlement:
            raise RuntimeError("simulated ack loss")
        self.acked = True

    async def term(self) -> None:
        self.trace.append("term")
        if self.fail_settlement:
            raise RuntimeError("simulated term loss")
        self.termed = True


@dataclass
class FakeJetStream:
    trace: list[str]
    batches: list[list[FakeMessage]] = field(default_factory=list)
    broken_attach: bool = False
    broken_fetch: bool = False
    config_overrides: dict[str, object] = field(default_factory=dict)
    is_connected: bool = True
    is_closed: bool = False
    requested_batches: list[int] = field(default_factory=list, init=False)

    def jetstream(self) -> FakeJetStream:
        return self

    async def consumer_info(self, stream: str, consumer: str) -> ConsumerInfo:
        self.trace.append(f"info:{stream}:{consumer}")
        if self.broken_attach:
            raise RuntimeError("simulated NATS unavailable")
        config = ConsumerConfig(
            durable_name=consumer,
            filter_subject=INTEL_SHOCK_FILTER,
            ack_policy=AckPolicy.EXPLICIT,
            deliver_policy=DeliverPolicy.ALL,
            max_deliver=10,
            ack_wait=60.0,
            max_ack_pending=4096,
        )
        for key, value in self.config_overrides.items():
            setattr(config, key, value)
        return ConsumerInfo(consumer, stream, config, datetime(2026, 11, 30, tzinfo=UTC))

    async def pull_subscribe_bind(self, *, stream: str, durable: str) -> FakeJetStream:
        self.trace.append(f"bind:{stream}:{durable}")
        return self

    async def fetch(self, *, batch: int, timeout: float) -> list[FakeMessage]:
        assert timeout == 5.0
        self.requested_batches.append(batch)
        self.trace.append("fetch")
        if self.broken_fetch:
            raise RuntimeError("simulated fetch failure")
        if not self.batches:
            raise TimeoutError
        self.trace.append("deliver")
        messages = self.batches.pop(0)
        assert len(messages) <= batch
        return messages

    async def unsubscribe(self) -> None:
        self.trace.append("unsubscribe")


_DECISION_COLUMNS = [
    "signal_id",
    "revision",
    "ts_event_ns",
    "ts_ingest_ns",
    "ts_triaged_ns",
    "ts_published_ns",
    "ts_received_ns",
    "decision_time_ns",
    "expires_at_ns",
    "action",
    "confluence_status",
    "confidence",
    "advisory_multiplier",
    "quote_synthetic",
    "reasons_json",
    "assets_json",
    "raw_sha256",
    "signal_json",
]
_QUARANTINE_COLUMNS = ["subject", "ts_received_ns", "reason", "payload_head", "payload_sha256"]


@dataclass
class FakePool:
    """Attach transaction-aware SQL doubles to the real repository implementation."""

    trace: list[str]
    decisions: dict[tuple[UUID, int], dict[str, object]] = field(default_factory=dict)
    poisons: dict[tuple[str, str], dict[str, object]] = field(default_factory=dict)
    fail_at: str | None = None
    writer_grants: object = True
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    before_commit: Callable[[], None] | None = None

    @asynccontextmanager
    async def acquire(self, *, timeout: float) -> AsyncIterator[FakeConnection]:
        assert timeout == 5
        yield FakeConnection(self)

    async def close(self) -> None:
        self.trace.append("close_pool")

    def terminate(self) -> None:
        self.trace.append("terminate_pool")


@dataclass
class FakeConnection:
    pool: FakePool
    pending_decisions: dict[tuple[UUID, int], dict[str, object]] = field(default_factory=dict)
    pending_poisons: dict[tuple[str, str], dict[str, object]] = field(default_factory=dict)
    lock: asyncio.Lock | None = None
    active: bool = False

    @asynccontextmanager
    async def transaction(self, *, isolation: str) -> AsyncIterator[None]:
        assert isolation == "read_committed"
        self.active = True
        self.pool.trace.append("begin")
        try:
            yield
            if self.pool.fail_at == "commit":
                raise RuntimeError("simulated commit failure")
            if self.pool.before_commit is not None:
                self.pool.before_commit()
            self.pool.decisions.update(self.pending_decisions)
            self.pool.poisons.update(self.pending_poisons)
            self.pool.trace.append("commit")
        except BaseException:
            self.pool.trace.append("rollback")
            raise
        finally:
            self.active = False
            if self.lock is not None:
                self.lock.release()

    async def execute(self, query: str, *args: object) -> str:
        assert self.active
        if "synchronous_commit" in query:
            assert "SET LOCAL" in query
            self.pool.trace.append("sync_commit")
        else:
            assert "pg_advisory_xact_lock" in query
            (key,) = args
            assert isinstance(key, str) and key.startswith("oracle:intel_shadow:")
            self.pool.trace.append("lock")
            lock = self.pool.locks.setdefault(key, asyncio.Lock())
            await lock.acquire()
            self.lock = lock
            # Let another coroutine attempt to handle a revision before commit.
            await asyncio.sleep(0)
        return "OK"

    async def fetchrow(self, query: str, *args: object) -> Mapping[str, object] | None:
        assert self.active and self.lock is not None and self.lock.locked()
        assert "FROM intel_shadow.decisions" in query
        assert "signal_json::text" in query
        self.pool.trace.append("by_revision")
        signal_id, revision = args
        assert isinstance(signal_id, UUID) and isinstance(revision, int)
        return self.pool.decisions.get((signal_id, revision))

    async def fetchval(self, query: str, *args: object) -> object:
        if "pg_catalog.pg_roles" in query:
            assert "'account_snapshots'" in query and "'MEMBER'" in query
            assert "r.oid = t.relowner" in query and "has_any_column_privilege" in query
            assert "has_sequence_privilege" in query and "'quarantine_quarantine_id_seq'" in query
            self.pool.trace.append("writer_role")
            return self.pool.writer_grants
        assert self.active
        if "ORDER BY revision DESC" in query:
            assert self.lock is not None and self.lock.locked()
            self.pool.trace.append("latest_revision")
            return max((rev for uid, rev in self.pool.decisions if uid == args[0]), default=None)
        prefix = " ".join(query.split())
        if prefix.startswith("INSERT INTO intel_shadow.decisions"):
            assert self.lock is not None and self.lock.locked()
            self.pool.trace.append("write_decision")
            row = dict(zip(_DECISION_COLUMNS, args, strict=True))
            signal_id, revision = row["signal_id"], row["revision"]
            assert isinstance(signal_id, UUID) and isinstance(revision, int)
            key = (signal_id, revision)
            if key in self.pool.decisions:
                return None
            self.pending_decisions[key] = row
            if self.pool.fail_at == "write":
                raise RuntimeError("simulated write failure")
            return revision
        assert prefix.startswith("INSERT INTO intel_shadow.quarantine")
        self.pool.trace.append("write_poison")
        row = dict(zip(_QUARANTINE_COLUMNS, args, strict=True))
        subject, digest = row["subject"], row["payload_sha256"]
        assert isinstance(subject, str) and isinstance(digest, str)
        poison_key = subject, digest
        if poison_key in self.pool.poisons:
            return None
        self.pending_poisons[poison_key] = row
        if self.pool.fail_at == "write":
            raise RuntimeError("simulated quarantine write failure")
        return 1


@dataclass
class StepClock:
    trace: list[str]
    now_ns: int = _GOOD_SIGNAL.ts_published_ns + 10

    def __call__(self) -> int:
        self.now_ns += 1
        self.trace.append(f"clock:{self.now_ns}")
        return self.now_ns


def make_runner(
    stream: FakeJetStream,
    pool: FakePool,
    *,
    synthetic: bool | None = None,
    batch: int | None = None,
) -> IntelShadowRunner:
    runner = IntelShadowRunner(
        stream,
        PostgresShadowRepository(pool),
        clock=StepClock(pool.trace),
        quote_synthetic=synthetic,
    )
    if batch is not None:
        runner.batch = batch
    return runner


async def test_runner_binds_without_reconfiguring_producer_durable() -> None:
    trace: list[str] = []
    stream = FakeJetStream(trace)
    runner = make_runner(stream, FakePool(trace))
    assert await runner.start()
    assert runner.subscribed
    assert trace[:2] == [f"info:{SIGNALS_STREAM}:trading", f"bind:{SIGNALS_STREAM}:trading"]
    await runner.stop()
    assert not runner.subscribed and trace[-1] == "unsubscribe"


@pytest.mark.parametrize(
    "drift",
    [
        None,
        {"durable_name": "other"},
        {"filter_subject": "intel.>"},
        {"filter_subjects": [INTEL_SHOCK_FILTER]},
        {"deliver_subject": "push"},
        {"deliver_policy": DeliverPolicy.NEW},
        {"ack_policy": AckPolicy.ALL},
        {"ack_wait": 59.0},
        {"max_deliver": -1},
        {"max_ack_pending": 1024},
        {"backoff": [60.0, 120.0]},
        {"headers_only": True},
    ],
)
async def test_runner_does_not_attach_to_missing_or_drifted_consumer(
    drift: dict[str, object] | None,
) -> None:
    trace: list[str] = []
    runner = make_runner(
        FakeJetStream(trace, broken_attach=drift is None, config_overrides=drift or {}),
        FakePool(trace),
    )
    assert not await runner.start()
    assert not runner.subscribed
    assert all(not event.startswith("bind:") for event in trace)
    health = runner.watchdog.health(now_ns=_GOOD_SIGNAL.ts_published_ns)
    assert health.degraded and health.advisory_multiplier == 1.0


async def test_default_pull_requests_one_delivery_at_a_time() -> None:
    trace: list[str] = []
    first, second = FakeMessage(trace), FakeMessage(trace)
    stream = FakeJetStream(trace, batches=[[first], [second]])
    runner = make_runner(stream, FakePool(trace))
    assert await runner.start()
    assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.DECISION]
    assert first.acked and not second.acked
    assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.DUPLICATE]
    assert second.acked and stream.requested_batches == [1, 1]


@pytest.mark.parametrize("server_result", [True, False, None, 1])
async def test_create_requires_a_dedicated_intel_writer_role(
    server_result: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = FakePool([], writer_grants=server_result)
    create_pool = AsyncMock(return_value=pool)
    monkeypatch.setattr("intel_bridge.repository.asyncpg.create_pool", create_pool)
    if server_result is True:
        repository = await PostgresShadowRepository.create("mock Intel writer")
        await repository.close()
        assert pool.trace == ["writer_role", "close_pool"]
    else:
        with pytest.raises(RuntimeError, match="dedicated append-only"):
            await PostgresShadowRepository.create("mock Intel writer")
        assert pool.trace == ["writer_role", "terminate_pool"]


@pytest.mark.parametrize("payload", [_GOOD_PAYLOAD, b"{poison"], ids=["valid", "malformed"])
async def test_role_drift_prevents_writes_and_settlement(payload: bytes) -> None:
    trace: list[str] = []
    message = FakeMessage(trace, payload)
    pool = FakePool(trace, writer_grants=False)
    runner = make_runner(FakeJetStream(trace, batches=[[message]]), pool)
    assert await runner.start()
    assert not await runner.poll_once()
    assert [event for event in trace if event in {"begin", "writer_role", "rollback"}] == [
        "begin",
        "writer_role",
        "rollback",
    ]
    assert "sync_commit" not in trace and not pool.decisions and not pool.poisons
    assert not message.acked and not message.termed and runner.database_failures == 1


async def test_receipt_clock_per_message_after_fetch_before_any_db_wait() -> None:
    trace: list[str] = []
    messages = [
        FakeMessage(trace),
        FakeMessage(trace, canonical_bytes(replace(_GOOD_SIGNAL, revision=2))),
    ]
    pool = FakePool(trace)
    runner = make_runner(FakeJetStream(trace, batches=[messages]), pool, synthetic=True, batch=2)
    assert await runner.start()
    assert [result.outcome for result in await runner.poll_once()] == [PersistOutcome.DECISION] * 2
    arrival = trace.index("deliver")
    receipt = [int(item.removeprefix("clock:")) for item in trace[arrival + 1 : arrival + 3]]
    assert receipt[0] < receipt[1] and trace[arrival + 3] == "begin"
    rows = list(pool.decisions.values())
    assert [row["ts_received_ns"] for row in rows] == receipt
    for row, message in zip(rows, messages, strict=True):
        signal = decode_shock_signal(message.data)
        assert message.acked and not message.termed
        assert cast(int, row["decision_time_ns"]) > receipt[1]
        assert row["action"] == AdvisoryAction.ACCEPTED_ENTRY.value
        assert row["confluence_status"] == ConfluenceStatus.CONFIRMED_PRIMARY.value
        assert row["advisory_multiplier"] == 1.0
        assert row["confidence"] == signal.source_credibility
        assert row["quote_synthetic"] is True
        assert row["ts_event_ns"] == signal.ts_event_ns
        assert row["ts_ingest_ns"] == signal.ts_ingest_ns
        assert row["ts_triaged_ns"] == signal.ts_triaged_ns
        assert row["ts_published_ns"] == signal.ts_published_ns
        assert row["expires_at_ns"] == signal.expires_at_ns
        assert row["raw_sha256"] == sha256(message.data).hexdigest()
        assert row["signal_json"] == canonical_bytes(signal).decode()
        assert decode_shock_signal(row["signal_json"]) == signal
        assert json.loads(cast(str, row["reasons_json"])) == ["producer_confirmed_primary"]
        assert json.loads(cast(str, row["assets_json"]))[0]["ticker"] == "NVDA"
    assert [event for event in trace if event in ("commit", "ack")] == ["commit", "ack"] * 2


async def test_waiting_to_decide_does_not_inherit_receipts_eligibility() -> None:
    trace: list[str] = []
    message = FakeMessage(trace)
    pool = FakePool(trace)
    expiry = _GOOD_SIGNAL.expires_at_ns
    samples = iter([expiry - 2, expiry - 1, expiry, expiry + 1])
    runner = IntelShadowRunner(
        FakeJetStream(trace, batches=[[message]]),
        PostgresShadowRepository(pool),
        clock=lambda: next(samples),
    )
    assert await runner.start()
    results = await runner.poll_once()
    assert len(results) == 1 and results[0].decision is not None
    assert results[0].decision.action is AdvisoryAction.REJECTED_EXPIRED
    row = next(iter(pool.decisions.values()))
    assert row["ts_received_ns"] == expiry - 1
    assert row["decision_time_ns"] == expiry
    assert trace.index("commit") < trace.index("ack") and not message.termed


@pytest.mark.parametrize("payload", [_GOOD_PAYLOAD, b"{poison"])
@pytest.mark.parametrize("failure", ["write", "commit"])
async def test_rollback_never_settles_failed_delivery_or_batch_tail(
    payload: bytes, failure: str
) -> None:
    trace: list[str] = []
    message, tail = FakeMessage(trace, payload), FakeMessage(trace)
    pool = FakePool(trace, fail_at=failure)
    runner = make_runner(FakeJetStream(trace, batches=[[message, tail]]), pool, batch=2)
    assert await runner.start()
    assert await runner.poll_once() == []
    assert "rollback" in trace and "commit" not in trace
    assert "ack" not in trace and "term" not in trace
    assert not pool.decisions and not pool.poisons
    assert not message.acked and not message.termed and not tail.acked
    assert runner.database_failures == 1
    assert (
        "database_unavailable"
        in runner.watchdog.health(now_ns=_GOOD_SIGNAL.ts_published_ns).reasons
    )


@pytest.mark.parametrize("poison", [False, True])
async def test_restart_after_commit_before_settlement_keeps_exactly_one_record(
    poison: bool,
) -> None:
    trace: list[str] = []
    payload = b"{poison" if poison else _GOOD_PAYLOAD
    first, second = FakeMessage(trace, payload, fail_settlement=True), FakeMessage(trace, payload)
    pool = FakePool(trace)
    one = make_runner(FakeJetStream(trace, batches=[[first]]), pool)
    assert await one.start()
    results = await one.poll_once()
    assert len(results) == 1
    assert not first.acked and not first.termed and not one.subscribed
    committed = (dict(pool.decisions), dict(pool.poisons))
    two = make_runner(FakeJetStream(trace, batches=[[second]]), pool)
    assert await two.start()
    results = await two.poll_once()
    assert len(results) == 1
    assert results[0].decision is None
    assert (pool.decisions, pool.poisons) == committed
    if poison:
        assert results[0].outcome is PersistOutcome.DUPLICATE_POISON
        assert second.termed and not second.acked and len(pool.poisons) == 1
    else:
        assert results[0].outcome is PersistOutcome.DUPLICATE
        assert second.acked and not second.termed and len(pool.decisions) == 1
    action = "term" if poison else "ack"
    assert [event for event in trace if event in ("commit", action)] == ["commit", action] * 2


async def test_duplicate_default_and_conflict_are_distinct_and_do_not_overwrite() -> None:
    trace: list[str] = []
    explicit_default = dict(json.loads(_GOOD_PAYLOAD), revision=1)
    conflicting_payload = canonical_bytes(replace(_GOOD_SIGNAL, novelty_score=0.0))
    messages = [
        FakeMessage(trace),
        FakeMessage(trace, canonical_bytes(explicit_default)),
        FakeMessage(trace, conflicting_payload),
        FakeMessage(trace, conflicting_payload),
    ]
    pool = FakePool(trace)
    runner = make_runner(FakeJetStream(trace, batches=[messages]), pool, batch=4)
    assert await runner.start()
    results = await runner.poll_once()
    assert [r.outcome for r in results] == [
        PersistOutcome.DECISION,
        PersistOutcome.DUPLICATE_EQUIVALENT,
        PersistOutcome.HASH_MISMATCH,
        PersistOutcome.HASH_MISMATCH,
    ]
    assert [r.quarantine_inserted for r in results] == [False, False, True, False]
    assert [(m.acked, m.termed) for m in messages] == [(True, False)] * 2 + [(False, True)] * 2
    assert len(pool.decisions) == len(pool.poisons) == 1
    decision = next(iter(pool.decisions.values()))
    assert decision["raw_sha256"] == sha256(_GOOD_PAYLOAD).hexdigest()
    quarantine = next(iter(pool.poisons.values()))
    assert quarantine["reason"] == "same_revision_hash_mismatch"
    assert quarantine["payload_head"] == conflicting_payload[:512]
    assert quarantine["payload_sha256"] == sha256(conflicting_payload).hexdigest()


async def test_same_revision_conflict_is_not_termed_if_quarantine_commit_fails() -> None:
    trace: list[str] = []
    first = FakeMessage(trace)
    conflict = FakeMessage(trace, canonical_bytes(replace(_GOOD_SIGNAL, novelty_score=0.0)))
    pool = FakePool(trace)
    runner = make_runner(FakeJetStream(trace, batches=[[first], [conflict]]), pool)
    assert await runner.start()
    assert len(await runner.poll_once()) == 1 and first.acked
    pool.fail_at = "commit"
    assert await runner.poll_once() == []
    assert len(pool.decisions) == 1 and not pool.poisons
    assert "rollback" in trace and "term" not in trace
    assert not conflict.acked and not conflict.termed


async def test_fanout_live_assets_share_one_decision() -> None:
    trace: list[str] = []
    base = _GOOD_SIGNAL.assets[0]
    amd = replace(base, ticker="AMD", quote=replace(base.quote, ticker="AMD"))
    multi = make_signal_at(_GOOD_SIGNAL, [amd, base])
    payload = canonical_bytes(multi)
    messages = [FakeMessage(trace, payload, s) for s in ("intel.shock.AMD", SUBJECT)]
    pool = FakePool(trace)
    runner = make_runner(FakeJetStream(trace, batches=[messages]), pool, batch=2)
    assert await runner.start()
    assert [r.outcome for r in await runner.poll_once()] == [
        PersistOutcome.DECISION,
        PersistOutcome.DUPLICATE,
    ]
    assert len(pool.decisions) == 1 and all(message.acked for message in messages)


async def test_concurrent_out_of_order_revisions_remain_auditable_and_non_effective() -> None:
    trace: list[str] = []
    pool = FakePool(trace)
    rev3, rev2 = (
        FakeMessage(trace, canonical_bytes(replace(_GOOD_SIGNAL, revision=number)))
        for number in (3, 2)
    )
    third = make_runner(FakeJetStream(trace, batches=[[rev3]]), pool)
    second = make_runner(FakeJetStream(trace, batches=[[rev2]]), pool)
    assert await third.start() and await second.start()
    results3, results2 = await asyncio.gather(third.poll_once(), second.poll_once())
    assert results3[0].outcome is PersistOutcome.DECISION
    assert results2[0].outcome is PersistOutcome.STALE_REVISION
    assert results2[0].decision is not None
    assert results2[0].decision.action is AdvisoryAction.IGNORED_STALE_REVISION
    assert results2[0].decision.confluence_status is ConfluenceStatus.NOT_EVALUATED
    assert results2[0].decision.advisory_multiplier == 1.0
    assert rev3.acked and rev2.acked and not pool.poisons
    assert [row["revision"] for row in pool.decisions.values()] == [3, 2]
    assert next(iter(pool.decisions.values()))["action"] == "ACCEPTED_ENTRY"
    assert trace.count("lock") == 2 and trace.count("commit") == 2


def _unpersistable_signal() -> ShockSignal:
    return make_signal_at(_GOOD_SIGNAL, _GOOD_SIGNAL.assets, ts_published_ns=2**63 - 1)


@pytest.mark.parametrize(
    ("payload", "subject", "reason"),
    [
        (b"{bad", SUBJECT, "invalid_shock_payload"),
        (
            _GOOD_PAYLOAD.replace(b'"lane":', b'"lane":"L1_STRUCT","lane":', 1),
            SUBJECT,
            "invalid_shock_payload",
        ),
        (b"\xff\xfe", SUBJECT, "invalid_shock_payload"),
        (b"[" * 2000 + b"]" * 2000, SUBJECT, "invalid_shock_payload"),
        (b"{" * 1024 * 1024 + b"}", SUBJECT, "shock_payload_too_large"),
        (canonical_bytes(_unpersistable_signal()), SUBJECT, "shock_timestamp_out_of_range"),
        (
            canonical_bytes(dict(json.loads(_GOOD_PAYLOAD), revision=2**100)),
            SUBJECT,
            "invalid_shock_payload",
        ),
        (_GOOD_PAYLOAD, "intel.thesis.NVDA", "invalid_shock_delivery_subject"),
        (_GOOD_PAYLOAD, "intel.shock.OTHER", "shock_subject_not_in_payload"),
    ],
)
async def test_poison_quarantines_bounded_raw_preview_before_term(
    payload: bytes, subject: str, reason: str
) -> None:
    trace: list[str] = []
    message = FakeMessage(trace, payload, subject)
    pool = FakePool(trace)
    runner = make_runner(FakeJetStream(trace, batches=[[message]]), pool)
    assert await runner.start()
    assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.POISON]
    assert trace.index("write_poison") < trace.index("commit") < trace.index("term")
    assert message.termed and not message.acked and not pool.decisions
    quarantine = next(iter(pool.poisons.values()))
    assert quarantine["payload_sha256"] == sha256(payload).hexdigest()
    assert quarantine["payload_head"] == payload[:512]
    assert quarantine["reason"] == reason and quarantine["subject"] == subject
    assert "poison_delivery" in runner.watchdog.health(now_ns=_GOOD_SIGNAL.ts_published_ns).reasons


async def test_lossy_canonical_projection_quarantines_original_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def lossy_encode(signal: ShockSignal) -> bytes:
        return canonical_bytes(replace(signal, novelty_score=0.0))

    monkeypatch.setattr("intel_bridge.contracts.canonical_bytes", lossy_encode)
    trace: list[str] = []
    message = FakeMessage(trace)
    pool = FakePool(trace)
    runner = make_runner(FakeJetStream(trace, batches=[[message]]), pool)
    assert await runner.start()
    assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.POISON]
    poison = next(iter(pool.poisons.values()))
    assert poison["reason"] == "invalid_shock_projection"
    assert poison["payload_sha256"] == sha256(_GOOD_PAYLOAD).hexdigest()
    assert message.termed and not pool.decisions
    assert trace.index("commit") < trace.index("term")


async def test_quiet_feed_is_not_disconnection_but_fetch_failure_is() -> None:
    trace: list[str] = []
    stream = FakeJetStream(trace, batches=[[FakeMessage(trace)]])
    pool = FakePool(trace)
    runner = make_runner(stream, pool)
    runner.watchdog = BridgeWatchdog(stale_after_ns=1_000_000)
    assert await runner.start()
    assert len(await runner.poll_once()) == 1
    assert await runner.poll_once() == [] and runner.subscribed
    assert runner.last_error is None
    assert not runner.watchdog.health(now_ns=_GOOD_SIGNAL.ts_published_ns + 100).degraded
    stream.broken_fetch = True
    assert await runner.poll_once() == [] and not runner.subscribed
    assert runner.last_error == "nats_fetch_failed"
    assert (
        "nats_disconnected" in runner.watchdog.health(now_ns=_GOOD_SIGNAL.ts_published_ns).reasons
    )


async def test_loop_observes_stop_after_db_commit_and_detaches() -> None:
    trace: list[str] = []
    stop = asyncio.Event()
    pool = FakePool(trace, before_commit=stop.set)
    one = FakeMessage(trace)
    runner = make_runner(FakeJetStream(trace, batches=[[one]]), pool)
    await run_forever(runner, stop=stop)
    assert one.acked and not runner.subscribed and trace[-1] == "unsubscribe"


@pytest.mark.parametrize("failure", ["attach", "fetch", "persist"])
async def test_loop_exits_after_bounded_retries(failure: str) -> None:
    trace: list[str] = []
    messages = [FakeMessage(trace) for _ in range(3)]
    stream = FakeJetStream(
        trace,
        batches=[[message] for message in messages],
        broken_attach=failure == "attach",
        broken_fetch=failure == "fetch",
    )
    pool = FakePool(trace, fail_at="write" if failure == "persist" else None)
    runner = make_runner(stream, pool)
    with pytest.raises(RuntimeError, match="retry budget exhausted"):
        async with asyncio.timeout(1):
            await run_forever(
                runner, stop=asyncio.Event(), retry_min_s=0.001, retry_max_s=0.002, max_retries=2
            )
    marker = {"attach": f"info:{SIGNALS_STREAM}:trading", "fetch": "fetch", "persist": "rollback"}
    assert trace.count(marker[failure]) == 3
    assert not runner.subscribed and all(not m.acked and not m.termed for m in messages)


async def test_quiet_pull_does_not_reset_the_database_failure_budget() -> None:
    trace: list[str] = []
    first, redelivery = FakeMessage(trace), FakeMessage(trace)
    pool = FakePool(trace, fail_at="write")
    runner = make_runner(FakeJetStream(trace, batches=[[first], [], [redelivery]]), pool)
    with pytest.raises(RuntimeError, match="retry budget exhausted"):
        async with asyncio.timeout(1):
            await run_forever(runner, stop=asyncio.Event(), retry_min_s=0.001, max_retries=1)
    assert trace.count("fetch") == 3 and trace.count("rollback") == 2
    assert not first.acked and not redelivery.acked


async def test_committed_redelivery_resets_the_retry_budget() -> None:
    trace: list[str] = []
    stop = asyncio.Event()
    pool = FakePool(trace)
    next_revision = canonical_bytes(replace(_GOOD_SIGNAL, revision=2))
    deliveries = [
        FakeMessage(trace, payload)
        for payload in (_GOOD_PAYLOAD, _GOOD_PAYLOAD, next_revision, next_revision)
    ]

    class RecoveringStream(FakeJetStream):
        async def fetch(self, *, batch: int, timeout: float) -> list[FakeMessage]:
            attempt = len(self.requested_batches)
            pool.fail_at = "write" if attempt in (0, 2) else None
            if attempt == 3:
                pool.before_commit = stop.set
            return await super().fetch(batch=batch, timeout=timeout)

    runner = make_runner(RecoveringStream(trace, batches=[[m] for m in deliveries]), pool)
    async with asyncio.timeout(1):
        await run_forever(runner, stop=stop, retry_min_s=0.001, max_retries=1)
    assert [message.acked for message in deliveries] == [False, True, False, True]
    assert trace.count("rollback") == trace.count("commit") == 2
    assert not runner.subscribed


async def test_closed_nats_client_ends_the_loop_without_further_attach() -> None:
    trace: list[str] = []
    runner = make_runner(FakeJetStream(trace, is_connected=False, is_closed=True), FakePool(trace))
    with pytest.raises(RuntimeError, match="NATS connection closed"):
        await run_forever(runner, stop=asyncio.Event())
    assert not runner.subscribed and len(trace) == 1 and trace[0].startswith("clock:")


async def test_observer_uses_finite_nats_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    repository = AsyncMock()
    client = AsyncMock()
    monkeypatch.setenv("ORACLE_MODE", "research")
    monkeypatch.setenv("ORACLE_INTEL_SHADOW_DSN", "mock Intel writer")
    monkeypatch.setenv("ORACLE_NATS__URL", "mock NATS")
    monkeypatch.setattr(
        "intel_bridge.shadow_runner.PostgresShadowRepository.create",
        AsyncMock(return_value=repository),
    )
    monkeypatch.setattr("intel_bridge.shadow_runner.NatsClient", lambda: client)
    monkeypatch.setattr("intel_bridge.shadow_runner.run_forever", AsyncMock())

    args = argparse.Namespace(nats_url=None, durable="trading", synthetic_quotes=False)
    assert await _run(args) == 0
    assert client.connect.await_args.kwargs["max_reconnect_attempts"] == 5
    client.close.assert_awaited_once()
    repository.close.assert_awaited_once()


@pytest.mark.parametrize("mode", ["SHADOW", "EVALUATION", "FUNDED", "LIVE", "frozen"])
async def test_observer_cannot_enable_frozen_trading_modes(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORACLE_MODE", mode)
    monkeypatch.setenv("ORACLE_INTEL_SHADOW_DSN", "mock writer")
    monkeypatch.setenv("ORACLE_NATS__URL", "mock NATS")

    def never_connect() -> None:
        pytest.fail("frozen mode must be refused before I/O")

    monkeypatch.setattr("intel_bridge.shadow_runner.PostgresShadowRepository.create", never_connect)
    monkeypatch.setattr("intel_bridge.shadow_runner.NatsClient", never_connect)
    assert await _run(argparse.Namespace(nats_url=None)) == 2


async def test_observer_never_falls_back_to_a_paper_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORACLE_MODE", "research")
    monkeypatch.delenv("ORACLE_INTEL_SHADOW_DSN", raising=False)
    monkeypatch.setenv("ORACLE_PAPER_POSTGRES_DSN", "mock paper writer")
    monkeypatch.setenv("ORACLE_PAPER_READ_DSN", "mock paper reader")
    monkeypatch.setenv("ORACLE_NATS__URL", "mock NATS")

    def never_connect() -> None:
        pytest.fail("an Intel writer identity must be explicitly configured")

    monkeypatch.setattr("intel_bridge.shadow_runner.PostgresShadowRepository.create", never_connect)
    monkeypatch.setattr("intel_bridge.shadow_runner.NatsClient", never_connect)
    assert await _run(argparse.Namespace(nats_url=None)) == 2
