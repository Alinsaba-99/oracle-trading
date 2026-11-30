"""Passive JetStream pull observer; only committed dispositions can settle a message."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import signal
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from math import inf
from time import time_ns as clock_ns
from typing import Protocol

from intel_contracts import SIGNALS_STREAM, ContractError, validate_subject
from nats.aio.client import Client as NatsClient
from nats.errors import TimeoutError as NatsTimeoutError
from nats.js.api import AckPolicy, ConsumerConfig, ConsumerInfo, DeliverPolicy
from nats.js.errors import FetchTimeoutError

from core.config.storage import PostgresDsn, find_dsn

from .contracts import INTEL_SHOCK_FILTER, ReceivedSignal
from .gate import AdvisoryAction
from .repository import PersistOutcome, PersistResult, PostgresShadowRepository, ShadowRepository
from .watchdog import BridgeHealth, BridgeWatchdog

LOGGER = logging.getLogger(__name__)
_TIMEOUTS = (TimeoutError, NatsTimeoutError, FetchTimeoutError)
_NATS_RECONNECT_ATTEMPTS = 5
_MAX_RETRIES = 5
# The observer is not Oracle's SHADOW trading mode. No flags can bypass this.
_OBSERVATION_MODES = frozenset({"", "research", "replay", "paper"})
_NONCURRENT = frozenset(
    {
        AdvisoryAction.REJECTED_FUTURE_TIMESTAMP,
        AdvisoryAction.REJECTED_INVALID_TIMELINE,
        AdvisoryAction.REJECTED_EXPIRED,
    }
)


class _Message(Protocol):
    @property
    def data(self) -> bytes: ...

    @property
    def subject(self) -> str: ...

    async def ack(self) -> None: ...

    async def term(self) -> None: ...


class _Subscription(Protocol):
    async def fetch(self, *, batch: int, timeout: float) -> Sequence[_Message]: ...

    async def unsubscribe(self) -> None: ...


class _JetStream(Protocol):
    async def consumer_info(self, stream: str, consumer: str) -> ConsumerInfo: ...

    async def pull_subscribe_bind(self, *, stream: str, durable: str) -> _Subscription: ...


class _NatsConnection(Protocol):
    @property
    def is_connected(self) -> bool: ...

    @property
    def is_closed(self) -> bool: ...

    def jetstream(self) -> _JetStream: ...


def _expected_config(config: ConsumerConfig, durable: str) -> bool:
    # These settings mirror oracle-intel's trading ConsumerSpec and ensure_consumers.
    return (
        config.durable_name == durable
        and config.filter_subject == INTEL_SHOCK_FILTER
        and not config.filter_subjects
        and not config.deliver_subject
        and not config.headers_only
        and config.deliver_policy == DeliverPolicy.ALL
        and config.ack_policy == AckPolicy.EXPLICIT
        and config.ack_wait == 60.0
        and not config.backoff  # Broker backoff would override ack_wait.
        and config.max_deliver == 10
        and config.max_ack_pending == 4096
    )


@dataclass(slots=True)
class IntelShadowRunner:
    connection: _NatsConnection
    repository: ShadowRepository
    watchdog: BridgeWatchdog = field(default_factory=BridgeWatchdog)
    clock: Callable[[], int] = clock_ns
    durable: str = "trading"
    batch: int = 1
    # Provenance is out-of-band for the legacy producer; default unknown, not real.
    quote_synthetic: bool | None = None
    outcomes: Counter[PersistOutcome] = field(default_factory=Counter, init=False)
    database_failures: int = field(default=0, init=False)
    last_error: str | None = field(default=None, init=False)
    _subscription: _Subscription | None = field(default=None, init=False, repr=False)

    @property
    def subscribed(self) -> bool:
        return self._subscription is not None

    async def start(self) -> bool:
        if not self.connection.is_connected:
            self._note_error("nats_disconnected")
            await self.stop()
            return False
        if not self.subscribed:
            try:
                jetstream = self.connection.jetstream()
                info = await jetstream.consumer_info(SIGNALS_STREAM, self.durable)
                if not _expected_config(info.config, self.durable):
                    self._note_error("unexpected_intel_pull_consumer_config")
                    return False
                # Bind only: Intel owns stream/consumer creation and configuration.
                self._subscription = await jetstream.pull_subscribe_bind(
                    stream=SIGNALS_STREAM, durable=self.durable
                )
            except Exception as exc:
                self._note_error("nats_attach_failed", exc)
                return False
        self.watchdog.set_connected(True, now_ns=self.clock())
        return True

    async def poll_once(self) -> list[PersistResult]:
        subscription = self._subscription
        if subscription is None or not self.connection.is_connected:
            await self.stop()
            return []
        try:
            messages = await subscription.fetch(batch=self.batch, timeout=5.0)
        except _TIMEOUTS:
            if not self.connection.is_connected:
                await self.stop()
            else:
                self.watchdog.tick(now_ns=self.clock())
            return []
        except Exception as exc:
            self._note_error("nats_fetch_failed", exc)
            await self.stop()
            return []

        # A fetch exposes the entire batch at once. Sample each delivery as soon
        # as it is visible, rather than adding earlier deliveries' DB wait to it.
        deliveries = [(message, self.clock()) for message in messages]
        results: list[PersistResult] = []
        for message, ts_received_ns in deliveries:
            try:
                result = await self._persist(message, ts_received_ns=ts_received_ns)
            except Exception as exc:
                self.database_failures += 1
                self._note_error("intel_persist_failed", exc)
                self.watchdog.on_database_failure(now_ns=self.clock())
                # Neither this message nor the unprocessed tail is ACKed/TERMed.
                # Let JetStream redeliver according to its durable policy.
                break
            results.append(result)
            self.outcomes[result.outcome] += 1
            self._observe(result, ts_received_ns=ts_received_ns)
            try:
                if result.terminate:
                    await message.term()
                else:
                    await message.ack()
            except Exception as exc:
                self._note_error("nats_settlement_failed", exc)
                await self.stop()
                break
        if not deliveries:
            self.watchdog.tick(now_ns=self.clock())
        return results

    async def _persist(self, message: _Message, *, ts_received_ns: int) -> PersistResult:
        payload = message.data
        subject = message.subject
        try:
            tail = subject.removeprefix("intel.shock.")
            if tail == subject or "." in tail:
                raise ContractError("invalid_shock_delivery_subject")
            try:
                validate_subject(subject)
            except ContractError as exc:
                raise ContractError("invalid_shock_delivery_subject") from exc
            received = ReceivedSignal.decode(
                payload, ts_received_ns=ts_received_ns, quote_synthetic=self.quote_synthetic
            )
            if not any(asset.ticker == tail for asset in received.signal.assets):
                raise ContractError("shock_subject_not_in_payload")
        except ContractError as exc:
            # Preserve a useful representation even if test/injected metadata
            # isn't valid PostgreSQL text. Genuine NATS subjects are UTF-8 tokens.
            safe_subject = subject.replace("\x00", r"\x00").encode("utf-8", "backslashreplace")
            return await self.repository.quarantine(
                payload,
                subject=safe_subject.decode("utf-8"),
                ts_received_ns=ts_received_ns,
                reason=str(exc),
            )
        return await self.repository.persist_signal(received, subject=subject, clock_ns=self.clock)

    def _observe(self, result: PersistResult, *, ts_received_ns: int) -> None:
        now_ns = self.clock()
        if result.terminate:
            self.watchdog.on_poison(now_ns=now_ns)
        elif (
            result.outcome is PersistOutcome.DECISION
            and result.decision is not None
            and result.decision.action not in _NONCURRENT
        ):
            self.watchdog.on_signal(ts_received_ns=ts_received_ns, now_ns=now_ns)
        else:
            self.watchdog.on_database_recovery(now_ns=now_ns)

    async def stop(self) -> None:
        """Detach locally; no deletion or reconfiguration of the durable consumer."""
        subscription, self._subscription = self._subscription, None
        self.watchdog.set_connected(False, now_ns=self.clock())
        if subscription is not None:
            with contextlib.suppress(Exception):
                await subscription.unsubscribe()

    def _note_error(self, reason: str, exc: Exception | None = None) -> None:
        self.last_error = reason
        LOGGER.warning(reason, extra={"error_type": type(exc).__name__ if exc else None})


async def run_forever(
    runner: IntelShadowRunner,
    *,
    stop: asyncio.Event,
    retry_min_s: float = 1.0,
    retry_max_s: float = 30.0,
    max_retries: int = _MAX_RETRIES,
) -> None:
    """Run until stopped or the consecutive failure budget is exhausted."""
    if max_retries < 0 or not 0 < retry_min_s <= retry_max_s < inf:
        raise ValueError("Invalid Intel observer retry policy")
    retries = 0
    backoff = retry_min_s
    database_retry_pending = False
    try:
        while not stop.is_set():
            if runner.connection.is_closed:
                raise RuntimeError("Intel observer NATS connection closed")
            failures = runner.database_failures
            if runner.subscribed or await runner.start():
                results = await runner.poll_once()
                if runner.subscribed and failures == runner.database_failures:
                    # A quiet pull is not a fault, but it also cannot prove that
                    # storage recovered while an unacked delivery awaits redelivery.
                    if results or not database_retry_pending:
                        retries = 0
                        backoff = retry_min_s
                        database_retry_pending = False
                    continue
                database_retry_pending |= failures != runner.database_failures
            if stop.is_set():
                break
            if retries >= max_retries:
                raise RuntimeError("Intel observer retry budget exhausted")
            retries += 1
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=backoff)
            backoff = min(backoff * 2, retry_max_s)
    finally:
        await runner.stop()


async def _nats_error(exc: Exception) -> None:
    LOGGER.warning("intel_nats_client_error", extra={"error_type": type(exc).__name__})


def _log_degraded(health: BridgeHealth) -> None:
    LOGGER.warning("intel_observer_degraded: %s", ", ".join(health.reasons))


async def _run(args: argparse.Namespace) -> int:
    if os.environ.get("ORACLE_MODE", "").strip().lower() not in _OBSERVATION_MODES:
        LOGGER.error("intel_observer_refuses_trading_mode")
        return 2
    dsn = find_dsn(PostgresDsn.INTEL_SHADOW)
    nats_url = args.nats_url or os.environ.get("ORACLE_NATS__URL", "").strip()
    if not dsn or not nats_url:
        LOGGER.error("intel_observer_requires_ORACLE_INTEL_SHADOW_DSN_and_NATS_URL")
        return 2

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed_signals: list[signal.Signals] = []
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
                installed_signals.append(sig)
            except (NotImplementedError, RuntimeError):
                pass
        repository = await PostgresShadowRepository.create(dsn)
        try:
            connection = NatsClient()
            try:
                await asyncio.wait_for(
                    connection.connect(
                        nats_url,
                        connect_timeout=3,
                        max_reconnect_attempts=_NATS_RECONNECT_ATTEMPTS,
                        error_cb=_nats_error,
                    ),
                    timeout=5.0,
                )
                await run_forever(
                    IntelShadowRunner(
                        connection,
                        repository,
                        watchdog=BridgeWatchdog(on_alert=_log_degraded),
                        durable=args.durable,
                        quote_synthetic=True if args.synthetic_quotes else None,
                    ),
                    stop=stop,
                )
            finally:
                await connection.close()
        finally:
            await repository.close()
    except Exception as exc:
        LOGGER.error("intel_observer_failed", extra={"error_type": type(exc).__name__})
        return 2
    finally:
        for sig in installed_signals:
            loop.remove_signal_handler(sig)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Passive Intel observer (not a trading mode)")
    parser.add_argument(
        "--nats-url", help="Override ORACLE_NATS__URL (prefer the service environment)"
    )
    parser.add_argument("--durable", default="trading", help="Pre-provisioned Intel pull consumer")
    parser.add_argument(
        "--synthetic-quotes", action="store_true", help="Tag a known synthetic feed"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
