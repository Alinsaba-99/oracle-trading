"""Shadow runner wiring: NATS JetStream pull consumer for ``intel.shock.*``.

Thin adapter between the live broker and the pure bridge components
(:class:`~core.events.intel_bridge.IntelSignalConsumer`,
:class:`~core.events.intel_bridge.BridgeWatchdog`,
:mod:`core.events.intel_markout`).  Responsibilities, in order:

1. connect to NATS (failure = degraded bridge, not a crashed engine);
2. attach a durable pull consumer on ``intel.shock.*`` (the ``trading``
   consumer contract of oracle-intel: max_deliver 10, ack_wait 60 s);
3. hand each message payload to the pure consumer;
4. ack decoded/duplicate messages; ``term`` poison (consumer-side ring is
   the audit trail -- publishing into ``INTEL_DLQ`` would break the
   one-way contract);
5. optionally append every post-dedup decision to an append-only JSONL
   shadow log (``shadow_log_path``): one line per decision with the
   executable assets and their ``price_t0``, directly consumable offline
   by ``core.events.intel_markout`` for a 7--14 day soak test.

The runner NEVER publishes into any ``INTEL_*`` subject.  Outcome events
go to ``oracle.intel.outcome.v1`` through the ordinary EventBusClient.
Every broker error degrades the watchdog; it never raises into the caller.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import signal
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from core.events.intel_bridge import (
    INTEL_SHOCK_FILTER,
    AdvisoryDecision,
    AdvisorySignal,
    BridgeWatchdog,
    HandleResult,
    IntelSignalConsumer,
    clock_ns,
)

LOGGER = logging.getLogger(__name__)


class _JetStream(Protocol):
    """The slice of nats-py JetStreamContext this adapter touches."""

    def pull_subscribe(self, subject: str, durable: str, config: Any | None = None) -> Any: ...


class _NatsConnection(Protocol):
    def jetstream(self) -> _JetStream: ...

    async def close(self) -> None: ...


def _consumer_config(max_deliver: int, ack_wait_s: float) -> Any | None:
    """A real ``nats.js.api.ConsumerConfig`` when nats-py is importable.

    Passing a bare ``dict`` to ``pull_subscribe(config=...)`` crashes real
    nats-py; mocks in tests accept anything, so the helper degrades to
    ``None`` (attach to the durable the producer already created with the
    contract settings: max_deliver 10, ack_wait 60 s) instead of guessing.
    """

    try:
        from nats.js.api import ConsumerConfig

        return ConsumerConfig(
            durable_name=None,  # attach; the durable name is passed separately
            filter_subject=INTEL_SHOCK_FILTER,
            max_deliver=max_deliver,
            ack_wait=ack_wait_s,
        )
    except ModuleNotFoundError:  # pragma: no cover - exercised only without nats-py
        return None


#: fetch timeouts that mean "no message right now", not "broker broken".
_FETCH_TIMEOUTS: tuple[type[Exception], ...] = ()


def _fetch_timeout_types() -> tuple[type[Exception], ...]:
    global _FETCH_TIMEOUTS
    if _FETCH_TIMEOUTS:
        return _FETCH_TIMEOUTS
    types: list[type[Exception]] = [TimeoutError]
    try:
        from nats.js.errors import FetchTimeoutError

        types.append(FetchTimeoutError)
    except ModuleNotFoundError:  # pragma: no cover
        pass
    try:
        from nats.errors import TimeoutError as NatsTimeoutError

        types.append(NatsTimeoutError)
    except ModuleNotFoundError:  # pragma: no cover
        pass
    # dedupe while keeping order (nats.errors.TimeoutError may BE TimeoutError)
    seen: set[type[Exception]] = set()
    ordered: list[type[Exception]] = []
    for item in types:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    _FETCH_TIMEOUTS = tuple(ordered)
    return _FETCH_TIMEOUTS


@dataclass
class IntelShadowRunner:
    """Drive :class:`IntelSignalConsumer` from a live NATS connection."""

    connection: _NatsConnection | None
    consumer: IntelSignalConsumer
    durable: str = "trading"  # oracle-intel consumers.py: trading consumer
    max_deliver: int = 10
    ack_wait_s: float = 60.0
    batch: int = 32
    #: Append-only JSONL decision log for offline markout analysis.  When
    #: set, every post-dedup decision is flushed (line-buffered) before the
    #: message is acked; a log write failure degrades nothing but is counted
    #: in ``log_errors`` (the decision still lives in memory + redelivery).
    shadow_log_path: str | Path | None = None
    #: mirror of the producer's quote reality (no production feed yet):
    #: recorded on every shadow-log line so offline analysis can tell a
    #: synthetic price_t0 from a market one without guessing.
    quote_synthetic: bool = True
    subscribed: bool = False
    last_error: str | None = None
    log_errors: int = 0
    subscription: Any = field(default=None, init=False, repr=False)
    _log_handle: Any = field(default=None, init=False, repr=False)

    def shadow_log(self, signal: AdvisorySignal, decision: AdvisoryDecision) -> dict[str, Any]:
        """Build one JSONL record; pure so tests can assert the shape."""

        return {
            "schema_version": "v1",
            "ts_received_ns": decision.now_ns,
            "signal_id": signal.signal_id,
            "cluster_id": signal.cluster_id,
            "event_type": signal.event_type,
            "vertical": signal.vertical,
            "verify_state": signal.verify_state,
            "verify_score": signal.verify_score,
            "novelty_score": signal.novelty_score,
            "ts_published_ns": signal.ts_published_ns,
            "ts_event_ns": signal.ts_event_ns,
            #: True while the producer quote feed is synthetic (soak default):
            #: offline analysis MUST NOT read executables[].price_t0 as market
            #: data; it re-anchors t0 from real PIT prices instead.
            "quote_synthetic": self.quote_synthetic,
            "decision": decision.action.value,
            "confidence": decision.confidence,
            "advisory_multiplier": decision.advisory_multiplier,
            "reasons": list(decision.reasons),
            "executables": [
                {
                    "ticker": view.ticker,
                    "venue_track": view.venue_track,
                    "signed_edge": view.signed_edge,
                    "price_t0": next(
                        (
                            asset.quote.mid
                            for asset in signal.assets
                            if asset.ticker == view.ticker and view.executable
                        ),
                        None,
                    ),
                }
                for view in decision.assets
                if view.executable and view.routable
            ],
        }

    def _append_decision(self, signal: AdvisorySignal, decision: AdvisoryDecision) -> None:
        if self.shadow_log_path is None:
            return
        try:
            if self._log_handle is None:
                path = Path(self.shadow_log_path)
                path.parent.mkdir(parents=True, exist_ok=True)
                self._log_handle = path.open("a", encoding="utf-8")
            record = self.shadow_log(signal, decision)
            self._log_handle.write(json.dumps(record, sort_keys=True) + "\n")
            self._log_handle.flush()
        except Exception as exc:
            self.log_errors += 1  # the soak keeps running; the gap is visible
            self._note_error(f"shadow log write failed: {exc}")

    def close(self) -> None:
        """Flush and close the shadow log (call from the shutdown path)."""

        with contextlib.suppress(Exception):
            if self._log_handle is not None:
                self._log_handle.close()
                self._log_handle = None

    async def start(self) -> bool:
        """Attach the durable pull consumer; False when the broker is away."""

        if self.connection is None:
            self._note_error("no connection")
            return False
        config = _consumer_config(self.max_deliver, self.ack_wait_s)
        try:
            subscription = await self.connection.jetstream().pull_subscribe(
                INTEL_SHOCK_FILTER, durable=self.durable, config=config
            )
        except Exception as exc:  # nats-py raises bare Exception subclasses
            self._note_error(f"pull_subscribe failed: {exc}")
            return False
        self.subscription = subscription
        self.subscribed = True
        if self.consumer.watchdog is not None:
            self.consumer.watchdog.set_connected(True, now_ns=clock_ns())
        return True

    async def poll_once(self, *, now_ns: int | None = None) -> list[HandleResult]:
        """Fetch, decode and account one bounded batch; errors degrade."""

        now = now_ns if now_ns is not None else clock_ns()
        if not self.subscribed or self.subscription is None:
            if self.consumer.watchdog is not None:
                self.consumer.watchdog.set_connected(False, now_ns=now)
            return []
        try:
            messages = await self.subscription.fetch(batch=self.batch, timeout=5.0)
        except _fetch_timeout_types():
            # An empty poll is the NORMAL state of a quiet feed, not an
            # outage: no watchdog degradation, no error accounting.
            return []
        except Exception as exc:
            self._note_error(f"fetch failed: {exc}")
            # Mark the durable attachment dead so run_forever() enters its
            # reconnect/backoff path instead of polling a broken subscription
            # forever. Do not close the shared NATS connection here.
            self.subscribed = False
            self.subscription = None
            if self.consumer.watchdog is not None:
                self.consumer.watchdog.set_connected(False, now_ns=now)
            return []
        results: list[HandleResult] = []
        for message in messages:
            try:
                result = self.consumer.handle_payload(
                    bytes(message.data),
                    now_ns=now,
                    subject=str(message.subject),
                    on_decision=self._append_decision if self.shadow_log_path else None,
                )
            except Exception as exc:  # a broken callback must never kill the loop
                self._note_error(f"handle_payload raised: {exc}")
                with contextlib.suppress(Exception):
                    await message.term()
                continue
            results.append(result)
            try:
                if result.outcome == "poison":
                    await message.term()  # poison never redelivers
                else:
                    await message.ack()  # decoded AND duplicate: accounted once
            except Exception as exc:
                self._note_error(f"ack/term failed: {exc}")
        return results

    async def stop(self) -> None:
        """Detach, close the shadow log and mark disconnected (degrade)."""

        self.subscribed = False
        self.close()  # flush + close the JSONL decision sink
        if self.consumer.watchdog is not None:
            self.consumer.watchdog.set_connected(False, now_ns=clock_ns())
        with contextlib.suppress(Exception):
            if self.connection is not None:
                await self.connection.close()

    def _note_error(self, message: str) -> None:
        self.last_error = message
        LOGGER.warning("intel_bridge_broker_error", extra={"detail": message})


async def run_forever(
    runner: IntelShadowRunner,
    *,
    poll_pause_s: float = 5.0,
    reconnect_backoff_s: float = 5.0,
    max_backoff_s: float = 60.0,
) -> None:
    """Soak loop: attach, poll, and reconnect with capped backoff.

    Every broker failure degrades the watchdog and retries; the loop only
    exits when the process is asked to stop (SIGINT/SIGTERM handled by
    :func:`main`).  Timeout-empty polls are free (no backoff, no alert).
    """

    backoff = reconnect_backoff_s
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, ValueError):
            loop.add_signal_handler(sig, stop.set)

    try:
        while not stop.is_set():
            if not runner.subscribed:
                if await runner.start():
                    backoff = reconnect_backoff_s  # attached: reset
                else:
                    await asyncio.wait_for(stop.wait(), timeout=backoff)
                    backoff = min(backoff * 2, max_backoff_s)
                    continue
            await runner.poll_once()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=poll_pause_s)
    finally:
        await runner.stop()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="core.events.intel_shadow_runner",
        description="Shadow consumer for intel.shock.* (Stage 1: log only)",
    )
    parser.add_argument("--nats-url", default="nats://127.0.0.1:4222")
    parser.add_argument(
        "--shadow-log",
        default="logs/intel_shadow/decisions.jsonl",
        help="append-only JSONL decision log (offline markout input)",
    )
    parser.add_argument("--pause", type=float, default=5.0, help="seconds between polls")
    parser.add_argument("--backoff", type=float, default=5.0, help="initial reconnect backoff")
    parser.add_argument("--max-backoff", type=float, default=60.0)
    parser.add_argument("--durable", default="trading")
    return parser


async def _run(args: argparse.Namespace) -> int:
    from core.config.settings import NATSSettings
    from core.events.client import EventBusClient

    settings = NATSSettings(url=args.nats_url)
    client = EventBusClient(settings)
    try:
        await client.connect()
        connection = client._nc
    except Exception as exc:
        LOGGER.error("intel_bridge_connect_failed", extra={"detail": str(exc)})
        return 2  # EXIT_CONFIG-like: no broker, nothing to soak
    consumer = IntelSignalConsumer(watchdog=BridgeWatchdog())
    runner = IntelShadowRunner(
        connection=connection,
        consumer=consumer,
        durable=args.durable,
        shadow_log_path=args.shadow_log,
        quote_synthetic=True,  # no production quote feed during the soak
    )
    LOGGER.info(
        "intel_bridge_soak_start", extra={"shadow_log": str(args.shadow_log), "nats": args.nats_url}
    )
    await run_forever(
        runner,
        poll_pause_s=args.pause,
        reconnect_backoff_s=args.backoff,
        max_backoff_s=args.max_backoff,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
