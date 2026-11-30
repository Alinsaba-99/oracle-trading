"""Intel shadow bridge (BL-746/747/750): consume ``intel.shock.*`` safely.

One-way contract (frozen in ``oracle-intel/docs/BRIDGE-TO-TRADING.md``):

* this consumer only READS ``intel.shock.*``; it never publishes into any
  ``INTEL_*`` stream (feedback travels as ``IntelSignalOutcomeEvent`` on
  ``oracle.intel.outcome.v1``, see :mod:`core.events.intel_markout`);
* ``AdvisorySignal`` is a frozen, read-only representation of an upstream shock;
* Stage 1 of the promotion ladder only: zero orders, zero position
  mutation, zero imports of ``PropGovernor`` / ``RiskManager`` /
  ``forecast_scaling``.  The only output that will ever reach a risk path
  later is ``advisory_multiplier``, and it is pinned to ``1.0`` (neutral)
  in shadow and in every degraded state (fail-closed, BL-750).

Producer fan-out note: the broker dedups ``Nats-Msg-Id`` stream-wide, so the
producer sends one byte-identical copy per asset with per-asset message ids
``{signal_id}:{ticker}``.  The consumer therefore dedups on ``signal_id``
(bounded LRU + TTL) BEFORE gating and logging, so a multi-asset signal
produces exactly one decision and one outcome event.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, TypedDict

from pydantic import BaseModel, Field, ValidationError, field_validator

LOGGER = logging.getLogger(__name__)

#: Subject filter the consumer is allowed to read.  Anything else is out of
#: contract for this module (one-way bridge, BL-746).
INTEL_SHOCK_FILTER = "intel.shock.*"

#: The only schema_version this consumer accepts; anything else is poison.
SUPPORTED_SCHEMA_VERSION = "v1"

#: ``QuoteSnapshot.executable`` is derived from this bound on the producer;
#: the consumer re-checks ``staleness_sec`` independently (defence in depth).
MAX_EXECUTABLE_STALENESS_SEC = 60.0

#: Venue tracks the consumption policy routes.  ``PREDICTION_MKT`` markets
#: are never sized on the equity/props book (bridge edge contract).
ROUTABLE_VENUE_TRACKS = frozenset({"PROP_CME", "DIRECT_EQUITY_ETF", "CRYPTO_PERP"})
IGNORED_VENUE_TRACKS = frozenset({"PREDICTION_MKT"})

#: Pre-registered confidence cap by verify_state (BL-747).  CORROBORATED
#: evidence keeps a conservative ceiling until it passes the statistical
#: promotion (IC + residual IC + DSR/PBO); institutional primary runs at the
#: full weight *of the advisory lane*, which in shadow is still no action.
CONFIDENCE_CAP_BY_VERIFY_STATE: dict[str, float] = {
    "INSTITUTIONAL_CONFIRMED": 1.0,
    "CORROBORATED": 0.5,
}

_SIGNAL_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_CLUSTER_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_VENUE_TRACK_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,31}$")
_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,15}$")


class AdvisoryQuote(BaseModel, frozen=True):
    """Frozen mirror of ``intel_contracts.QuoteSnapshot`` (bridge doc shape).

    Mirrors the producer's optional-fields semantics exactly: a CLOSED or
    halted session legitimately carries ``bid/ask/mid/spread_bps/staleness_sec
    = None`` (no book).  Field presence is the contract; *interpretation*
    (executable, fresh, routable) is the gate's job, never the decoder's.
    """

    ticker: str
    venue_track: str
    session_state: str
    #: None on a CLOSED producer quote: a shut session has no quote instant.
    quote_ts_ns: int | None = None
    bid: float | None = None
    ask: float | None = None
    mid: float | None = None
    spread_bps: float | None = None
    staleness_sec: float | None = None
    return_since_event_z: float | None = None
    executable: bool

    @field_validator("ticker")
    @classmethod
    def _ticker_shape(cls, value: str) -> str:
        if not _TICKER_RE.match(value):
            raise ValueError(f"ticker shape invalid: {value!r}")
        return value

    @field_validator("venue_track")
    @classmethod
    def _venue_shape(cls, value: str) -> str:
        if not _VENUE_TRACK_RE.match(value):
            raise ValueError(f"venue_track shape invalid: {value!r}")
        return value

    @field_validator("session_state")
    @classmethod
    def _known_session(cls, value: str) -> str:
        # Mirrors intel_contracts.vocab.SESSION_STATES exactly: a session the
        # producer can emit but we reject here is a silent drop of live flow.
        if value not in {"RTH", "PRE", "POST", "OVERNIGHT_FUTURES", "CRYPTO_24_7", "CLOSED"}:
            raise ValueError(f"unknown session_state: {value!r}")
        return value

    @field_validator("bid", "ask", "mid")
    @classmethod
    def _finite_prices(cls, value: float | None) -> float | None:
        if value is not None and (value != value or value in (float("inf"), float("-inf"))):
            raise ValueError("prices must be finite when present")
        return value


class AdvisoryAsset(BaseModel, frozen=True):
    """One impacted asset with its per-asset graph edge (never a scalar)."""

    ticker: str
    venue_track: str
    hop: int = Field(ge=0, le=2)
    expected_sign: int
    edge_weight: float = Field(gt=0.0)
    quote: AdvisoryQuote

    @field_validator("expected_sign")
    @classmethod
    def _sign(cls, value: int) -> int:
        if value not in (-1, 0, 1):
            raise ValueError("expected_sign must be -1, 0 or 1")
        return value

    @field_validator("venue_track")
    @classmethod
    def _venue_matches_quote(cls, value: str, info: Any) -> str:
        quote = info.data.get("quote")
        if isinstance(quote, AdvisoryQuote) and quote.venue_track != value:
            raise ValueError("asset.venue_track must match quote.venue_track")
        return value

    @field_validator("ticker")
    @classmethod
    def _ticker_matches_quote(cls, value: str, info: Any) -> str:
        quote = info.data.get("quote")
        if isinstance(quote, AdvisoryQuote) and quote.ticker != value:
            raise ValueError("asset.ticker must match quote.ticker")
        return value


class AdvisorySignal(BaseModel, frozen=True):
    """Frozen consumer-side mirror of the producer ``ShockSignal``.

    Field set is a public interface frozen by ``BRIDGE-TO-TRADING.md``; the
    unit tests assert it exactly (tripwire), so a producer-side rename fails
    the build here instead of silently decoding ``None``.
    """

    schema_version: str
    signal_id: str
    cluster_id: str
    ts_event_ns: int | None = None
    ts_ingest_ns: int
    ts_triaged_ns: int
    ts_published_ns: int
    lane: str
    vertical: str
    event_type: str
    verify_state: str
    verify_score: float
    source_credibility: float
    novelty_score: float
    direction: float
    half_life_sec: int
    expires_at_ns: int
    assets: list[AdvisoryAsset]
    analog_summary: dict[str, float] | None = None

    @field_validator("signal_id")
    @classmethod
    def _signal_id_shape(cls, value: str) -> str:
        if not _SIGNAL_ID_RE.match(value):
            raise ValueError(f"signal_id is not a uuidv7 string: {value!r}")
        return value

    @field_validator("cluster_id")
    @classmethod
    def _cluster_id_shape(cls, value: str) -> str:
        if not _CLUSTER_ID_RE.match(value):
            raise ValueError(f"cluster_id is not 32 lowercase hex: {value!r}")
        return value

    @field_validator("schema_version")
    @classmethod
    def _supported_schema(cls, value: str) -> str:
        if value != SUPPORTED_SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version: {value!r}")
        return value

    @field_validator("verify_state")
    @classmethod
    def _known_verify_state(cls, value: str) -> str:
        # REJECTED_FAKE is not emittable on the producer; a payload carrying
        # it here is out of contract and rejected by the validator.
        if value not in CONFIDENCE_CAP_BY_VERIFY_STATE and value != "UNVERIFIED_RUMOR":
            raise ValueError(f"verify_state not emittable: {value!r}")
        return value

    @field_validator("verify_score")
    @classmethod
    def _score_band(cls, value: float, info: Any) -> float:
        bands = {
            "INSTITUTIONAL_CONFIRMED": (80.0, 100.0),
            "CORROBORATED": (60.0, 79.9),
            "UNVERIFIED_RUMOR": (0.0, 59.9),
        }
        state = info.data.get("verify_state")
        if isinstance(state, str):
            low, high = bands[state]
            if not low <= value <= high:
                raise ValueError(f"verify_score {value} outside {state} band [{low}, {high}]")
        return value

    @field_validator("source_credibility", "novelty_score")
    @classmethod
    def _ratio(cls, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise ValueError("ratios must be within [0, 1]")
        return value

    @field_validator("direction")
    @classmethod
    def _signed_unit(cls, value: float) -> float:
        if not -1.0 <= value <= 1.0:
            raise ValueError("direction must be within [-1, 1]")
        return value

    @field_validator("half_life_sec")
    @classmethod
    def _half_life(cls, value: int) -> int:
        if not 60 <= value <= 30 * 24 * 3600:
            raise ValueError("half_life_sec outside 60 s .. 30 d")
        return value

    @field_validator("assets")
    @classmethod
    def _assets_bounded(cls, value: list[AdvisoryAsset]) -> list[AdvisoryAsset]:
        if not 1 <= len(value) <= 64:  # producer contract MAX_ASSETS = 64
            raise ValueError("assets must hold 1..64 entries")
        return value

    @field_validator("ts_triaged_ns", "ts_published_ns")
    @classmethod
    def _order(cls, value: int, info: Any) -> int:
        ingest = info.data.get("ts_ingest_ns")
        if isinstance(ingest, int) and ingest > value:
            raise ValueError("timestamps must satisfy ingest <= triaged <= published")
        return value

    def is_expired_at(self, now_ns: int) -> bool:
        """True when ``now_ns`` has reached this signal's expiry instant.

        The gate must evaluate expiry against the *evaluation* instant it was
        handed (replayable), never against decode-time wall clock.
        """

        return now_ns >= self.expires_at_ns


# ─────────────────────────────────────────────────────────────────────
# signal_id dedup (producer fan-out delivers N byte-identical copies)
# ─────────────────────────────────────────────────────────────────────


class SignalDedup:
    """Bounded LRU + TTL dedup on ``signal_id``.

    The producer fan-out publishes one copy per asset with identical
    payloads; the broker only suppresses repeats of the same
    ``(subject, msg_id)``, so the consumer sees N copies on distinct
    subjects.  Exactly-once *decisioning* is therefore a consumer duty,
    applied before gating and before any outcome event is produced.
    """

    def __init__(self, *, capacity: int = 4096, ttl_ns: int = 24 * 3600 * 1_000_000_000) -> None:
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        if ttl_ns <= 0:
            raise ValueError("ttl_ns must be positive")
        self._capacity = capacity
        self._ttl_ns = ttl_ns
        self._seen: OrderedDict[str, int] = OrderedDict()

    def first_contact(self, signal_id: str, *, now_ns: int) -> bool:
        """Return True once per ``signal_id``; False for every later copy."""

        self._evict(now_ns)
        if signal_id in self._seen:
            self._seen.move_to_end(signal_id)
            return False
        self._seen[signal_id] = now_ns
        while len(self._seen) > self._capacity:
            self._seen.popitem(last=False)
        return True

    def _evict(self, now_ns: int) -> None:
        horizon = now_ns - self._ttl_ns
        while self._seen:
            oldest_id, oldest_ns = next(iter(self._seen.items()))
            if oldest_ns >= horizon:
                break
            self._seen.pop(oldest_id, None)

    def __len__(self) -> int:
        return len(self._seen)


# ─────────────────────────────────────────────────────────────────────
# BL-747: confluence & hygiene gate (pure, deterministic)
# ─────────────────────────────────────────────────────────────────────


class AdvisoryAction(StrEnum):
    ACCEPTED_ENTRY = "ACCEPTED_ENTRY"  # advisory entry-eligible (shadow: log only)
    TREATED_AS_UPDATE = "TREATED_AS_UPDATE"  # novelty 0: never a new entry
    DEFERRED_QUOTE = "DEFERRED_QUOTE"  # quote hygiene: wait for an executable quote
    REJECTED_EXPIRED = "REJECTED_EXPIRED"  # past expires_at_ns
    IGNORED_DOMAIN = "IGNORED_DOMAIN"  # asset domains this book never sizes


@dataclass(frozen=True, slots=True)
class AdvisoryAssetView:
    """Per-asset consumption view: the ONLY sign/weight channel we use."""

    ticker: str
    venue_track: str
    routable: bool
    executable: bool
    signed_edge: float  # expected_sign * edge_weight; direction is never used
    reason: str = ""


@dataclass(frozen=True, slots=True)
class AdvisoryDecision:
    """Outcome of the consumption gate for one (deduplicated) signal."""

    action: AdvisoryAction
    reasons: tuple[str, ...]
    confidence: float  # post-cap confidence the risk path would see
    advisory_multiplier: float  # always 1.0 in shadow / degraded (BL-750)
    assets: tuple[AdvisoryAssetView, ...]
    signal_id: str
    cluster_id: str
    event_type: str
    verify_state: str
    now_ns: int


class _DecisionFields(TypedDict):
    confidence: float
    advisory_multiplier: float
    signal_id: str
    cluster_id: str
    event_type: str
    verify_state: str
    now_ns: int


class IntelAdvisoryGate:
    """Deterministic hygiene + confluence gate (BL-747).

    Evaluation order matters and is pre-registered: expiry first (a dead
    signal is never revived by a fresh quote), then quote hygiene
    (defer, not reject -- the session may open), then the update rule
    (novelty 0 is never a new entry), then domain routing, then the
    per-asset view with the verify_state confidence cap.
    """

    def __init__(
        self,
        *,
        max_staleness_sec: float = MAX_EXECUTABLE_STALENESS_SEC,
        confidence_caps: dict[str, float] | None = None,
    ) -> None:
        self._max_staleness_sec = max_staleness_sec
        self._caps = dict(confidence_caps or CONFIDENCE_CAP_BY_VERIFY_STATE)

    def evaluate(self, signal: AdvisorySignal, *, now_ns: int) -> AdvisoryDecision:
        reasons: list[str] = []
        common: _DecisionFields = {
            "confidence": self._capped_confidence(signal),
            "advisory_multiplier": 1.0,  # shadow: always neutral
            "signal_id": signal.signal_id,
            "cluster_id": signal.cluster_id,
            "event_type": signal.event_type,
            "verify_state": signal.verify_state,
            "now_ns": now_ns,
        }

        expires_at_ns = signal.ts_published_ns + signal.half_life_sec * 1_000_000_000
        if now_ns >= expires_at_ns:
            reasons.append("now_ns >= expires_at_ns")
            return AdvisoryDecision(
                action=AdvisoryAction.REJECTED_EXPIRED, reasons=tuple(reasons), assets=(), **common
            )

        # Per-asset quote hygiene: a basket of ES/CL (overnight futures) and
        # XLE/TLT (closed equity session) is REALITY, not a defect.  Assets
        # with a live book stay consumable; the signal defers only when NO
        # tradable asset remains.  Untestable assets are named in reasons
        # and marked non-executable in their views.
        stale_assets = [
            asset.ticker
            for asset in signal.assets
            if asset.quote.staleness_sec is None
            or asset.quote.staleness_sec > self._max_staleness_sec
        ]
        closed_assets = [
            asset.ticker
            for asset in signal.assets
            if asset.quote.session_state == "CLOSED" or not asset.quote.executable
        ]
        untestable = set(stale_assets) | set(closed_assets)
        tradable = [asset for asset in signal.assets if asset.ticker not in untestable]
        if stale_assets:
            reasons.append(
                f"staleness_sec missing or > {self._max_staleness_sec:g}: {sorted(stale_assets)}"
            )
        if closed_assets:
            reasons.append(f"quote not executable/CLOSED: {sorted(closed_assets)}")

        if not tradable:
            # Deferral, not rejection: an open session / fresher quote can
            # still make this signal actionable within its half-life.
            reasons.append("no tradable asset remains")
            return AdvisoryDecision(
                action=AdvisoryAction.DEFERRED_QUOTE,
                reasons=tuple(reasons),
                assets=self._asset_views(signal),
                **common,
            )
        if untestable:
            reasons.append(
                "per-asset hygiene: consuming "
                f"{sorted(asset.ticker for asset in tradable)}, "
                f"deferring {sorted(untestable)}"
            )

        if signal.novelty_score == 0.0:
            return AdvisoryDecision(
                action=AdvisoryAction.TREATED_AS_UPDATE,
                reasons=("novelty_score == 0.0 -> update, never a new entry",),
                assets=self._asset_views(signal),
                **common,
            )

        routable_tradable = [
            asset for asset in tradable if asset.venue_track in ROUTABLE_VENUE_TRACKS
        ]
        if not routable_tradable:
            return AdvisoryDecision(
                action=AdvisoryAction.IGNORED_DOMAIN,
                reasons=("no tradable asset on a routable venue_track for this book",),
                assets=self._asset_views(signal),
                **common,
            )
        return AdvisoryDecision(
            action=AdvisoryAction.ACCEPTED_ENTRY,
            reasons=(*reasons, f"{signal.verify_state} at {signal.verify_score:g}"),
            assets=self._asset_views(signal),
            **common,
        )

    def _capped_confidence(self, signal: AdvisorySignal) -> float:
        cap = self._caps.get(signal.verify_state, 0.0)
        return round(min(signal.source_credibility, cap), 6)

    def _asset_views(self, signal: AdvisorySignal) -> tuple[AdvisoryAssetView, ...]:
        views = []
        for asset in signal.assets:
            routable = asset.venue_track in ROUTABLE_VENUE_TRACKS
            executable = asset.quote.executable and asset.quote.session_state != "CLOSED"
            views.append(
                AdvisoryAssetView(
                    ticker=asset.ticker,
                    venue_track=asset.venue_track,
                    routable=routable,
                    executable=executable,
                    # The basket aggregate `direction` is deliberately NOT
                    # read here: per-asset graph edges only (bridge doc).
                    signed_edge=round(asset.expected_sign * asset.edge_weight, 6),
                    reason="" if routable else f"venue_track {asset.venue_track} not sized",
                )
            )
        return tuple(views)


# ─────────────────────────────────────────────────────────────────────
# BL-750: fail-closed watchdog
# ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class BridgeHealth:
    degraded: bool
    reasons: tuple[str, ...]
    advisory_multiplier: float  # 1.0 always in shadow; pinned neutral when degraded


class BridgeWatchdog:
    """Fail-closed watchdog for the intel bridge (BL-750).

    Any of these conditions degrades the bridge to neutral (advisory
    multiplier pinned to 1.0, no advisory influence on the engine):

    * NATS disconnected (``set_connected(False)``);
    * feed stale (no decoded signal within ``stale_after_ns``);
    * decode errors / unsupported ``schema_version`` (poison path).

    The watchdog never blocks the caller: ``health()`` is a pure read, and
    the alert callback is invoked at most once per *transition* into a
    degraded reason set (no alert storm).
    """

    def __init__(
        self,
        *,
        stale_after_ns: int = 6 * 3600 * 1_000_000_000,
        on_alert: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self._stale_after_ns = stale_after_ns
        self._connected = False
        self._last_signal_ns: int | None = None
        self._last_reasons: tuple[str, ...] = ("bridge not started",)
        self._on_alert = on_alert

    def set_connected(self, connected: bool, *, now_ns: int) -> None:
        self._connected = bool(connected)
        if not connected:
            self._observe(("nats disconnected",), now_ns=now_ns)
        else:
            self._observe((), now_ns=now_ns)

    def on_signal(self, *, now_ns: int) -> None:
        self._last_signal_ns = now_ns
        self._observe((), now_ns=now_ns)

    def on_poison(self, reason: str, *, now_ns: int) -> None:
        self._observe((f"poison: {reason}",), now_ns=now_ns)

    def health(self, *, now_ns: int) -> BridgeHealth:
        reasons: list[str] = []
        if not self._connected:
            reasons.append("nats disconnected")
        if self._last_signal_ns is None:
            reasons.append("no signal ever decoded")
        elif now_ns - self._last_signal_ns > self._stale_after_ns:
            reasons.append(f"feed stale for {(now_ns - self._last_signal_ns) / 1e9:.0f}s")
        return BridgeHealth(
            degraded=bool(reasons),
            reasons=tuple(reasons),
            # Fail-closed neutral: shadow never moves this away from 1.0.
            advisory_multiplier=1.0,
        )

    def _observe(self, reasons: tuple[str, ...], *, now_ns: int) -> None:
        previous = self._last_reasons
        self._last_reasons = reasons or ("healthy",)
        if reasons and reasons != previous and self._on_alert is not None:
            health = self.health(now_ns=now_ns)
            self._on_alert(
                "intel_bridge_degraded",
                {
                    "reasons": list(health.reasons),
                    "advisory_multiplier": health.advisory_multiplier,
                },
            )


# ─────────────────────────────────────────────────────────────────────
# BL-746: the consumer itself (shadow-only)
# ─────────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class ConsumerStats:
    decoded: int = 0
    duplicates: int = 0
    accepted_entries: int = 0
    updates: int = 0
    deferred: int = 0
    rejected_expired: int = 0
    ignored_domains: int = 0
    poison: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "decoded": self.decoded,
            "duplicates": self.duplicates,
            "accepted_entries": self.accepted_entries,
            "updates": self.updates,
            "deferred": self.deferred,
            "rejected_expired": self.rejected_expired,
            "ignored_domains": self.ignored_domains,
            "poison": self.poison,
        }


@dataclass(frozen=True, slots=True)
class HandleResult:
    """What happened to one NATS message (per message, pre-dedup)."""

    outcome: str  # decoded | duplicate | poison
    decision: AdvisoryDecision | None = None
    detail: str = ""


@dataclass
class IntelSignalConsumer:
    """Shadow consumer for ``intel.shock.*`` (BL-746).

    Read-only by construction: this class holds no publisher, no OMS, no
    order gateway, and exposes nothing but decisions, stats, a bounded
    poison ring (the consumer-side DLQ: publishing into ``INTEL_DLQ`` would
    break the one-way contract) and callbacks for the outcome/eval path.
    """

    gate: IntelAdvisoryGate = field(default_factory=IntelAdvisoryGate)
    dedup: SignalDedup = field(default_factory=SignalDedup)
    watchdog: BridgeWatchdog | None = None
    poison_capacity: int = 256
    on_decision: Callable[[AdvisorySignal, AdvisoryDecision], None] | None = None
    stats: ConsumerStats = field(default_factory=ConsumerStats)
    poison_ring: deque[dict[str, Any]] = field(default_factory=deque)

    # -- poison = consumer-side DLQ ------------------------------------
    def _poison(self, payload: bytes, reason: str, *, now_ns: int) -> HandleResult:
        self.stats.poison += 1
        self.poison_ring.append({"reason": reason, "payload_head": payload[:512], "now_ns": now_ns})
        while len(self.poison_ring) > self.poison_capacity:
            self.poison_ring.popleft()
        if self.watchdog is not None:
            self.watchdog.on_poison(reason, now_ns=now_ns)
        LOGGER.warning("intel_bridge_poison", extra={"reason": reason})
        return HandleResult(outcome="poison", detail=reason)

    def handle_payload(
        self,
        payload: bytes,
        *,
        now_ns: int,
        subject: str = "",
        on_decision: Callable[[AdvisorySignal, AdvisoryDecision], None] | None = None,
    ) -> HandleResult:
        """Decode, dedup, gate and log one ``intel.shock.*`` message.

        ``subject`` is kept in the signature (and logged on poison) because
        the per-asset fan-out subject is operationally meaningful when a
        human reads the poison ring; decoding itself never trusts it.
        ``on_decision`` is an extra per-call sink (e.g. the shadow log) that
        fires ONLY for post-dedup decisions -- duplicates never reach it --
        and is invoked in addition to the instance-level ``self.on_decision``.
        """

        del subject  # advisory context only; see docstring
        try:
            document = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return self._poison(payload, f"malformed json: {exc}", now_ns=now_ns)
        if not isinstance(document, dict):
            return self._poison(payload, "payload is not a json object", now_ns=now_ns)
        schema_version = document.get("schema_version")
        if schema_version != SUPPORTED_SCHEMA_VERSION:
            return self._poison(
                payload, f"unsupported schema_version: {schema_version!r}", now_ns=now_ns
            )
        try:
            signal = AdvisorySignal.model_validate(document)
        except ValidationError as exc:
            return self._poison(
                payload, f"contract violation: {exc.error_count()} errors", now_ns=now_ns
            )

        if not self.dedup.first_contact(signal.signal_id, now_ns=now_ns):
            self.stats.duplicates += 1
            return HandleResult(outcome="duplicate", detail=signal.signal_id)
        self.stats.decoded += 1
        if self.watchdog is not None:
            self.watchdog.on_signal(now_ns=now_ns)

        decision = self.gate.evaluate(signal, now_ns=now_ns)
        self._account(decision.action)
        LOGGER.info(
            "intel_advisory_decision",
            extra={
                "signal_id": signal.signal_id,
                "action": decision.action.value,
                "verify_state": signal.verify_state,
                "confidence": decision.confidence,
                "reasons": list(decision.reasons),
            },
        )
        if on_decision is not None:
            on_decision(signal, decision)
        if self.on_decision is not None:
            self.on_decision(signal, decision)
        return HandleResult(outcome="decoded", decision=decision)

    def _account(self, action: AdvisoryAction) -> None:
        if action is AdvisoryAction.ACCEPTED_ENTRY:
            self.stats.accepted_entries += 1
        elif action is AdvisoryAction.TREATED_AS_UPDATE:
            self.stats.updates += 1
        elif action is AdvisoryAction.DEFERRED_QUOTE:
            self.stats.deferred += 1
        elif action is AdvisoryAction.REJECTED_EXPIRED:
            self.stats.rejected_expired += 1
        else:
            self.stats.ignored_domains += 1


def clock_ns() -> int:
    """Real wall-clock in nanoseconds (the only time source of the bridge)."""

    return time.time_ns()
