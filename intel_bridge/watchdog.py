"""Local health for the Intel observer; health cannot influence execution."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from intel_contracts.vocab import NS_PER_SEC

from .contracts import NEUTRAL_MULTIPLIER

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BridgeHealth:
    degraded: bool
    reasons: tuple[str, ...]
    advisory_multiplier: float = field(default=NEUTRAL_MULTIPLIER, init=False)


class BridgeWatchdog:
    """Track durable valid feed activity and failures, alerting on transitions."""

    def __init__(
        self,
        *,
        stale_after_ns: int = 6 * 3600 * NS_PER_SEC,
        on_alert: Callable[[BridgeHealth], None] | None = None,
    ) -> None:
        if stale_after_ns <= 0:
            raise ValueError("stale_after_ns must be positive")
        self._stale_after_ns = stale_after_ns
        self._on_alert = on_alert
        self._connected = False
        self._last_signal_ns: int | None = None
        self._last_reasons: tuple[str, ...] = ()
        self._poison = False
        self._database_failed = False

    def health(self, *, now_ns: int) -> BridgeHealth:
        reasons: list[str] = []
        if not self._connected:
            reasons.append("nats_disconnected")
        if self._last_signal_ns is None:
            reasons.append("no_durable_signal")
        elif now_ns - self._last_signal_ns >= self._stale_after_ns:
            reasons.append("feed_stale")
        if self._poison:
            reasons.append("poison_delivery")
        if self._database_failed:
            reasons.append("database_unavailable")
        return BridgeHealth(bool(reasons), tuple(reasons))

    def tick(self, *, now_ns: int) -> None:
        """Observe changing state even when the pull returns no deliveries."""
        health = self.health(now_ns=now_ns)
        if health.reasons == self._last_reasons:
            return
        self._last_reasons = health.reasons
        if not health.degraded or self._on_alert is None:
            return
        try:
            self._on_alert(health)
        except Exception:
            LOGGER.warning("intel_watchdog_alert_failed")

    def set_connected(self, connected: bool, *, now_ns: int) -> None:
        self._connected = connected
        self.tick(now_ns=now_ns)

    def on_signal(self, *, ts_received_ns: int, now_ns: int) -> None:
        self._last_signal_ns = max(ts_received_ns, self._last_signal_ns or 0)
        self._poison = False
        self._database_failed = False
        self.tick(now_ns=now_ns)

    def on_poison(self, *, now_ns: int) -> None:
        self._poison = True
        self._database_failed = False  # Quarantine committed, so storage is back.
        self.tick(now_ns=now_ns)

    def on_database_failure(self, *, now_ns: int) -> None:
        self._database_failed = True
        self.tick(now_ns=now_ns)

    def on_database_recovery(self, *, now_ns: int) -> None:
        """An idempotent write can show storage is back without refreshing the feed."""
        self._database_failed = False
        self.tick(now_ns=now_ns)
