"""BL-750 / BL-746 wiring: the shadow runner degrades, never blocks.

Uses fake broker objects (no network): the adapter contract is what is
under test -- poison term, decoded/duplicate ack, disconnect -> degraded
watchdog, and the guarantee that broker failures never raise into the
caller.
"""

from __future__ import annotations

import json
import pathlib
import sys
from dataclasses import dataclass, field

import pytest

from core.events.intel_bridge import (
    AdvisoryAction,
    AdvisoryDecision,
    AdvisorySignal,
    BridgeWatchdog,
    IntelSignalConsumer,
)
from core.events.intel_shadow_runner import IntelShadowRunner

FIXTURE = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "bridge_snapshots.json"
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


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


async def test_shadow_log_records_post_dedup_decisions_for_offline_markout(
    good_payload: bytes, tmp_path
) -> None:
    """BL-748 soak sink: every post-dedup decision lands on one JSONL line

    with ts_received_ns, ids, state and executable price_t0 -- directly
    joinable with intel_markout.compute_markouts.  Duplicates must NOT
    produce extra lines; write failures are counted, never raised.
    """
    consumer = IntelSignalConsumer()
    log_path = tmp_path / "shadow" / "decisions.jsonl"
    messages = [
        FakeMessage(data=good_payload, subject="intel.shock.NVDA"),
        FakeMessage(data=good_payload, subject="intel.shock.NVDA"),  # duplicate copy
        FakeMessage(data=b"{broken", subject="intel.shock.NVDA"),  # poison: no line
    ]
    subscription = FakePullSubscription(batches=[messages])
    runner = IntelShadowRunner(
        connection=FakeConnection(subscription=subscription),
        consumer=consumer,
        shadow_log_path=log_path,
    )
    assert await runner.start() is True
    results = await runner.poll_once(now_ns=1_000)
    assert [r.outcome for r in results] == ["decoded", "duplicate", "poison"]
    runner.close()

    lines = log_path.read_text().splitlines()
    assert len(lines) == 1  # duplicates and poison never log
    record = json.loads(lines[0])
    assert record["ts_received_ns"] == 1_000
    assert record["decision"] == "ACCEPTED_ENTRY"
    assert record["verify_state"] == "INSTITUTIONAL_CONFIRMED"
    assert record["advisory_multiplier"] == 1.0
    executables = record["executables"]
    assert len(executables) == 1
    assert executables[0]["ticker"] == "NVDA"
    assert executables[0]["price_t0"] == pytest.approx(161.85, abs=1e-6)
    assert executables[0]["signed_edge"] == pytest.approx(-1.0)

    # a second poll appends (append-only), never rewrites
    subscription.batches.append([FakeMessage(data=good_payload, subject="intel.shock.NVDA")])
    await runner.poll_once(now_ns=2_000)  # same signal after TTL window? no: dedup says duplicate
    runner.close()
    lines = log_path.read_text().splitlines()
    assert len(lines) == 1  # duplicate within TTL still not logged

    # write-failure path: counted, never raised
    broken = IntelShadowRunner(
        connection=FakeConnection(subscription=FakePullSubscription(batches=[])),
        consumer=IntelSignalConsumer(),
        shadow_log_path=tmp_path / "shadow",  # a directory: open() will fail
    )
    broken._append_decision.__wrapped__ if hasattr(broken._append_decision, "__wrapped__") else None
    snapshots = json.loads(FIXTURE.read_text())
    from core.events.intel_bridge import AdvisorySignal

    signal = AdvisorySignal.model_validate(snapshots["cases"]["institutional_executable"]["signal"])

    decision = AdvisoryDecision(
        action=AdvisoryAction.ACCEPTED_ENTRY,
        reasons=(),
        confidence=1.0,
        advisory_multiplier=1.0,
        assets=(),
        signal_id=signal.signal_id,
        cluster_id=signal.cluster_id,
        event_type=signal.event_type,
        verify_state=signal.verify_state,
        now_ns=1,
    )
    broken._append_decision(signal, decision)  # must not raise
    assert broken.log_errors == 1
    assert broken.last_error is not None and "shadow log" in broken.last_error


async def test_shadow_log_shape_joins_with_compute_markouts(good_payload: bytes, tmp_path) -> None:
    """The JSONL record carries everything compute_markouts needs offline:

    replay one logged decision through the harness without the broker.
    """
    from core.events.intel_bridge import AdvisorySignal
    from core.events.intel_markout import HORIZON_NS, MarkoutHorizon, PricePoint, compute_markouts

    consumer = IntelSignalConsumer()
    runner = IntelShadowRunner(
        connection=FakeConnection(subscription=FakePullSubscription(batches=[])),
        consumer=consumer,
        shadow_log_path=tmp_path / "decisions.jsonl",
    )
    subscription = FakePullSubscription(batches=[[FakeMessage(good_payload, "intel.shock.NVDA")]])
    runner.subscription = subscription
    runner.subscribed = True
    await runner.poll_once(now_ns=5_000)
    runner.close()

    record = json.loads((tmp_path / "decisions.jsonl").read_text().splitlines()[0])
    signal = AdvisorySignal.model_validate(json.loads(good_payload))
    # compute_markouts targets horizons from the signal's own ts_published_ns;
    # ts_received_ns travels in the log for the soak timeline, the markout
    # grid is anchored to producer time.
    prices = [
        PricePoint(
            ticker=view["ticker"],
            price=view["price_t0"] * 1.01,
            ts_ns=signal.ts_published_ns + HORIZON_NS[MarkoutHorizon.M15],
        )
        for view in record["executables"]
    ]
    rows = compute_markouts(signal, record["decision"], prices)
    m15 = next(row for row in rows if row.horizon == "15m")
    assert m15.measured is True
    assert m15.price_t0 == pytest.approx(record["executables"][0]["price_t0"])


