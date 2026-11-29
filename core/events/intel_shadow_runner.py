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
   one-way contract).

The runner NEVER publishes into any ``INTEL_*`` subject.  Outcome events
go to ``oracle.intel.outcome.v1`` through the ordinary EventBusClient.
Every broker error degrades the watchdog; it never raises into the caller.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

from core.events.intel_bridge import INTEL_SHOCK_FILTER, HandleResult, IntelSignalConsumer, clock_ns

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
    subscribed: bool = False
    last_error: str | None = None
    subscription: Any = field(default=None, init=False, repr=False)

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
                    bytes(message.data), now_ns=now, subject=str(message.subject)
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
