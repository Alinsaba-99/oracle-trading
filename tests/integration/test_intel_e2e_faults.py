"""AC-03/04: actual Intel publisher, JetStream and Intel append transaction."""

from __future__ import annotations

import asyncio
import json
from hashlib import sha256
from uuid import UUID

import asyncpg
import pytest
from intel_contracts import SIGNALS_STREAM, ShockSignal, canonical_bytes, quote_from_book
from intel_contracts.vocab import NS_PER_MS, NS_PER_SEC
from msgspec.structs import replace
from nats.aio.msg import Msg

from apps.api.services.intel_service import IntelReadService
from intel_bridge.contracts import decode_shock_signal
from intel_bridge.gate import AdvisoryAction
from intel_bridge.reader import (
    DECISION_COLUMNS,
    StoredDecision,
    decode_decision_row,
    reader_connection,
)
from intel_bridge.repository import PersistOutcome, PostgresShadowRepository
from tests.integration.disposable import PostgresTestEndpoints
from tests.integration.intel_stack import IntelTestStack
from tests.unit.test_intel_bridge import fixture_payload, make_signal_at

pytestmark = pytest.mark.integration


def _signal(offset_ms: int) -> ShockSignal:
    base = decode_shock_signal(fixture_payload())
    return make_signal_at(
        base, base.assets, ts_published_ns=base.ts_published_ns + offset_ms * NS_PER_MS
    )


def _subject(signal: ShockSignal) -> str:
    return f"intel.shock.{signal.assets[0].ticker}"


async def _decisions(dsn: str, signal: ShockSignal) -> list[StoredDecision]:
    async with reader_connection(dsn) as conn:
        assert await conn.fetchval("SELECT current_user") == "oracle_reader"
        rows = await conn.fetch(
            f"SELECT {DECISION_COLUMNS} FROM intel_shadow.decisions "
            "WHERE signal_id = $1 ORDER BY revision",
            UUID(signal.signal_id),
        )
    return [decode_decision_row(row) for row in rows]


async def _settled(stack: IntelTestStack, last_seq: int) -> None:
    await stack.connection.flush(timeout=3)
    # Client flush confirms the transport; the JetStream consumer can apply
    # settlements asynchronously. Require the broker to report the final floor.
    async with asyncio.timeout(3):
        while True:
            info = await stack.jetstream.consumer_info(SIGNALS_STREAM, "trading")
            if (
                info.num_ack_pending == info.num_pending == 0
                and info.ack_floor
                and info.ack_floor.stream_seq == last_seq
            ):
                return
            await asyncio.sleep(0.02)


async def _pending_redelivery(stack: IntelTestStack) -> float:
    # Check the actual durable, not a fabricated second message or an explicit NAK.
    # Sleep from the first delivery, retaining the production 60 s ACK policy.
    await stack.connection.flush(timeout=3)
    info = await stack.jetstream.consumer_info(SIGNALS_STREAM, "trading")
    assert info.num_ack_pending == 1 and info.num_pending == 0
    assert info.ack_floor and info.ack_floor.stream_seq == 0
    assert info.config.ack_wait == 60.0
    return info.config.ack_wait


async def _wait_for_redelivery(ack_wait: float, delivered_at: float) -> None:
    await asyncio.sleep(max(0, delivered_at + ack_wait + 0.1 - asyncio.get_running_loop().time()))