# ── STEP 2 B2: timeout/CLI/quote-synthetic regressions ──────────────


class _TimeoutThenRealSubscription(FakePullSubscription):
    """First fetch times out (empty feed), then delivers."""

    async def fetch(self, *, batch: int, timeout: float):
        self.fetch_calls += 1
        if self.fetch_calls == 1:
            raise TimeoutError("fetch timed out")
        return await super().fetch(batch=batch, timeout=timeout)


async def test_fetch_timeout_is_a_quiet_empty_poll_not_an_outage(good_payload: bytes) -> None:
    """BL-750 regression: a JetStream fetch timeout is the NORMAL state of

    a quiet feed.  It must return an empty batch WITHOUT degrading the
    watchdog and WITHOUT touching last_error.
    """
    consumer = IntelSignalConsumer(watchdog=BridgeWatchdog())
    subscription = _TimeoutThenRealSubscription(
        batches=[[FakeMessage(good_payload, "intel.shock.NVDA")]]
    )
    runner = IntelShadowRunner(
        connection=FakeConnection(subscription=subscription), consumer=consumer
    )
    assert await runner.start() is True
    empty = await runner.poll_once(now_ns=1)
    assert empty == []
    assert consumer.watchdog is not None
    health = consumer.watchdog.health(now_ns=2)
    # the quiet poll must NOT add a degradation reason (no "fetch failed")
    assert health.reasons == ("no signal ever decoded",)
    assert not any("fetch" in reason for reason in health.reasons)
    assert runner.last_error is None
    real = await runner.poll_once(now_ns=3)
    assert len(real) == 1 and real[0].outcome == "decoded"


async def test_stop_flushes_and_closes_the_shadow_log(good_payload: bytes, tmp_path) -> None:
    """``stop()`` must flush + close the JSONL sink (readable right after)."""
    consumer = IntelSignalConsumer()
    log_path = tmp_path / "decisions.jsonl"
    subscription = FakePullSubscription(batches=[[FakeMessage(good_payload, "intel.shock.NVDA")]])
    runner = IntelShadowRunner(
        connection=FakeConnection(subscription=subscription),
        consumer=consumer,
        shadow_log_path=log_path,
    )
    await runner.start()
    await runner.poll_once(now_ns=1)
    await runner.stop()
    assert log_path.read_text().count("\n") == 1  # flushed and closed
    assert runner.subscribed is False


def test_shadow_log_carries_published_ts_and_synthetic_flag(good_payload, tmp_path) -> None:
    """Offline analysis must be able to tell synthetic price_t0 from real."""
    consumer = IntelSignalConsumer()
    runner = IntelShadowRunner(
        connection=None,
        consumer=consumer,
        shadow_log_path=tmp_path / "d.jsonl",
        quote_synthetic=True,
    )
    signal = AdvisorySignal.model_validate(json.loads(good_payload))

    decision = AdvisoryDecision(
        action=AdvisoryAction.ACCEPTED_ENTRY,
        reasons=(),
        confidence=1.0,
        advisory_multiplier=1.0,
        assets=(),
        signal_id=signal.signal_id,
        cluster_id=signal.cluster_id,
        event_type=signal.event_type,
        verify_state=signal.verify_state,
        now_ns=9,
    )
    record = runner.shadow_log(signal, decision)
    assert record["ts_published_ns"] == signal.ts_published_ns
    assert record["ts_event_ns"] == signal.ts_event_ns
    assert record["quote_synthetic"] is True
    runner.quote_synthetic = False
    assert runner.shadow_log(signal, decision)["quote_synthetic"] is False


async def test_run_forever_reconnects_after_broker_death(good_payload: bytes) -> None:
    """The soak loop survives a dead broker: degrade, back off, re-attach."""
    consumer = IntelSignalConsumer(watchdog=BridgeWatchdog())
    subscription = FakePullSubscription(
        batches=[[FakeMessage(good_payload, "intel.shock.NVDA")]], fail_after=1
    )
    connection = FakeConnection(subscription=subscription)
    runner = IntelShadowRunner(connection=connection, consumer=consumer)
    assert await runner.start() is True
    await runner.poll_once(now_ns=1)  # first batch OK
    await runner.poll_once(now_ns=2)  # broker dies here -> degraded, no raise
    assert consumer.watchdog is not None
    assert consumer.watchdog.health(now_ns=3).degraded is True
    # a fresh attach succeeds again (the loop's job in run_forever)
    connection.fail_attach = False
    connection.subscription = FakePullSubscription(batches=[])
    assert await runner.start() is True


