"""Function-scoped cross-repo JetStream fixture on the disposable harness only."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import asyncpg
import nats
import pytest
from intel_contracts import SIGNALS_STREAM, ShockSignal, stream_by_name
from nats.aio.client import Client
from nats.js import JetStreamContext
from nats.js.api import PubAck

from intel_bridge.repository import PostgresShadowRepository
from intel_bridge.shadow_runner import IntelShadowRunner
from tests.integration.disposable import PostgresTestEndpoints


@dataclass(slots=True)
class IntelTestStack:
    connection: Client
    jetstream: JetStreamContext
    repository: PostgresShadowRepository
    publish_signal: Callable[[Client, ShockSignal], Awaitable[list[tuple[str, PubAck]]]]

    @asynccontextmanager
    async def observer(
        self, clock: Callable[[], int], *, repository: PostgresShadowRepository | None = None
    ) -> AsyncIterator[IntelShadowRunner]:
        runner = IntelShadowRunner(
            self.connection, repository or self.repository, clock=clock, quote_synthetic=True
        )
        assert await runner.start(), runner.last_error
        try:
            yield runner
        finally:
            await runner.stop()

    async def publish(self, signal: ShockSignal) -> PubAck:
        [(subject, ack)] = await self.publish_signal(self.connection, signal)
        assert subject == f"intel.shock.{signal.assets[0].ticker}"
        return ack


@pytest.fixture
async def empty_intel_tables(disposable_postgres: PostgresTestEndpoints) -> AsyncIterator[None]:
    # Separate from paper rows; only the harness-created migration owner can reset these.
    conn = await asyncpg.connect(disposable_postgres.migration_dsn, timeout=3)
    try:
        reset = "TRUNCATE intel_shadow.decisions, intel_shadow.quarantine RESTART IDENTITY"
        await conn.execute(reset)
        try:
            yield
        finally:
            await conn.execute(reset)
    finally:
        await conn.close()


@pytest.fixture
async def intel_stack(
    disposable_postgres: PostgresTestEndpoints,
    disposable_nats: str,
    monkeypatch: pytest.MonkeyPatch,
    empty_intel_tables: None,
) -> AsyncIterator[IntelTestStack]:
    assert empty_intel_tables is None  # The harness reset is required; never use operational rows.
    # CI checks out the exact Intel pin as a sibling. No package install, network
    # retrieval, or fallback publisher in this test; a missing checkout fails.
    sibling_src = Path(__file__).resolve().parents[3] / "oracle-intel/src"
    monkeypatch.syspath_prepend(str(sibling_src))
    from oracle_intel.bus import nats as producer
    from oracle_intel.consumers import CONSUMERS

    assert Path(producer.__file__).resolve().is_relative_to(sibling_src.resolve())
    connection = await nats.connect(disposable_nats, allow_reconnect=False, connect_timeout=3)
    created = False
    try:
        js = connection.jetstream(timeout=3)
        created = await producer.ensure_streams(connection, [stream_by_name(SIGNALS_STREAM)]) == [
            SIGNALS_STREAM
        ]
        assert created, "the disposable stream must start empty"
        trading = next(spec for spec in CONSUMERS if spec.name == "trading")
        assert await producer.ensure_consumers(connection, [trading]) == [
            f"{SIGNALS_STREAM}/trading"
        ]
        repository = await PostgresShadowRepository.create(disposable_postgres.intel_dsn)
        try:
            yield IntelTestStack(connection, js, repository, producer.publish_signal)
        finally:
            await repository.close()
    finally:
        try:
            if created and connection.is_connected:
                await connection.jetstream(timeout=3).delete_stream(SIGNALS_STREAM)
        finally:
            await connection.close()