async def test_two_revisions_survive_jetstream_dedup(
    intel_stack: IntelTestStack, disposable_postgres: PostgresTestEndpoints
) -> None:
    one = decode_shock_signal(fixture_payload())
    two = decode_shock_signal(fixture_payload("institutional_revision_2"))
    assert (one.signal_id, one.revision) == (two.signal_id, 1) and two.revision == 2
    info = await intel_stack.jetstream.stream_info(SIGNALS_STREAM)
    assert info.config.duplicate_window == 60.0
    async with intel_stack.observer(lambda: one.ts_published_ns + 10) as runner:
        async with asyncio.timeout(1):
            first = await intel_stack.publish(one)
            second = await intel_stack.publish(two)
        assert first.stream == second.stream == SIGNALS_STREAM
        assert not first.duplicate and not second.duplicate and second.seq == first.seq + 1
        assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.DECISION]
        assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.DECISION]
    await _settled(intel_stack, second.seq)
    rows = await _decisions(disposable_postgres.reader_dsn, one)
    assert [r.signal for r in rows] == [one, two]
    assert all(r.advisory_multiplier == 1.0 for r in rows)


async def test_out_of_order_revision_is_audit_only(
    intel_stack: IntelTestStack, disposable_postgres: PostgresTestEndpoints
) -> None:
    three = replace(_signal(20), revision=3)
    two = replace(three, revision=2)
    now = three.ts_published_ns + 10
    dsn = disposable_postgres.reader_dsn
    async with intel_stack.observer(lambda: now) as runner:
        await intel_stack.publish(three)
        assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.DECISION]
        [active] = await _decisions(dsn, three)
        assert active.action is AdvisoryAction.ACCEPTED_ENTRY
        now += 1  # The stale audit arrival really is the newer receipt.
        ack = await intel_stack.publish(two)
        assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.STALE_REVISION]
    await _settled(intel_stack, ack.seq)
    stale, current = await _decisions(dsn, three)
    assert stale.signal == two and stale.ts_received_ns > current.ts_received_ns
    assert stale.action is AdvisoryAction.IGNORED_STALE_REVISION
    assert stale.reasons == ("older_than_persisted_revision", "latest_revision:3")
    assert stale.assets == () and current == active
    health, _, error = await IntelReadService(paper_read_dsn=dsn)._shadow_health()
    assert error is None and (health["latest_signal_id"], health["latest_revision"]) == (
        three.signal_id,
        3,
    )


async def test_exact_duplicate_has_one_decision_and_clean_ack(
    intel_stack: IntelTestStack, disposable_postgres: PostgresTestEndpoints
) -> None:
    signal = replace(_signal(30), revision=2)
    async with intel_stack.observer(lambda: signal.ts_published_ns + 10) as runner:
        first = await intel_stack.publish(signal)
        retry = await intel_stack.publish(signal)
        assert retry.duplicate is True and retry.seq == first.seq
        assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.DECISION]
        initial = await _decisions(disposable_postgres.reader_dsn, signal)
        # Bypass broker dedup deliberately, as after a dedup window or for an old publisher.
        replay = await intel_stack.jetstream.publish(_subject(signal), canonical_bytes(signal))
        assert replay.seq == first.seq + 1
        assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.DUPLICATE]
    await _settled(intel_stack, replay.seq)
    assert len(initial) == 1 and await _decisions(disposable_postgres.reader_dsn, signal) == initial


async def test_expiry_boundary_is_exclusive_to_the_nanosecond(
    intel_stack: IntelTestStack, disposable_postgres: PostgresTestEndpoints
) -> None:
    base = _signal(40)
    asset = base.assets[0]
    stamp = base.ts_published_ns
    assert asset.quote.bid is not None and asset.quote.ask is not None
    fresh = quote_from_book(
        ticker=asset.ticker,
        venue_track=asset.venue_track,
        session_state="RTH",
        quote_ts_ns=stamp,
        bid=asset.quote.bid,
        ask=asset.quote.ask,
        now_ns=stamp,
    )
    signal = make_signal_at(base, [replace(asset, quote=fresh)], half_life_sec=60)
    expiry = stamp + 60 * NS_PER_SEC
    assert signal.expires_at_ns == expiry
    decision_times = iter((expiry - 1, expiry, expiry + 1))
    now = expiry - 1
    async with intel_stack.observer(lambda: now) as runner:
        for revision in range(1, 4):
            now = next(decision_times)
            ack = await intel_stack.publish(replace(signal, revision=revision))
            assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.DECISION]
            await _settled(intel_stack, ack.seq)
    rows = await _decisions(disposable_postgres.reader_dsn, signal)
    assert [(r.decision_time_ns, r.action) for r in rows] == [
        (expiry - 1, AdvisoryAction.ACCEPTED_ENTRY),
        (expiry, AdvisoryAction.REJECTED_EXPIRED),
        (expiry + 1, AdvisoryAction.REJECTED_EXPIRED),
    ]


