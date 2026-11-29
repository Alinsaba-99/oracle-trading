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

import contextlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from core.events.intel_bridge import (
    INTEL_SHOCK_FILTER,
    AdvisoryDecision,
    AdvisorySignal,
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
        try:
            subscription = await self.connection.jetstream().pull_subscribe(
                INTEL_SHOCK_FILTER,
                durable=self.durable,
                config={"max_deliver": self.max_deliver, "ack_wait": self.ack_wait_s},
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
        except Exception as exc:
            self._note_error(f"fetch failed: {exc}")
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
        """Detach and mark disconnected; the watchdog degrades neutral."""

        self.subscribed = False
        if self.consumer.watchdog is not None:
            self.consumer.watchdog.set_connected(False, now_ns=clock_ns())
        with contextlib.suppress(Exception):
            if self.connection is not None:
                await self.connection.close()

    def _note_error(self, message: str) -> None:
        self.last_error = message
        LOGGER.warning("intel_bridge_broker_error", extra={"detail": message})
