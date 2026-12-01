"""Consumer-side verification with real JetStream and an isolated PostgreSQL."""

from __future__ import annotations

from itertools import count

import asyncpg
import nats
import pytest
from intel_contracts import SIGNALS_STREAM, stream_by_name
from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy, StorageType, StreamConfig

from intel_bridge import reader
from intel_bridge.contracts import INTEL_SHOCK_FILTER, decode_shock_signal
from intel_bridge.repository import PersistOutcome, PostgresShadowRepository, WriterRoleError
from intel_bridge.shadow_runner import IntelShadowRunner
from scripts.eval_intel_shadow_markout import load_persisted_decisions
from tests.integration.disposable import PostgresTestEndpoints
from tests.unit.test_intel_bridge import fixture_payload

pytestmark = pytest.mark.integration


async def test_jetstream_decision_quarantine_and_read_only_projection(
    disposable_postgres: PostgresTestEndpoints,
    disposable_nats: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dsn = disposable_postgres
    # Deliberately publish a shared wire fixture, not via a live collector.
    payload = fixture_payload()
    signal = decode_shock_signal(payload)
    subject = f"intel.shock.{signal.assets[0].ticker}"
    clock = count(signal.ts_published_ns + 10).__next__
    spec = stream_by_name(SIGNALS_STREAM)
    nc = await nats.connect(disposable_nats, allow_reconnect=False, connect_timeout=3)
    stream_created = False
    try:
        js = nc.jetstream(timeout=3)
        await js.add_stream(
            config=StreamConfig(
                name=SIGNALS_STREAM,
                subjects=list(spec.subjects),
                storage=StorageType.MEMORY,
                max_age=spec.max_age_ns / 1_000_000_000,
                duplicate_window=spec.duplicate_window_ns / 1_000_000_000,
                max_msg_size=spec.max_msg_size,
            )
        )
        stream_created = True
        await js.add_consumer(
            SIGNALS_STREAM,
            config=ConsumerConfig(
                durable_name="trading",
                filter_subject=INTEL_SHOCK_FILTER,
                deliver_policy=DeliverPolicy.ALL,
                ack_policy=AckPolicy.EXPLICIT,
                max_deliver=10,
                ack_wait=60.0,
                max_ack_pending=4096,
            ),
        )
        with pytest.raises(WriterRoleError):
            await PostgresShadowRepository.create(dsn.paper_dsn)
        with pytest.raises(reader.ReaderRoleError):
            async with reader.reader_connection(dsn.intel_dsn):
                pytest.fail("Intel writer must never open a reader snapshot")

        async def deliver(data: bytes, expected: PersistOutcome) -> None:
            repository = await PostgresShadowRepository.create(dsn.intel_dsn)
            runner = IntelShadowRunner(nc, repository, clock=clock, quote_synthetic=True)
            try:
                assert await runner.start()
                await js.publish(subject, data)  # No broker dedup key: test persistence dedup.
                assert [r.outcome for r in await runner.poll_once()] == [expected]
                await nc.flush(timeout=3)
            finally:
                await runner.stop()
                await repository.close()

        await deliver(payload, PersistOutcome.DECISION)
        await deliver(payload, PersistOutcome.DUPLICATE)
        await deliver(b"{bad", PersistOutcome.POISON)
        info = await js.consumer_info(SIGNALS_STREAM, "trading")
        assert info.num_ack_pending == info.num_pending == 0
        assert info.ack_floor and info.ack_floor.stream_seq == 3
        monkeypatch.setenv("ORACLE_PAPER_READ_DSN", dsn.reader_dsn)
        decisions, poison = await load_persisted_decisions(since_ns=None, as_of_ns=None)
        assert poison == {"invalid_shock_payload": 1}
        assert len(decisions) == 1
        first = decisions[0]
        assert first.persisted and first.signal == signal and first.revision == 1
        assert first.ts_received_ns is not None and first.decision_time_ns is not None
        assert signal.ts_published_ns < first.ts_received_ns < first.decision_time_ns
        assert first.quote_synthetic is True
        async with reader.reader_connection(dsn.reader_dsn) as read_connection:
            assert await read_connection.fetchval("SHOW transaction_read_only") == "on"
            with pytest.raises(asyncpg.ReadOnlySQLTransactionError):
                await read_connection.execute("DELETE FROM intel_shadow.decisions WHERE false")
    finally:
        try:
            if stream_created and nc.is_connected:
                await js.delete_stream(SIGNALS_STREAM)
        finally:
            await nc.close()