async def test_future_publication_is_rejected_and_acked(
    intel_stack: IntelTestStack, disposable_postgres: PostgresTestEndpoints
) -> None:
    signal = _signal(50)
    async with intel_stack.observer(lambda: signal.ts_published_ns - 1) as runner:
        ack = await intel_stack.publish(signal)
        assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.DECISION]
    await _settled(intel_stack, ack.seq)
    [row] = await _decisions(disposable_postgres.reader_dsn, signal)
    assert row.action is AdvisoryAction.REJECTED_FUTURE_TIMESTAMP
    assert row.reasons == ("published_after_decision",)
    assert row.decision_time_ns + 1 == row.signal.ts_published_ns


async def test_database_commit_failure_leaves_unacked_until_redelivery(
    intel_stack: IntelTestStack,
    disposable_postgres: PostgresTestEndpoints,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    signal = _signal(60)
    commit_fault = await asyncpg.connect(disposable_postgres.migration_dsn, timeout=3)
    deliveries: list[tuple[int, int]] = []
    real_ack = Msg.ack

    async def observe_ack(message: Msg) -> None:
        deliveries.append((message.metadata.sequence.stream, message.metadata.num_delivered))
        await real_ack(message)

    monkeypatch.setattr(Msg, "ack", observe_ack)
    try:
        # A real deferred constraint trigger trips *at* COMMIT, after INSERT
        # has succeeded. All DDL is scoped to the harness-created fixture DB.
        await commit_fault.execute("""
            CREATE FUNCTION intel_shadow.fixture_reject_commit() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN
                RAISE EXCEPTION 'fixture_deferred_commit_failure';
            END $$;
            CREATE CONSTRAINT TRIGGER fixture_reject_commit AFTER INSERT
              ON intel_shadow.decisions DEFERRABLE INITIALLY DEFERRED
              FOR EACH ROW EXECUTE FUNCTION intel_shadow.fixture_reject_commit();
        """)
        async with intel_stack.observer(lambda: signal.ts_published_ns + 10) as runner:
            try:
                ack = await intel_stack.publish(signal)
                first_at = asyncio.get_running_loop().time()
                assert await runner.poll_once() == []
                assert runner.database_failures == 1 and runner.last_error == "intel_persist_failed"
                assert any(
                    r.message == "intel_persist_failed" and r.error_type == "RaiseError"
                    for r in caplog.records
                )
                assert not deliveries and not await _decisions(
                    disposable_postgres.reader_dsn, signal
                )
                wait_s = await _pending_redelivery(intel_stack)
            finally:
                await commit_fault.execute(
                    "DROP FUNCTION intel_shadow.fixture_reject_commit() CASCADE"
                )
            await _wait_for_redelivery(wait_s, first_at)
            assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.DECISION]
    finally:
        await commit_fault.close()
    await _settled(intel_stack, ack.seq)
    assert deliveries == [(ack.seq, 2)]
    [row] = await _decisions(disposable_postgres.reader_dsn, signal)
    assert row.action is AdvisoryAction.ACCEPTED_ENTRY


