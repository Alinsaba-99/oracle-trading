"""Pure, replayable hygiene and confluence decisions for observation only."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum

from intel_contracts import ImpactedAsset, ShockSignal
from intel_contracts.vocab import MAX_EXECUTABLE_STALENESS_SEC, NS_PER_SEC

from .contracts import NEUTRAL_MULTIPLIER

_ROUTABLE = frozenset({"PROP_CME", "DIRECT_EQUITY_ETF", "CRYPTO_PERP"})
_CONFIDENCE_CAPS = {"INSTITUTIONAL_CONFIRMED": 1.0, "CORROBORATED": 0.5}


class AdvisoryAction(StrEnum):
    ACCEPTED_ENTRY = "ACCEPTED_ENTRY"  # An observation, not an order or authorization.
    TREATED_AS_UPDATE = "TREATED_AS_UPDATE"
    DEFERRED_QUOTE = "DEFERRED_QUOTE"
    REJECTED_EXPIRED = "REJECTED_EXPIRED"
    REJECTED_FUTURE_TIMESTAMP = "REJECTED_FUTURE_TIMESTAMP"
    REJECTED_INVALID_TIMELINE = "REJECTED_INVALID_TIMELINE"
    REJECTED_CONFLUENCE = "REJECTED_CONFLUENCE"
    IGNORED_DOMAIN = "IGNORED_DOMAIN"
    IGNORED_STALE_REVISION = "IGNORED_STALE_REVISION"


class ConfluenceStatus(StrEnum):
    CONFIRMED_PRIMARY = "CONFIRMED_PRIMARY"
    UNVERIFIED_CORROBORATION = "UNVERIFIED_CORROBORATION"
    UNVERIFIED_RUMOR = "UNVERIFIED_RUMOR"
    NOT_EVALUATED = "NOT_EVALUATED"


@dataclass(frozen=True, slots=True)
class AdvisoryAssetView:
    ticker: str
    venue_track: str
    hop: int
    routable: bool
    executable: bool
    signed_edge: float
    reason: str | None


@dataclass(frozen=True, slots=True)
class AdvisoryDecision:
    action: AdvisoryAction
    confluence_status: ConfluenceStatus
    confidence: float
    decision_time_ns: int
    reasons: tuple[str, ...]
    assets: tuple[AdvisoryAssetView, ...] = ()
    advisory_multiplier: float = field(default=NEUTRAL_MULTIPLIER, init=False)


class IntelAdvisoryGate:
    """Classify evidence and time-valid quote hygiene without any execution path."""

    def __init__(self, *, max_staleness_sec: float = MAX_EXECUTABLE_STALENESS_SEC) -> None:
        if not math.isfinite(max_staleness_sec) or not (
            0.0 < max_staleness_sec <= MAX_EXECUTABLE_STALENESS_SEC
        ):
            raise ValueError("max_staleness_sec must be positive and within the wire cap")
        self._max_staleness_sec = max_staleness_sec

    def evaluate(self, signal: ShockSignal, *, decision_time_ns: int) -> AdvisoryDecision:
        confidence = min(signal.source_credibility, _CONFIDENCE_CAPS.get(signal.verify_state, 0.0))
        confluence = self._confluence(signal)
        assets: tuple[AdvisoryAssetView, ...] = ()

        def decision(action: AdvisoryAction, *reasons: str) -> AdvisoryDecision:
            return AdvisoryDecision(
                action, confluence, confidence, decision_time_ns, reasons, assets
            )

        # decode_shock_signal already enforces this. Keep pure evaluation safe
        # when a ShockSignal is constructed by a test or supplied by another caller.
        if not signal.ts_ingest_ns <= signal.ts_triaged_ns <= signal.ts_published_ns:
            return decision(AdvisoryAction.REJECTED_INVALID_TIMELINE, "invalid_producer_timeline")
        if signal.ts_published_ns > decision_time_ns:
            return decision(AdvisoryAction.REJECTED_FUTURE_TIMESTAMP, "published_after_decision")
        if signal.ts_event_ns is not None and signal.ts_event_ns > decision_time_ns:
            return decision(AdvisoryAction.REJECTED_FUTURE_TIMESTAMP, "source_event_after_decision")
        if signal.expired_at(decision_time_ns):
            return decision(AdvisoryAction.REJECTED_EXPIRED, "decision_at_or_after_expiry")

        assets = tuple(self._asset(asset, decision_time_ns) for asset in signal.assets)
        if not any(asset.routable for asset in assets):
            return decision(AdvisoryAction.IGNORED_DOMAIN, "no_routable_venue")
        if not any(asset.executable and asset.routable for asset in assets):
            return decision(AdvisoryAction.DEFERRED_QUOTE, "no_fresh_executable_routable_quote")
        if signal.novelty_score == 0.0:
            return decision(AdvisoryAction.TREATED_AS_UPDATE, "novelty_zero")
        if confluence is not ConfluenceStatus.CONFIRMED_PRIMARY:
            return decision(AdvisoryAction.REJECTED_CONFLUENCE, "confluence_not_demonstrated")
        return decision(AdvisoryAction.ACCEPTED_ENTRY, "producer_confirmed_primary")

    @staticmethod
    def _confluence(signal: ShockSignal) -> ConfluenceStatus:
        # Producer verification reserves INSTITUTIONAL_CONFIRMED for T0_PRIMARY.
        # ShockSignal does NOT carry tier, evidence availability, independent
        # groups or agreeing signs. No other wire state can prove confluence.
        if signal.verify_state == "INSTITUTIONAL_CONFIRMED":
            return ConfluenceStatus.CONFIRMED_PRIMARY
        if signal.verify_state == "CORROBORATED":
            return ConfluenceStatus.UNVERIFIED_CORROBORATION
        return ConfluenceStatus.UNVERIFIED_RUMOR

    def _asset(self, asset: ImpactedAsset, decision_time_ns: int) -> AdvisoryAssetView:
        quote = asset.quote
        routable = asset.venue_track in _ROUTABLE
        reason = None
        if quote.session_state == "CLOSED":
            reason = "closed_session"
        elif quote.quote_ts_ns is None or quote.staleness_sec is None:
            reason = "quote_timestamp_or_staleness_missing"
        elif quote.quote_ts_ns > decision_time_ns:
            reason = "quote_after_decision"
        elif (
            quote.staleness_sec > self._max_staleness_sec
            or decision_time_ns - quote.quote_ts_ns > self._max_staleness_sec * NS_PER_SEC
        ):
            reason = "stale_quote"
        elif not quote.executable:
            reason = "quote_not_executable"
        return AdvisoryAssetView(
            ticker=asset.ticker,
            venue_track=asset.venue_track,
            hop=asset.hop,
            routable=routable,
            executable=reason is None,
            signed_edge=asset.expected_sign * asset.edge_weight,
            reason=reason if reason is not None else (None if routable else "venue_not_routable"),
        )