# ── STEP 2 B3: offline PIT adapter smoke ─────────────────────────────


def _make_ohlcv_parquet(directory, ticker: str, rows: list[tuple[str, float]]) -> None:
    import datetime as dt

    import duckdb

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{ticker}_1h.parquet"
    connection = duckdb.connect()
    try:
        connection.execute(
            "CREATE TABLE ticks (Date TIMESTAMP, Open DOUBLE, High DOUBLE, Low DOUBLE, "
            "Close DOUBLE, Volume BIGINT)"
        )
        for iso, close in rows:
            stamp = dt.datetime.fromisoformat(iso)
            connection.execute(
                "INSERT INTO ticks VALUES (?, ?, ?, ?, ?, ?)",
                [stamp, close, close, close, close, 1000],
            )
        connection.execute(f"COPY ticks TO '{path}' (FORMAT PARQUET)")
    finally:
        connection.close()


def test_eval_intel_shadow_markout_smoke(good_payload, tmp_path) -> None:
    """End-to-end offline: JSONL log + OHLCV parquet -> deterministic JSON."""
    import datetime as dt

    from core.events.intel_bridge import AdvisorySignal
    from core.events.intel_shadow_runner import IntelShadowRunner

    signal = AdvisorySignal.model_validate(json.loads(good_payload))
    log_path = tmp_path / "logs" / "decisions.jsonl"
    runner = IntelShadowRunner(
        connection=None,
        consumer=IntelSignalConsumer(),
        shadow_log_path=log_path,
        quote_synthetic=True,
    )
    from core.events.intel_bridge import IntelAdvisoryGate

    gate_decision = IntelAdvisoryGate().evaluate(signal, now_ns=signal.ts_published_ns + 1)
    decision = runner.shadow_log(signal, gate_decision)
    assert decision["executables"], "gate decision must carry the tradable asset view"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(json.dumps(decision, sort_keys=True) + "\n", encoding="utf-8")

    # real PIT feed: parquet timestamps are second-granular while the signal
    # instant carries sub-second precision, so anchor the t0 bar a full second
    # AFTER published (first at-or-after = t0 bar), and the 15m+ bar after that.
    published_utc = dt.datetime.fromtimestamp(signal.ts_published_ns / 1e9, tz=dt.UTC)
    stamp = (published_utc + dt.timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    after = (published_utc + dt.timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    ohlcv = tmp_path / "ohlcv"
    _make_ohlcv_parquet(ohlcv, "NVDA", [(stamp, 160.0), (after, 156.8)])

    sys.path.insert(0, str(REPO_ROOT))
    import importlib

    adapter = importlib.import_module("scripts.eval_intel_shadow_markout")
    report_path = tmp_path / "report.json"
    code = adapter.main(
        ["--shadow-log", str(log_path), "--ohlcv-dir", str(ohlcv), "--report", str(report_path)]
    )
    assert code == 0
    report = json.loads(report_path.read_text())
    assert report["ok"] is True
    assert report["measured_signals"] == 1
    assert report["quote_synthetic_decisions"] == 1
    assert report["price_points"] >= 2
    key = f"{signal.event_type}|INSTITUTIONAL_CONFIRMED|15m"
    assert key in report["summary"]
    entry = report["summary"][key]
    assert entry["measured"] == 1  # reanchored t0=160.0 -> tn=156.8
    # bearish expectation (expected_sign=-1) on a -2% move: signed markout +2%
    assert entry["gross_mean"] == pytest.approx(0.02, abs=1e-6)
    assert entry["hit_rate"] == 1.0
    # determinism: same inputs -> same report bytes
    adapter.main(
        ["--shadow-log", str(log_path), "--ohlcv-dir", str(ohlcv), "--report", str(report_path)]
    )
    assert json.loads(report_path.read_text()) == report


async def test_fetch_failure_clears_subscription_for_reconnect(good_payload: bytes) -> None:
    """A non-timeout fetch failure must make run_forever re-attach durable."""
    consumer = IntelSignalConsumer(watchdog=BridgeWatchdog())
    subscription = FakePullSubscription(
        batches=[[FakeMessage(good_payload, "intel.shock.NVDA")]], fail_after=1
    )
    connection = FakeConnection(subscription=subscription)
    runner = IntelShadowRunner(connection=connection, consumer=consumer)
    assert await runner.start() is True
    await runner.poll_once(now_ns=1)
    assert runner.subscribed is True
    await runner.poll_once(now_ns=2)
    assert runner.subscribed is False
    assert runner.subscription is None
    connection.subscription = FakePullSubscription(batches=[])
    assert await runner.start() is True
    assert runner.subscribed is True