async def test_ack_failure_after_commit_redelivers_without_second_decision(
    intel_stack: IntelTestStack,
    disposable_postgres: PostgresTestEndpoints,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signal = _signal(70)
    initial: list[StoredDecision] = []
    deliveries: list[tuple[int, int]] = []
    real_ack = Msg.ack

    async def fail_first_ack(message: Msg) -> None:
        deliveries.append((message.metadata.sequence.stream, message.metadata.num_delivered))
        if message.metadata.num_delivered == 1:
            # Visibility to a *separate* reader connection proves COMMIT happened
            # before the first attempted ACK. Do not send an ACK on this attempt.
            initial.extend(await _decisions(disposable_postgres.reader_dsn, signal))
            raise ConnectionError("fixture lost connection before ACK")
        await real_ack(message)

    monkeypatch.setattr(Msg, "ack", fail_first_ack)
    now = signal.ts_published_ns + 10
    async with intel_stack.observer(lambda: now) as runner:
        ack = await intel_stack.publish(signal)
        first_at = asyncio.get_running_loop().time()
        assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.DECISION]
        assert runner.last_error == "nats_settlement_failed" and not runner.subscribed
        assert len(initial) == 1 and initial[0].action is AdvisoryAction.ACCEPTED_ENTRY
        assert deliveries == [(ack.seq, 1)]
    wait_s = await _pending_redelivery(intel_stack)
    await _wait_for_redelivery(wait_s, first_at)
    fresh_repository = await PostgresShadowRepository.create(disposable_postgres.intel_dsn)
    try:
        async with intel_stack.observer(
            lambda: now + 100, repository=fresh_repository
        ) as restarted:
            assert [r.outcome for r in await restarted.poll_once()] == [PersistOutcome.DUPLICATE]
    finally:
        await fresh_repository.close()
    await _settled(intel_stack, ack.seq)
    assert deliveries == [(ack.seq, 1), (ack.seq, 2)]
    assert await _decisions(disposable_postgres.reader_dsn, signal) == initial


async def test_poison_and_duplicate_object_keys_commit_before_term(
    intel_stack: IntelTestStack,
    disposable_postgres: PostgresTestEndpoints,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signal = _signal(80)
    wire = canonical_bytes(signal)
    assets = json.loads(wire)["assets"]
    quote_key = f'"bid":{assets[0]["quote"]["bid"]}'.encode()
    poison_payloads = (
        b"{poison-e2e",
        wire.replace(b'"signal_id":', b'"signal_id":"discarded","signal_id":', 1),
        wire.replace(quote_key, quote_key + b"," + quote_key, 1),
    )
    assert len(set(poison_payloads)) == 3 and wire not in poison_payloads
    term_observed: list[str] = []
    real_term = Msg.term

    async def verify_quarantine_first(message: Msg) -> None:
        digest = sha256(message.data).hexdigest()
        async with reader_connection(disposable_postgres.reader_dsn) as conn:
            row = await conn.fetchrow(
                "SELECT reason, payload_head FROM intel_shadow.quarantine "
                "WHERE subject = $1 AND payload_sha256 = $2",
                message.subject,
                digest,
            )
            assert await conn.fetchval("SELECT count(*) FROM intel_shadow.decisions") == 0
        assert row is not None and row["payload_head"] == message.data[:512]
        assert row["reason"] == "invalid_shock_payload"
        term_observed.append(digest)
        await real_term(message)

    async def reject_ack(_message: Msg) -> None:
        pytest.fail("poison must TERM, not ACK")

    monkeypatch.setattr(Msg, "term", verify_quarantine_first)
    monkeypatch.setattr(Msg, "ack", reject_ack)
    async with intel_stack.observer(lambda: signal.ts_published_ns + 10) as runner:
        for payload in poison_payloads:
            ack = await intel_stack.jetstream.publish(_subject(signal), payload)
            assert [r.outcome for r in await runner.poll_once()] == [PersistOutcome.POISON]
            assert runner.last_error is None
            await _settled(intel_stack, ack.seq)
    assert term_observed == [sha256(p).hexdigest() for p in poison_payloads]
