"""BL-750 / BL-746 wiring: the shadow runner degrades, never blocks.

Uses fake broker objects (no network): the adapter contract is what is
under test -- poison term, decoded/duplicate ack, disconnect -> degraded
watchdog, and the guarantee that broker failures never raise into the
caller.
"""

from __future__ import annotations

import json
import pathlib
from dataclasses import dataclass, field

import pytest

from core.events.intel_bridge import BridgeWatchdog, IntelSignalConsumer
from core.events.intel_shadow_runner import IntelShadowRunner

FIXTURE = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "bridge_snapshots.json"


@dataclass
class FakePullSubscription:
    batches: list[list[FakeMessage]]
    fetch_calls: int = 0
    fail_after: int | None = None

    async def fetch(self, *, batch: int, timeout: float):  # noqa: ARG002
        self.fetch_calls += 1
        if self.fail_after is not None and self.fetch_calls > self.fail_after:
            raise RuntimeError("broker gone")
        if not self.batches:
            return []
        return self.batches.pop(0)


@dataclass
class FakeMessage:
    data: bytes
    subject: str
    acked: bool = False
    termed: bool = False

    async def ack(self):
        self.acked = True

    async def term(self):
        self.termed = True


@dataclass
class FakeConnection:
    subscription: FakePullSubscription | None = None
    fail_attach: bool = False
    closed: bool = False
    attach_calls: int = 0
    events: list[str] = field(default_factory=list)

    def jetstream(self):
        return self

    async def pull_subscribe(self, subject: str, durable: str, config=None):  # noqa: ARG002
        self.attach_calls += 1
        self.events.append(f"attach:{subject}:{durable}")
        if self.fail_attach:
            raise RuntimeError("no stream")
        assert self.subscription is not None
        return self.subscription

    async def close(self):
        self.closed = True


@pytest.fixture
def good_payload() -> bytes:
    snapshots = json.loads(FIXTURE.read_text())
    return json.dumps(snapshots["cases"]["institutional_executable"]["signal"]).encode()


async def test_runner_wires_durable_consumer_on_intel_shock_filter() -> None:
    consumer = IntelSignalConsumer()
    connection = FakeConnection(subscription=FakePullSubscription(batches=[]))
    runner = IntelShadowRunner(connection=connection, consumer=consumer)
    assert await runner.start() is True
    assert runner.subscribed is True
    assert connection.events == ["attach:intel.shock.*:trading"]


async def test_runner_degrades_when_attachment_fails() -> None:
    consumer = IntelSignalConsumer(watchdog=BridgeWatchdog())
    connection = FakeConnection(fail_attach=True)
    runner = IntelShadowRunner(connection=connection, consumer=consumer)
    assert await runner.start() is False
    assert runner.subscribed is False
    assert consumer.watchdog is not None
    health = consumer.watchdog.health(now_ns=1)
    assert health.degraded is True
    assert health.advisory_multiplier == 1.0


async def test_decoded_and_duplicate_are_acked_poison_is_termed(good_payload: bytes) -> None:
    consumer = IntelSignalConsumer()
    messages = [
        FakeMessage(data=good_payload, subject="intel.shock.NVDA"),
        FakeMessage(data=good_payload, subject="intel.shock.NVDA"),  # duplicate copy
        FakeMessage(data=b"{broken", subject="intel.shock.NVDA"),  # poison
    ]
    subscription = FakePullSubscription(batches=[messages])
    runner = IntelShadowRunner(
        connection=FakeConnection(subscription=subscription), consumer=consumer
    )
    assert await runner.start() is True
    results = await runner.poll_once(now_ns=1)
    assert [result.outcome for result in results] == ["decoded", "duplicate", "poison"]
    assert messages[0].acked and messages[1].acked
    assert messages[2].termed and not messages[2].acked
    assert consumer.stats.decoded == 1 and consumer.stats.duplicates == 1
    assert consumer.stats.poison == 1


async def test_fetch_failure_degrades_and_never_raises(good_payload: bytes) -> None:
    consumer = IntelSignalConsumer(watchdog=BridgeWatchdog())
    subscription = FakePullSubscription(
        batches=[[FakeMessage(good_payload, "intel.shock.NVDA")]], fail_after=1
    )
    runner = IntelShadowRunner(
        connection=FakeConnection(subscription=subscription), consumer=consumer
    )
    assert await runner.start() is True
    first = await runner.poll_once(now_ns=1)
    assert len(first) == 1
    second = await runner.poll_once(now_ns=2)  # broker exploded here
    assert second == []
    assert runner.last_error is not None and "broker gone" in runner.last_error
    assert consumer.watchdog is not None
    assert consumer.watchdog.health(now_ns=3).degraded is True


async def test_stop_closes_connection_and_degrades() -> None:
    consumer = IntelSignalConsumer(watchdog=BridgeWatchdog())
    connection = FakeConnection(subscription=FakePullSubscription(batches=[]))
    runner = IntelShadowRunner(connection=connection, consumer=consumer)
    await runner.start()
    await runner.stop()
    assert connection.closed is True
    assert runner.subscribed is False
    assert consumer.watchdog is not None
    assert consumer.watchdog.health(now_ns=1).degraded is True


async def test_no_connection_poll_is_a_clean_noop() -> None:
    consumer = IntelSignalConsumer(watchdog=BridgeWatchdog())
    runner = IntelShadowRunner(connection=None, consumer=consumer)
    assert await runner.start() is False
    assert await runner.poll_once(now_ns=1) == []
    assert consumer.stats.decoded == 0
