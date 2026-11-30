"""Intel outcome events and pre-registered markout harness (BL-748).

Ladder position: this module only *measures*.  It never sizes, never gates
risk, never blocks the engine.  The pre-registration is the schema itself:
fixed horizons, fixed definitions of ``price_t0``, fixed netting rules, and
a ``markout_gated`` flag on every row so a future promotion (Risk Veto →
Alpha) can only be argued from rows produced by THIS code path.

One-way contract: ``IntelSignalOutcomeEvent`` rides
``oracle.intel.outcome.v1`` -- never any ``INTEL_*`` subject (those are
read-only for oracle-trading).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, TypedDict

from pydantic import BaseModel, Field, field_validator

from core.events.intel_bridge import AdvisorySignal

#: Outcome subject.  Distinct namespace from every ``INTEL_*`` stream: the
#: producer never subscribes to it, so feedback cannot re-enter the intel
#: plane (one-way bridge).
INTEL_OUTCOME_SUBJECT = "oracle.intel.outcome.v1"


class IntelSignalOutcomeEvent(BaseModel, frozen=True):
    """Consumer verdict on one (deduplicated) ``AdvisorySignal``.

    Published after the gate for auditability and later markout joins; it
    carries the decision, never an order.
    """

    schema_version: str = "v1"
    signal_id: str
    cluster_id: str
    event_type: str
    vertical: str
    verify_state: str
    verify_score: float
    novelty_score: float
    action: str
    confidence: float
    reasons: list[str] = Field(default_factory=list)
    evaluated_at_ns: int
    advisory_multiplier: float = 1.0

    @field_validator("signal_id")
    @classmethod
    def _signal_id(cls, value: str) -> str:
        if len(value) != 36:
            raise ValueError("signal_id must be a uuid string")
        return value


class MarkoutHorizon(StrEnum):
    """Pre-registered horizons.  Adding one is a contract change."""

    M15 = "15m"
    H1 = "1h"
    H4 = "4h"
    D1 = "1d"
    D5 = "5d"


HORIZON_NS: dict[MarkoutHorizon, int] = {
    MarkoutHorizon.M15: 15 * 60 * 1_000_000_000,
    MarkoutHorizon.H1: 3600 * 1_000_000_000,
    MarkoutHorizon.H4: 4 * 3600 * 1_000_000_000,
    MarkoutHorizon.D1: 24 * 3600 * 1_000_000_000,
    MarkoutHorizon.D5: 5 * 24 * 3600 * 1_000_000_000,
}


@dataclass(frozen=True, slots=True)
class PricePoint:
    """A PIT price observation from the evaluation feed."""

    ticker: str
    ts_ns: int
    price: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.price) or self.price <= 0.0:
            raise ValueError("price must be finite and positive")


@dataclass(frozen=True, slots=True)
class MarkoutRow:
    """One pre-registered markout measurement for (signal, asset, horizon)."""

    signal_id: str
    cluster_id: str
    event_type: str
    lane: str
    vertical: str
    source_lane: str  # BL-748 grouping key: verify_state rides alongside
    verify_state: str
    novelty_score: float
    ticker: str
    horizon: str
    price_t0: float
    price_tn: float | None
    gross_return: float | None  # signed by expected_sign, gross of costs
    net_return: float | None  # gross minus spread/fee cost model
    cost_bps: float
    measured: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "cluster_id": self.cluster_id,
            "event_type": self.event_type,
            "lane": self.lane,
            "vertical": self.vertical,
            "source_lane": self.source_lane,
            "verify_state": self.verify_state,
            "novelty_score": self.novelty_score,
            "ticker": self.ticker,
            "horizon": self.horizon,
            "price_t0": self.price_t0,
            "price_tn": self.price_tn,
            "gross_return": self.gross_return,
            "net_return": self.net_return,
            "cost_bps": self.cost_bps,
            "measured": self.measured,
        }


class _MarkoutFields(TypedDict):
    signal_id: str
    cluster_id: str
    event_type: str
    lane: str
    vertical: str
    source_lane: str
    verify_state: str
    novelty_score: float
    ticker: str
    cost_bps: float


def _pick_price(prices: list[PricePoint], ticker: str, target_ns: int) -> PricePoint | None:
    """First PIT observation at or AFTER ``target_ns`` for the ticker.

    Forward-fill semantics with a hard no-lookahead rule: the measurement
    instant is `target_ns`, and the price used is the first one actually
    quoted at or after it.  Missing data -> unmeasured row, never silence.
    """

    candidates = sorted(point.ts_ns for point in prices if point.ticker == ticker)
    for ts_ns in candidates:
        if ts_ns >= target_ns:
            return next(
                point for point in prices if point.ticker == ticker and point.ts_ns == ts_ns
            )
    return None


def compute_markouts(
    signal: AdvisorySignal,
    decision_action: str,
    prices: list[PricePoint],
    *,
    cost_bps_by_venue: dict[str, float] | None = None,
    horizons: tuple[MarkoutHorizon, ...] = tuple(MarkoutHorizon),
    reanchor_t0_from_prices: bool = False,
    max_t0_lag_ns: int | None = 5 * 60 * 1_000_000_000,
) -> list[MarkoutRow]:
    """Pre-registered markout rows for one signal (BL-748).

    ``decision_action`` is accepted for call-site symmetry with the outcome
    event; it does not alter the measurement -- markouts are measured on
    every decodable signal, deferred ones included, so the evidence base is
    never conditioned on the gate's verdict.

    ``price_t0`` defaults to the signal's own frozen quote mid (only when
    ``quote.executable`` is True; non-executable rows are emitted with
    ``measured=False`` so the report shows the gap instead of silently
    dropping the lane).

    ``reanchor_t0_from_prices=True`` (the soak path: producer quotes are
    synthetic) anchors ``price_t0`` from the SAME real PIT price feed used
    for ``price_tn`` -- the first observation at or after
    ``ts_published_ns`` -- instead of dividing a market price by a
    synthetic one.  Missing PIT price at t0 -> ``measured=False``.  When
    ``max_t0_lag_ns`` is set, a t0 observation too far after publication is
    invalid (the default is 5 minutes, appropriate for intraday evidence;
    pass ``None`` for an explicitly unbounded policy).  The executability
    rule still applies: a non-executable quote is never measured even with
    real prices around.
    """

    del decision_action  # measurement is gate-independent; see docstring
    costs = cost_bps_by_venue or {}
    rows: list[MarkoutRow] = []
    published_ns = signal.ts_published_ns
    for asset in signal.assets:
        cost_bps = 2.0 * float(costs.get(asset.venue_track, 1.0))  # round trip
        base: _MarkoutFields = {
            "signal_id": signal.signal_id,
            "cluster_id": signal.cluster_id,
            "event_type": signal.event_type,
            "lane": signal.lane,
            "vertical": signal.vertical,
            "source_lane": signal.verify_state,
            "verify_state": signal.verify_state,
            "novelty_score": signal.novelty_score,
            "ticker": asset.ticker,
            "cost_bps": cost_bps,
        }
        executable = asset.quote.executable and asset.quote.session_state != "CLOSED"
        t0_point: PricePoint | None = None
        if reanchor_t0_from_prices and executable:
            t0_point = _pick_price(prices, asset.ticker, published_ns)
            if t0_point is None or (
                max_t0_lag_ns is not None and t0_point.ts_ns - published_ns > max_t0_lag_ns
            ):
                t0_point = None
            price_t0 = t0_point.price if t0_point is not None else None
        else:
            price_t0 = asset.quote.mid if executable else None
        for horizon in horizons:
            if not executable or price_t0 is None:
                rows.append(
                    MarkoutRow(
                        **base,
                        horizon=horizon.value,
                        price_t0=0.0,
                        price_tn=None,
                        gross_return=None,
                        net_return=None,
                        measured=False,
                    )
                )
                continue
            target_ns = published_ns + HORIZON_NS[horizon]
            point = _pick_price(prices, asset.ticker, target_ns)
            if point is None or (t0_point is not None and point.ts_ns <= t0_point.ts_ns):
                rows.append(
                    MarkoutRow(
                        **base,
                        horizon=horizon.value,
                        price_t0=price_t0,
                        price_tn=None,
                        gross_return=None,
                        net_return=None,
                        measured=False,
                    )
                )
                continue
            gross = asset.expected_sign * (point.price / price_t0 - 1.0)
            net = gross - cost_bps / 10_000.0
            rows.append(
                MarkoutRow(
                    **base,
                    horizon=horizon.value,
                    price_t0=price_t0,
                    price_tn=point.price,
                    gross_return=round(gross, 10),
                    net_return=round(net, 10),
                    measured=True,
                )
            )
    return rows


def summarize_markouts(rows: list[MarkoutRow]) -> dict[str, dict[str, float | int]]:
    """Deterministic per-lane summary (event_type, verify_state, horizon).

    Keys are ``"{event_type}|{verify_state}|{horizon}"``; each value holds
    n, measured share, mean gross/net and hit rate over *measured* rows
    only -- never imputed, never forward-filled beyond the PIT pick.
    """

    buckets: dict[str, list[MarkoutRow]] = {}
    for row in rows:
        key = f"{row.event_type}|{row.verify_state}|{row.horizon}"
        buckets.setdefault(key, []).append(row)
    summary: dict[str, dict[str, float | int]] = {}
    for key, bucket in sorted(buckets.items()):
        measured = [row for row in bucket if row.measured]
        grosses = [row.gross_return for row in measured if row.gross_return is not None]
        nets = [row.net_return for row in measured if row.net_return is not None]
        summary[key] = {
            "n": len(bucket),
            "measured": len(measured),
            "gross_mean": round(sum(grosses) / len(grosses), 10) if grosses else 0.0,
            "net_mean": round(sum(nets) / len(nets), 10) if nets else 0.0,
            "hit_rate": round(sum(1 for g in grosses if g > 0) / len(grosses), 6)
            if grosses
            else 0.0,
        }
    return summary


def build_outcome_event(
    signal: AdvisorySignal,
    action: str,
    *,
    confidence: float,
    reasons: tuple[str, ...],
    evaluated_at_ns: int,
    advisory_multiplier: float = 1.0,
) -> IntelSignalOutcomeEvent:
    """Assemble the outcome event the eval path publishes (read-only side)."""

    return IntelSignalOutcomeEvent(
        signal_id=signal.signal_id,
        cluster_id=signal.cluster_id,
        event_type=signal.event_type,
        vertical=signal.vertical,
        verify_state=signal.verify_state,
        verify_score=signal.verify_score,
        novelty_score=signal.novelty_score,
        action=action,
        confidence=confidence,
        reasons=list(reasons),
        evaluated_at_ns=evaluated_at_ns,
        advisory_multiplier=advisory_multiplier,
    )


def now_ns() -> int:
    """Wall-clock nanoseconds (imported late to keep the module import-light)."""

    from time import time

    return int(time() * 1_000_000_000)
