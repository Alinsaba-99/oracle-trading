"""Ex-post Intel evidence, not fills, P&L, risk inputs, or trading authorization.

The BL-748 horizon family is unchanged; +5m needs a separate preregistration.
Both views use only independent real observations, never a producer quote mid.
Study targets publication and publication + horizon. Executable targets the
first opportunity strictly after the durable decision, then t0 + horizon. A
future price or its availability may be used for these labels, never as a
feature. This module has no I/O or execution dependencies.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from itertools import groupby
from statistics import mean
from typing import Final, Literal, TypedDict

from intel_contracts import SESSION_STATES, ShockSignal
from intel_contracts.vocab import NS_PER_DAY, NS_PER_HOUR, NS_PER_MIN

from .gate import AdvisoryAction, AdvisoryAssetView, ConfluenceStatus
from .price_provenance import YAHOO_INTRADAY_FEED

DEFAULT_REPORT_PATH = "logs/intel_shadow/markout-report.json"
SURVIVORSHIP_BIAS_STATUS: Final = "UNVERIFIED_OBSERVED_BASKET_ONLY"


class MarkoutHorizon(StrEnum):
    M15 = "15m"
    H1 = "1h"
    H4 = "4h"
    D1 = "1d"
    D5 = "5d"


HORIZON_NS = {
    MarkoutHorizon.M15: 15 * NS_PER_MIN,
    MarkoutHorizon.H1: NS_PER_HOUR,
    MarkoutHorizon.H4: 4 * NS_PER_HOUR,
    MarkoutHorizon.D1: NS_PER_DAY,
    MarkoutHorizon.D5: 5 * NS_PER_DAY,
}


class MarkoutView(StrEnum):
    STUDY = "study"
    EXECUTABLE = "executable"


type SignalIdentity = tuple[str, int | None]


@dataclass(frozen=True, slots=True)
class CostModel:
    """Versioned, assumed round-trip bps, not a price/commission from a fill."""

    version: str = "bl748-round-trip-assumptions-v2"
    spread_bps: float = 1.0
    commission_bps: float = 0.5
    slippage_bps: float = 0.5

    def __post_init__(self) -> None:
        components = (self.spread_bps, self.commission_bps, self.slippage_bps)
        if not self.version.strip() or any(not math.isfinite(x) or x < 0 for x in components):
            raise ValueError("a cost model needs a version and finite nonnegative components")
        if not math.isfinite(self.total_bps):
            raise ValueError("total cost must be finite")

    @property
    def total_bps(self) -> float:
        return self.spread_bps + self.commission_bps + self.slippage_bps


@dataclass(frozen=True, slots=True)
class MarkoutPolicy:
    max_t0_lag_ns: int = 5 * NS_PER_MIN
    max_tn_lag_ns: int = 5 * NS_PER_MIN
    as_of_ns: int | None = None
    default_cost: CostModel | None = CostModel()

    def __post_init__(self) -> None:
        for value in (self.max_t0_lag_ns, self.max_tn_lag_ns):
            if type(value) is not int or value < 0:
                raise ValueError("both endpoints require finite, nonnegative integer lag limits")
        if self.as_of_ns is not None and (type(self.as_of_ns) is not int or self.as_of_ns < 0):
            raise ValueError("as_of_ns must be a nonnegative integer")


@dataclass(frozen=True, slots=True)
class PricePoint:
    """One independent observation. Missing metadata never implies real/final/open.

    ``ts_ns`` is the effective instant of this price (not a bar start), or ``None``
    when a legacy bar label does not establish it. ``available_at_ns`` is the recorded
    availability of this exact final value. ``executable=True`` means an opportunity
    was evidenced at ``ts_ns``; an ordinary bar close is not that evidence.
    """

    ticker: str
    ts_ns: int | None
    price: float
    feed: str | None = None
    venue: str | None = None
    venue_track: str | None = None
    calendar: str | None = None
    session_state: str | None = None
    available_at_ns: int | None = None
    is_final: bool | None = None
    synthetic: bool | None = None
    executable: bool | None = None
    instrument_id: str | None = None
    effective_time_known: bool = True
    disqualification: Literal["delisted", "corporate_action_unhandled"] | None = None

    def __post_init__(self) -> None:
        if self.ts_ns is not None and (type(self.ts_ns) is not int or self.ts_ns < 0):
            raise ValueError("ts_ns must be a nonnegative integer or None")
        if not math.isfinite(self.price) or self.price <= 0.0:
            raise ValueError("price must be finite and positive")
        if self.available_at_ns is not None and (
            type(self.available_at_ns) is not int
            or self.available_at_ns < 0
            or (self.ts_ns is not None and self.available_at_ns < self.ts_ns)
        ):
            raise ValueError("price availability cannot precede its effective time")

    @property
    def series(self) -> tuple[str | None, ...]:
        return (self.feed, self.venue, self.venue_track, self.calendar, self.instrument_id)


@dataclass(frozen=True, slots=True)
class AssetKey:
    ticker: str
    venue_track: str | None
    hop: int | None


@dataclass(frozen=True, slots=True)
class MarkoutDecision:
    """Evidence for one recorded decision; never repairs missing wire/clock data.

    Canonical signal and persisted views are different facts. ``persisted`` is set
    only by the durable read adapter (or an explicit replay of that evidence).
    Legacy projections can state a publication and known asset keys, nothing more.
    """

    signal_id: str
    revision: int | None
    action: AdvisoryAction | None
    signal: ShockSignal | None = None
    ts_published_ns: int | None = None
    ts_received_ns: int | None = None
    decision_time_ns: int | None = None
    quote_synthetic: bool | None = None
    gate_assets: tuple[AdvisoryAssetView, ...] = ()
    legacy_assets: tuple[AssetKey, ...] = ()
    persisted: bool = False
    input_reason: str | None = None
    raw_sha256: str | None = None
    confidence: float | None = None
    confluence_status: ConfluenceStatus | None = None
    reasons: tuple[str, ...] | None = None
    source: str | None = None
    regime: str | None = None

    def __post_init__(self) -> None:
        if self.signal is not None and self.identity != (
            self.signal.signal_id,
            self.signal.revision,
        ):
            raise ValueError("decision identity does not match its ShockSignal")

    @property
    def identity(self) -> SignalIdentity:
        return self.signal_id, self.revision

    @property
    def published_ns(self) -> int | None:
        return self.signal.ts_published_ns if self.signal is not None else self.ts_published_ns

    @property
    def assets(self) -> tuple[AssetKey, ...]:
        if self.signal is None:
            return self.legacy_assets
        return tuple(AssetKey(a.ticker, a.venue_track, a.hop) for a in self.signal.assets)


@dataclass(frozen=True, slots=True)
class Endpoint:
    target_ns: int | None
    max_lag_ns: int
    point: PricePoint | None = None
    reason: str | None = None

    @property
    def effective_ns(self) -> int | None:
        return self.point.ts_ns if self.point and self.point.effective_time_known else None

    @property
    def lag_ns(self) -> int | None:
        if self.effective_ns is None or self.target_ns is None:
            return None
        return self.effective_ns - self.target_ns

    def as_dict(self) -> dict[str, object]:
        point = self.point
        return {
            "target_ns": self.target_ns,
            "effective_ns": self.effective_ns,
            "max_lag_ns": self.max_lag_ns,
            "lag_ns": self.lag_ns,
            "available_at_ns": point.available_at_ns if point else None,
            "availability_lag_ns": (
                point.available_at_ns - self.target_ns
                if point and point.available_at_ns is not None and self.target_ns is not None
                else None
            ),
            "price": point.price if point and self.reason is None else None,
            "feed": point.feed if point else None,
            "venue": point.venue if point else None,
            "venue_track": point.venue_track if point else None,
            "calendar": point.calendar if point else None,
            "session_state": point.session_state if point else None,
            "is_final": point.is_final if point else None,
            "synthetic": point.synthetic if point else None,
            "executable": point.executable if point else None,
            "instrument_id": point.instrument_id if point else None,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class MarkoutRow:
    decision: MarkoutDecision
    asset: AssetKey
    view: MarkoutView
    horizon: MarkoutHorizon
    eligible: bool | None
    t0: Endpoint
    tn: Endpoint
    cost: CostModel | None
    reason: str | None
    gate_asset: AdvisoryAssetView | None = None
    gross_return: float | None = None
    net_return: float | None = None

    @property
    def measured(self) -> bool:
        return self.net_return is not None

    @property
    def measurable(self) -> bool:
        return (
            self.eligible is True
            and self.t0.reason is None
            and self.tn.reason is None
            and self.cost is not None
        )

    @property
    def signal_id(self) -> str:
        return self.decision.signal_id

    @property
    def ticker(self) -> str:
        return self.asset.ticker

    def as_dict(self) -> dict[str, object]:
        d = self.decision
        signal = d.signal
        t0, tn = self.t0.as_dict(), self.tn.as_dict()
        return {
            "view": self.view.value,
            "signal_id": d.signal_id,
            "revision": d.revision,
            "cluster_id": signal.cluster_id if signal else None,
            "event_type": signal.event_type if signal else None,
            "lane": signal.lane if signal else None,
            "vertical": signal.vertical if signal else None,
            "verify_state": signal.verify_state if signal else None,
            "novelty_score": signal.novelty_score if signal else None,
            "source": d.source,
            "regime": d.regime,
            "ticker": self.asset.ticker,
            "venue_track": self.asset.venue_track,
            "hop": self.asset.hop,
            "horizon": self.horizon.value,
            "action": d.action,
            "confluence_status": d.confluence_status,
            "decision_reasons": d.reasons,
            "gate_asset": asdict(self.gate_asset) if self.gate_asset is not None else None,
            "persisted": d.persisted,
            "raw_sha256": d.raw_sha256,
            "confidence": d.confidence,
            "ts_event_ns": signal.ts_event_ns if signal is not None else None,
            "ts_published_ns": d.published_ns,
            "decision_time_ns": d.decision_time_ns,
            "ts_received_ns": d.ts_received_ns,
            "synthetic_quote": d.quote_synthetic,
            "t0_target_ns": self.t0.target_ns,
            "t0_effective_ns": self.t0.effective_ns,
            "tn_target_ns": self.tn.target_ns,
            "tn_effective_ns": self.tn.effective_ns,
            "t0": t0,
            "tn": tn,
            # Scalar provenance describes t0; the nested endpoints retain both facts.
            "feed": t0["feed"],
            "session_state": t0["session_state"],
            "bar_final": t0["is_final"],
            "max_lag_ns": {"t0": self.t0.max_lag_ns, "tn": self.tn.max_lag_ns},
            "observed_lag_ns": {"t0": self.t0.lag_ns, "tn": self.tn.lag_ns},
            "price_t0": t0["price"],
            "price_tn": tn["price"],
            "cost_model": asdict(self.cost) if self.cost else None,
            "cost_bps": self.cost.total_bps if self.cost else None,
            "cost_breakdown_bps": (
                {
                    "spread": self.cost.spread_bps,
                    "commission": self.cost.commission_bps,
                    "slippage": self.cost.slippage_bps,
                }
                if self.cost
                else None
            ),
            "eligible": self.eligible,
            "measurable": self.measurable,
            "measured": self.measured,
            "gross_return": self.gross_return,
            "net_return": self.net_return,
            "value": self.net_return,
            "reason": self.reason,
            "absence_reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class PopulationMember:
    """An independently evidenced identity in a matching report population/stratum.

    Use a common event/revision identity for upstream joins; unmatched raw IDs
    cannot be assumed unpublished. For per-asset cells supply the exact AssetKey.
    """

    signal_id: str
    revision: int | None
    asset: AssetKey | None = None
    source: str | None = None
    regime: str | None = None

    @property
    def identity(self) -> SignalIdentity:
        return self.signal_id, self.revision


@dataclass(frozen=True, slots=True)
class FunnelPopulation:
    """Optional independent cohorts for the same window; None means unobserved.

    Supplied cohorts must be complete for the report window. They are not
    inferred from the decision table. Absence between independent stages is only
    tested in their shared identity namespace.
    """

    observed: tuple[PopulationMember, ...] | None = None
    emitted: tuple[PopulationMember, ...] | None = None
    shared_identity: bool = False


@dataclass(slots=True)
class _PriceIndex:
    points: dict[str, list[PricePoint]]
    stamps: dict[str, list[int]]
    unknown_effective_time: set[str]
    yahoo_only: set[str]

    @classmethod
    def build(cls, prices: Iterable[PricePoint]) -> _PriceIndex:
        points: dict[str, list[PricePoint]] = defaultdict(list)
        unknown_effective_time: set[str] = set()
        for point in prices:
            if point.effective_time_known is True and point.ts_ns is not None:
                points[point.ticker].append(point)
            else:
                unknown_effective_time.add(point.ticker)

        def stamp(point: PricePoint) -> int:
            assert point.ts_ns is not None
            return point.ts_ns

        for data in points.values():
            data.sort(
                key=lambda p: (
                    stamp(p),
                    p.available_at_ns if p.available_at_ns is not None else -1,
                    tuple(s or "" for s in p.series),
                    p.price,
                    p.session_state or "",
                    str(p.is_final),
                    str(p.synthetic),
                    str(p.executable),
                    str(p.disqualification),
                )
            )
        return cls(
            points,
            {ticker: [stamp(p) for p in data] for ticker, data in points.items()},
            unknown_effective_time,
            {
                ticker
                for ticker, data in points.items()
                if all((p.feed or "").casefold() == YAHOO_INTRADAY_FEED for p in data)
            },
        )

    def select(
        self,
        asset: AssetKey,
        target_ns: int,
        max_lag_ns: int,
        *,
        endpoint: Literal["t0", "tn"],
        policy: MarkoutPolicy,
        opportunity: bool = False,
        expires_at_ns: int | None = None,
        anchor: PricePoint | None = None,
    ) -> Endpoint:
        stamps = self.stamps.get(asset.ticker, [])
        start = (bisect_right if opportunity else bisect_left)(stamps, target_ns)
        data = self.points.get(asset.ticker, [])
        if opportunity and asset.ticker in self.yahoo_only:
            # A bar-only feed cannot supply t0 even if its lag and flags qualify.
            point = data[start] if start < len(data) else None
            return Endpoint(target_ns, max_lag_ns, point, "non_executable_price_feed")
        if not stamps or start == len(stamps):
            reason = (
                "missing_price_effective_time"
                if asset.ticker in self.unknown_effective_time
                else f"missing_{endpoint}_price"
            )
            return Endpoint(target_ns, max_lag_ns, reason=reason)
        deadline = target_ns + max_lag_ns
        end = bisect_right(stamps, deadline, lo=start)
        first_failure: Endpoint | None = None
        if start == end:
            return Endpoint(target_ns, max_lag_ns, data[start], f"{endpoint}_lag_exceeded")
        for _, same_time in groupby(data[start:end], key=lambda p: p.ts_ns):
            valid: list[PricePoint] = []
            for point in same_time:
                failure = _price_failure(
                    point,
                    asset,
                    deadline,
                    policy.as_of_ns,
                    opportunity=opportunity,
                    expires_at_ns=expires_at_ns,
                    anchor=anchor,
                )
                if failure is None:
                    valid.append(point)
                elif first_failure is None:
                    if failure == "price_availability_lag_exceeded":
                        failure = f"{endpoint}_lag_exceeded"
                    first_failure = Endpoint(target_ns, max_lag_ns, point, failure)
            if valid:
                if any(p.series != valid[0].series or p.price != valid[0].price for p in valid[1:]):
                    return Endpoint(target_ns, max_lag_ns, valid[0], "ambiguous_price")
                return Endpoint(target_ns, max_lag_ns, valid[0])
        assert first_failure is not None
        return first_failure


def _price_failure(
    point: PricePoint,
    asset: AssetKey,
    deadline: int,
    as_of_ns: int | None,
    *,
    opportunity: bool,
    expires_at_ns: int | None,
    anchor: PricePoint | None,
) -> str | None:
    if opportunity and (point.feed or "").casefold() == YAHOO_INTRADAY_FEED:
        return "non_executable_price_feed"
    if point.disqualification is not None:
        return point.disqualification
    if point.synthetic is True:
        return "synthetic_price"
    if point.synthetic is not False or not all(
        text and text.strip() for text in (point.feed, point.venue, point.venue_track)
    ):
        return "missing_price_provenance"
    if point.venue_track != asset.venue_track:
        return "wrong_price_venue_track"
    if anchor is not None and point.series != anchor.series:
        return "different_price_series"
    if (
        not point.calendar
        or not point.calendar.strip()
        or point.session_state not in SESSION_STATES
    ):
        return "missing_calendar_or_session"
    if point.session_state == "CLOSED":
        return "closed_price_session"
    if point.is_final is not True:
        return "bar_not_final" if point.is_final is False else "missing_bar_finality"
    if point.available_at_ns is None:
        return "missing_price_availability"
    if as_of_ns is not None and point.available_at_ns > as_of_ns:
        return "price_not_yet_available"
    if point.available_at_ns > deadline:
        return "price_availability_lag_exceeded"
    if expires_at_ns is not None and point.ts_ns is not None and point.ts_ns >= expires_at_ns:
        return "expired_before_t0"
    if opportunity and (point.executable is not True or point.available_at_ns != point.ts_ns):
        return "no_executable_price_at_effective_time"
    return None


_ACTION_ABSENCE: Mapping[AdvisoryAction, str] = {
    AdvisoryAction.TREATED_AS_UPDATE: "update_not_entry_eligible",
    AdvisoryAction.DEFERRED_QUOTE: "quote_not_executable",
    AdvisoryAction.IGNORED_DOMAIN: "venue_not_routable",
    AdvisoryAction.REJECTED_EXPIRED: "expired",
    AdvisoryAction.REJECTED_FUTURE_TIMESTAMP: "published_after_decision",
    AdvisoryAction.REJECTED_INVALID_TIMELINE: "invalid_timeline",
    AdvisoryAction.REJECTED_CONFLUENCE: "source_confluence_unproven",
    AdvisoryAction.IGNORED_STALE_REVISION: "stale_revision",
}


def _eligibility(
    decision: MarkoutDecision,
    view: MarkoutView,
    gate_asset: AdvisoryAssetView | None,
    as_of_ns: int | None,
) -> tuple[bool | None, str | None]:
    signal = decision.signal
    if signal is None:
        return None, decision.input_reason or "canonical_signal_unavailable"
    if view == MarkoutView.STUDY:
        return True, None
    if not decision.persisted:
        return None, "durable_decision_unavailable"
    received, decided = decision.ts_received_ns, decision.decision_time_ns
    if received is None or decided is None:
        return None, "decision_clock_unavailable"
    if as_of_ns is not None and decided > as_of_ns:
        return None, "decision_after_as_of"
    if signal.ts_published_ns > decided:
        return False, "published_after_decision"
    if signal.ts_event_ns is not None and signal.ts_event_ns > decided:
        return False, "source_event_after_decision"
    if signal.ts_published_ns > received or received > decided:
        return False, "invalid_timeline"
    if decided >= signal.expires_at_ns:
        return False, "expired"
    if decision.action is None:
        return None, "decision_action_unavailable"
    if decision.action != AdvisoryAction.ACCEPTED_ENTRY:
        return False, _ACTION_ABSENCE.get(decision.action, "decision_not_entry_eligible")
    if gate_asset is None:
        return None, "asset_decision_unavailable"
    if not gate_asset.routable:
        return False, "venue_not_routable"
    if not gate_asset.executable:
        return False, gate_asset.reason or "quote_not_executable"
    if decision.quote_synthetic is None:
        return None, "quote_provenance_unknown"
    if decision.quote_synthetic:
        return False, "synthetic_quote"
    return True, None


def _rows_for_decision(
    decision: MarkoutDecision,
    prices: _PriceIndex,
    policy: MarkoutPolicy,
    costs: Mapping[str, CostModel] | None,
    horizons: Sequence[MarkoutHorizon],
) -> Iterable[MarkoutRow]:
    signal = decision.signal
    signs = (
        {AssetKey(a.ticker, a.venue_track, a.hop): a.expected_sign for a in signal.assets}
        if signal
        else {}
    )
    gate_assets = {AssetKey(a.ticker, a.venue_track, a.hop): a for a in decision.gate_assets}
    for asset in decision.assets:
        cost = (
            costs.get(asset.venue_track or "", policy.default_cost)
            if costs
            else policy.default_cost
        )
        gate_asset = gate_assets.get(asset)
        for view in MarkoutView:
            opportunity = view == MarkoutView.EXECUTABLE
            target = decision.decision_time_ns if opportunity else decision.published_ns
            eligible, blocker = _eligibility(decision, view, gate_asset, policy.as_of_ns)
            if eligible is True and target is not None:
                t0 = prices.select(
                    asset,
                    target,
                    policy.max_t0_lag_ns,
                    endpoint="t0",
                    policy=policy,
                    opportunity=opportunity,
                    expires_at_ns=signal.expires_at_ns if opportunity and signal else None,
                )
            else:
                t0 = Endpoint(
                    target, policy.max_t0_lag_ns, reason=blocker or "t0_target_unavailable"
                )
            horizon_anchor = t0.effective_ns if opportunity and t0.reason is None else None
            if not opportunity:
                horizon_anchor = target
            for horizon in horizons:
                tn_target = (
                    horizon_anchor + HORIZON_NS[horizon] if horizon_anchor is not None else None
                )
                if eligible is True and tn_target is not None:
                    tn = prices.select(
                        asset,
                        tn_target,
                        policy.max_tn_lag_ns,
                        endpoint="tn",
                        policy=policy,
                        anchor=t0.point if t0.reason is None else None,
                    )
                    if (
                        tn.reason is None
                        and t0.reason is None
                        and t0.effective_ns is not None
                        and tn.effective_ns is not None
                        and tn.effective_ns <= t0.effective_ns
                    ):
                        tn = Endpoint(tn_target, policy.max_tn_lag_ns, tn.point, "tn_not_after_t0")
                else:
                    tn = Endpoint(
                        tn_target, policy.max_tn_lag_ns, reason=blocker or "tn_anchor_unavailable"
                    )
                # Keep a breached tn bound explicit even if t0 also lacks evidence.
                reason = (
                    tn.reason
                    if tn.reason == "tn_lag_exceeded"
                    else blocker or t0.reason or tn.reason
                )
                gross = net = None
                if reason is None:
                    assert t0.point is not None and tn.point is not None
                    if cost is None:
                        reason = "cost_model_unavailable"
                    else:
                        signed = signs[asset] * (tn.point.price / t0.point.price - 1.0)
                        after_cost = signed - cost.total_bps / 10_000.0
                        if math.isfinite(signed) and math.isfinite(after_cost):
                            gross, net = round(signed, 10), round(after_cost, 10)
                        else:
                            reason = "non_finite_return"
                yield MarkoutRow(
                    decision,
                    asset,
                    view,
                    horizon,
                    eligible,
                    t0,
                    tn,
                    cost,
                    reason,
                    gate_asset=gate_asset,
                    gross_return=gross,
                    net_return=net,
                )


_DEFAULT_POLICY = MarkoutPolicy()
_UNKNOWN_POPULATION = FunnelPopulation()


def compute_markouts(
    decision: MarkoutDecision,
    prices: Iterable[PricePoint],
    *,
    horizons: Sequence[MarkoutHorizon] = tuple(MarkoutHorizon),
    policy: MarkoutPolicy = _DEFAULT_POLICY,
    costs_by_venue: Mapping[str, CostModel] | None = None,
) -> list[MarkoutRow]:
    """Return both independently identified label views, including unmeasured rows."""
    return list(
        _rows_for_decision(decision, _PriceIndex.build(prices), policy, costs_by_venue, horizons)
    )


class MarkoutSummary(TypedDict):
    n: int
    candidate_rows: int
    eligible: int | None
    measured: int
    coverage: float | None
    gross_mean: float | None
    net_mean: float | None
    hit_rate: float | None


type StageName = Literal["observed", "emitted", "received", "eligible", "measurable", "measured"]
type ViewStatus = Literal["measured", "unmeasured"]


class ReportIdentity(TypedDict):
    signal_id: str
    revision: int | None


class FunnelStage(TypedDict):
    n: int | None
    ids: list[ReportIdentity] | None
    denominator: int | None
    denominator_stage: StageName | None
    complete: bool
    reason: str | None


class FunnelAbsence(TypedDict):
    n: int
    ids: list[ReportIdentity]


class FunnelCoverage(TypedDict):
    value: float | None
    numerator: int
    denominator: int | None
    reason: str | None


class MarkoutFunnel(TypedDict):
    observed: FunnelStage
    emitted: FunnelStage
    received: FunnelStage
    eligible: FunnelStage
    measurable: FunnelStage
    measured: FunnelStage
    coverage: FunnelCoverage
    absence: dict[StageName, dict[str, FunnelAbsence] | None]


class MarkoutCell(TypedDict):
    source: str | None
    asset: dict[str, object] | None
    horizon: str
    regime: str | None
    funnel: MarkoutFunnel
    candidate_rows: int
    measured_rows: int
    eligible_rows: int | None
    coverage: float | None
    row_absence_reasons: dict[str, int]
    statistics: MarkoutSummary


class MarkoutViewReport(TypedDict):
    status: ViewStatus
    measured_rows: int
    measured_signals: int
    summary: dict[str, MarkoutSummary]
    funnel: MarkoutFunnel
    cells: list[MarkoutCell]
    row_absence_reasons: dict[str, int]
    rows: list[dict[str, object]]


class MarkoutScope(TypedDict):
    universe: Literal["observed_basket_only"]
    point_in_time_membership_available: bool
    delisting_and_corporate_action_history_available: bool
    survivorship_bias_excluded: bool
    cross_universe_comparison_allowed: bool
    received_scope: Literal["durable_decision_revisions_only", "unknown_legacy"]
    source_and_regime: str


class MarkoutReport(TypedDict):
    schema_version: Literal["intel-markout-v2"]
    status: Literal["measured", "study_only", "unmeasured"]
    ok: bool
    purpose: Literal["ex_post_labels_not_fills_or_features"]
    scope: MarkoutScope
    policy: dict[str, object]
    decisions: int
    total_measured: int
    absence_reasons: dict[str, int]
    survivorship_bias_status: Literal["UNVERIFIED_OBSERVED_BASKET_ONLY"]
    measured_signals: int
    quote_synthetic_decisions: int
    quote_provenance_unknown_decisions: int
    price_points: int
    study: MarkoutViewReport
    executable: MarkoutViewReport
    summary: dict[str, MarkoutSummary]


def _coverage(numerator: int, denominator: int | None) -> FunnelCoverage:
    reason = None
    if denominator is None:
        reason = "eligibility_evidence_unavailable_or_incomplete"
    elif not denominator:
        reason = "no_eligible_signals"
    elif not numerator:
        reason = "no_measurements"
    return {
        "value": round(numerator / denominator, 6) if numerator and denominator else None,
        "numerator": numerator,
        "denominator": denominator,
        "reason": reason,
    }


def _statistics(rows: Sequence[MarkoutRow]) -> MarkoutSummary:
    gross = [row.gross_return for row in rows if row.gross_return is not None]
    net = [row.net_return for row in rows if row.net_return is not None]
    eligible = sum(row.eligible is True for row in rows)
    denominator = None if any(row.eligible is None for row in rows) else eligible
    return {
        "n": len(net),
        "candidate_rows": len(rows),
        "eligible": denominator,
        "measured": len(net),
        "coverage": _coverage(len(net), denominator)["value"],
        "gross_mean": round(mean(gross), 10) if gross else None,
        "net_mean": round(mean(net), 10) if net else None,
        "hit_rate": round(sum(g > 0.0 for g in gross) / len(gross), 6) if gross else None,
    }


def summarize_markouts(rows: Iterable[MarkoutRow]) -> dict[str, MarkoutSummary]:
    """Compact per-view lane statistics; n counts actual measurements, not attempts."""
    buckets: dict[str, list[MarkoutRow]] = defaultdict(list)
    views = set()
    for row in rows:
        views.add(row.view)
        signal = row.decision.signal
        event_type = signal.event_type if signal else "UNKNOWN"
        verify_state = signal.verify_state if signal else "UNKNOWN"
        buckets[f"{event_type}|{verify_state}|{row.horizon}"].append(row)
    if len(views) > 1:
        raise ValueError("summarize study and executable rows separately")
    return {key: _statistics(bucket) for key, bucket in sorted(buckets.items())}


def _sorted_id(identity: SignalIdentity) -> tuple[str, int]:
    return identity[0], identity[1] if identity[1] is not None else -1


def _ids(members: set[SignalIdentity]) -> list[ReportIdentity]:
    return [{"signal_id": sid, "revision": rev} for sid, rev in sorted(members, key=_sorted_id)]


def _stage(
    members: set[SignalIdentity] | None,
    denominator: int | None,
    denominator_stage: StageName | None,
    *,
    incomplete: str | None = None,
) -> FunnelStage:
    return {
        "n": len(members) if members is not None else None,
        "ids": _ids(members) if members is not None else None,
        "denominator": denominator,
        "denominator_stage": denominator_stage,
        "complete": members is not None and incomplete is None,
        "reason": incomplete or ("empty_stage" if not members else None),
    }


def _member_ids(members: tuple[PopulationMember, ...] | None) -> set[SignalIdentity] | None:
    return {member.identity for member in members} if members is not None else None


def _funnel(
    rows: Sequence[MarkoutRow],
    decisions: Sequence[MarkoutDecision],
    population: FunnelPopulation,
    *,
    durable_input: bool,
) -> MarkoutFunnel:
    observed, emitted = _member_ids(population.observed), _member_ids(population.emitted)
    decisions_by_id = {d.identity: d for d in decisions}
    received = {d.identity for d in decisions if d.persisted} if durable_input else None
    seen = {row.decision.identity for row in rows}
    unclassified = decisions_by_id.keys() - seen
    eligible_ids = {row.decision.identity for row in rows if row.eligible is True}
    unknown_ids = (
        {row.decision.identity for row in rows if row.eligible is None} | unclassified
    ) - (eligible_ids)
    eligible: set[SignalIdentity] | None = eligible_ids
    # An empty successfully read cohort is known. An untrusted empty file, or a
    # cohort with only unclassified identities, is not evidence of zero eligibility.
    if (not durable_input and not decisions) or (
        unknown_ids and unknown_ids == decisions_by_id.keys()
    ):
        eligible = None
    eligible_reason = (
        "eligibility_evidence_unavailable"
        if eligible is None
        else "eligibility_evidence_incomplete"
        if unknown_ids
        else None
    )
    denominator = len(eligible) if eligible is not None and not unknown_ids else None
    measurable = {row.decision.identity for row in rows if row.measurable}
    measured = {row.decision.identity for row in rows if row.measured}
    absence: dict[StageName, dict[str, set[SignalIdentity]] | None] = {
        "observed": None,
        "emitted": None,
        "received": None,
        "eligible": defaultdict(set),
        "measurable": defaultdict(set),
        "measured": defaultdict(set),
    }
    if population.shared_identity and observed is not None and emitted is not None:
        absence["emitted"] = {"not_published": observed - emitted}
    if population.shared_identity and emitted is not None and received is not None:
        absence["received"] = {"no_persisted_decision_in_window": emitted - received}
    eligibility_absence = absence["eligible"]
    assert eligibility_absence is not None
    for identity in unclassified:
        reason = decisions_by_id[identity].input_reason or "asset_evidence_unavailable"
        eligibility_absence[reason].add(identity)
    for row in rows:
        if row.reason is not None:
            stage: StageName = (
                "eligible"
                if row.eligible is not True
                else ("measured" if row.measurable else "measurable")
            )
            absences = absence[stage]
            assert absences is not None
            absences[row.reason].add(row.decision.identity)

    return {
        "observed": _stage(
            observed,
            None,
            None,
            incomplete="independent_observed_population_unavailable" if observed is None else None,
        ),
        "emitted": _stage(
            emitted,
            len(observed) if observed is not None and population.shared_identity else None,
            "observed",
            incomplete="independent_emitted_population_unavailable" if emitted is None else None,
        ),
        "received": _stage(
            received,
            len(emitted) if emitted is not None and population.shared_identity else None,
            "emitted",
            incomplete="durable_receipts_unavailable" if received is None else None,
        ),
        "eligible": _stage(
            eligible,
            len(received) if received is not None else None,
            "received",
            incomplete=eligible_reason,
        ),
        "measurable": _stage(
            measurable if not unknown_ids and eligible is not None else (measurable or None),
            denominator,
            "eligible",
            incomplete="eligibility_evidence_incomplete" if denominator is None else None,
        ),
        "measured": _stage(measured, len(measurable), "measurable"),
        "coverage": _coverage(len(measured), denominator),
        "absence": {
            stage: {
                reason: {"n": len(ids), "ids": _ids(ids)} for reason, ids in sorted(reasons.items())
            }
            if reasons is not None
            else None
            for stage, reasons in absence.items()
        },
    }


def _view_report(
    rows: list[MarkoutRow],
    decisions: Sequence[MarkoutDecision],
    population: FunnelPopulation,
    horizons: Sequence[MarkoutHorizon],
    *,
    durable_input: bool,
) -> MarkoutViewReport:
    type Cell = tuple[str | None, AssetKey | None, MarkoutHorizon, str | None]
    buckets: dict[Cell, list[MarkoutRow]] = defaultdict(list)
    upstream: dict[str, dict[Cell, list[PopulationMember]]] = {
        "observed": defaultdict(list),
        "emitted": defaultdict(list),
    }
    for row in rows:
        buckets[row.decision.source, row.asset, row.horizon, row.decision.regime].append(row)
    for stage in upstream:
        members = population.observed if stage == "observed" else population.emitted
        for member in members or ():
            for horizon in horizons:
                upstream[stage][member.source, member.asset, horizon, member.regime].append(member)

    def cohort_for_cell(
        population_members: tuple[PopulationMember, ...] | None,
        cell_members: Sequence[PopulationMember],
    ) -> tuple[PopulationMember, ...] | None:
        if population_members is None:
            return None
        if any(
            member.asset is None or member.source is None or member.regime is None
            for member in population_members
        ):
            # A partial breakdown cannot establish exact upstream denominators or absence.
            return None
        return tuple(cell_members)

    cells: list[MarkoutCell] = []
    for cell in sorted(
        buckets.keys() | upstream["observed"].keys() | upstream["emitted"].keys(), key=str
    ):
        source, asset, horizon, regime = cell
        bucket = buckets.get(cell, [])
        unique = {row.decision.identity: row.decision for row in bucket}
        cell_population = FunnelPopulation(
            cohort_for_cell(population.observed, upstream["observed"].get(cell, [])),
            cohort_for_cell(population.emitted, upstream["emitted"].get(cell, [])),
            population.shared_identity,
        )
        stats = _statistics(bucket)
        cells.append(
            {
                "source": source,
                "asset": asdict(asset) if asset else None,
                "horizon": horizon.value,
                "regime": regime,
                "funnel": _funnel(
                    bucket, tuple(unique.values()), cell_population, durable_input=durable_input
                ),
                "candidate_rows": len(bucket),
                "measured_rows": stats["measured"],
                "eligible_rows": stats["eligible"],
                "coverage": stats["coverage"],
                "row_absence_reasons": dict(
                    sorted(Counter(r.reason for r in bucket if r.reason).items())
                ),
                "statistics": stats,
            }
        )
    measured = [row for row in rows if row.measured]
    return {
        "status": "measured" if measured else "unmeasured",
        "measured_rows": len(measured),
        "measured_signals": len({row.decision.identity for row in measured}),
        "summary": summarize_markouts(rows),
        "funnel": _funnel(rows, decisions, population, durable_input=durable_input),
        "cells": cells,
        "row_absence_reasons": dict(sorted(Counter(r.reason for r in rows if r.reason).items())),
        "rows": [row.as_dict() for row in rows],
    }


def evaluate_markouts(
    decisions: Sequence[MarkoutDecision],
    prices: Sequence[PricePoint],
    *,
    durable_input: bool,
    population: FunnelPopulation = _UNKNOWN_POPULATION,
    policy: MarkoutPolicy = _DEFAULT_POLICY,
    costs_by_venue: Mapping[str, CostModel] | None = None,
    horizons: Sequence[MarkoutHorizon] = tuple(MarkoutHorizon),
) -> MarkoutReport:
    """Report both views and the full cohort, including records with no asset evidence."""
    if not horizons or len(set(horizons)) != len(horizons):
        raise ValueError("at least one distinct preregistered horizon is required")
    identities = [d.identity for d in decisions]
    if len(set(identities)) != len(identities):
        raise ValueError("decision identities must be unique before evaluating markouts")
    decisions = sorted(decisions, key=lambda d: _sorted_id(d.identity))
    indexed = _PriceIndex.build(prices)
    rows: dict[MarkoutView, list[MarkoutRow]] = {view: [] for view in MarkoutView}
    for decision in decisions:
        for row in _rows_for_decision(decision, indexed, policy, costs_by_venue, horizons):
            rows[row.view].append(row)
    study, executable = (
        _view_report(rows[view], decisions, population, horizons, durable_input=durable_input)
        for view in MarkoutView
    )
    measured = {
        row.decision.identity for view_rows in rows.values() for row in view_rows if row.measured
    }
    total_measured = study["measured_rows"] + executable["measured_rows"]
    absence = Counter(study["row_absence_reasons"]) + Counter(executable["row_absence_reasons"])
    return {
        "schema_version": "intel-markout-v2",
        "status": "measured"
        if executable["measured_rows"]
        else ("study_only" if measured else "unmeasured"),
        "ok": total_measured > 0,
        "total_measured": total_measured,
        "absence_reasons": dict(sorted(absence.items())),
        "survivorship_bias_status": SURVIVORSHIP_BIAS_STATUS,
        "purpose": "ex_post_labels_not_fills_or_features",
        "scope": {
            "universe": "observed_basket_only",
            "point_in_time_membership_available": False,
            "delisting_and_corporate_action_history_available": False,
            "survivorship_bias_excluded": False,
            "cross_universe_comparison_allowed": False,
            "received_scope": "durable_decision_revisions_only"
            if durable_input
            else "unknown_legacy",
            "source_and_regime": "null_when_unknown_not_inferred_from_lane_or_verify_state",
        },
        "policy": {
            **asdict(policy),
            "horizons": [h.value for h in horizons],
            "costs_by_venue": {
                venue: asdict(c) for venue, c in sorted((costs_by_venue or {}).items())
            },
        },
        "decisions": len(decisions),
        "measured_signals": len(measured),
        "quote_synthetic_decisions": sum(d.quote_synthetic is True for d in decisions),
        "quote_provenance_unknown_decisions": sum(d.quote_synthetic is None for d in decisions),
        "price_points": len(prices),
        "study": study,
        "executable": executable,
        # Compatibility for readers of the old study-table surface, never the executable table.
        "summary": study["summary"],
    }
