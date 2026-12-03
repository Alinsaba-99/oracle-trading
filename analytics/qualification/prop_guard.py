"""Opt-in research execution. Open-labelled 4h decisions are already shifted by S5.

Risk sizes at the preceding executable close. A 1h *closing* equity signal
latches the stop; the next observable closed quote fills, never the trigger
level. Hourly adverse OHLC marks are a separate, simultaneous-extrema stress
measurement (not a signal or a fill). No research or live state is written.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import numpy.typing as npt
import pandas as pd

from analytics.qualification.prop_profiles import Guardrails, PropProfile
from analytics.research.crypto_families import Features
from analytics.research.loop import (
    CostModel,
    HypothesisSpec,
    Simulation,
    _guard_halted_bars,
    _pit_masks,
)

FloatArray = npt.NDArray[np.float64]
BoolArray = npt.NDArray[np.bool_]
_TOL = 1e-12
_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()


def crash_cooldown_mask(close: FloatArray, halted: BoolArray, rules: Guardrails) -> BoolArray:
    """Start/restart at the decision close, incl. that decision in the 42-bar lock."""
    if close.ndim != 2 or close.shape != halted.shape:
        raise ValueError("crash inputs must be aligned 4h matrices")
    starts = halted.copy()
    starts[1:] &= ~halted[:-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        trailing = close[6:] / close[:-6] - 1.0
    starts[6:] |= (
        (close[6:] > 0)
        & (close[:-6] > 0)
        & np.isfinite(trailing)
        & (trailing <= rules.single_asset_crash_cooldown.trailing_return_limit + _TOL)
    )
    rows = np.arange(close.shape[0], dtype=np.int64)[:, None]
    duration = rules.single_asset_crash_cooldown.bars_4h
    last = np.maximum.accumulate(np.where(starts, rows, -duration), axis=0)
    return np.asarray(rows - last < duration)


def causal_daily_volatility(close: FloatArray) -> FloatArray:
    """Trailing 30 calendar days of closed 4h returns, sqrt(6), >=10 days of prints."""
    ret = np.full_like(close, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        ret[1:] = close[1:] / close[:-1] - 1.0
    ret[~np.isfinite(ret)] = np.nan
    return np.asarray(
        pd.DataFrame(ret).rolling(180, min_periods=60).std().to_numpy() * math.sqrt(6)
    )


@dataclass(frozen=True, slots=True)
class PositionDecision:
    weights: FloatArray
    orders_requested: int
    orders_truncated: int
    entry_orders_requested: int
    entry_orders_truncated: int
    notional_requested_usd: float
    notional_truncated_usd: float
    constraint_exception: bool
    risk_floor_overrides: int


def _side_fill(side: FloatArray, cap: FloatArray, budget: float) -> FloatArray:
    """Water-fill a single sign in proportion to the active raw weights."""
    active = (side > _TOL) & (cap > _TOL)
    out = np.zeros_like(side)
    remaining = min(budget, float(cap[active].sum()))
    while remaining > _TOL and active.any():
        wishlist = side[active] * (remaining / float(side[active].sum()))
        saturated = wishlist >= cap[active]
        if not saturated.any():
            out[active] = wishlist
            break
        hit = np.flatnonzero(active)[saturated]
        out[hit] = cap[hit]
        active[hit] = False
        remaining -= float(cap[hit].sum())
    return out


def _envelope(book: FloatArray, fixed: BoolArray, max_net: float, max_gross: float) -> FloatArray:
    frozen = np.where(fixed, book, 0.0)
    shrunk = np.where(fixed, 0.0, book)
    room = max(0.0, max_gross - float(np.abs(frozen).sum()))
    size = float(np.abs(shrunk).sum())
    if size > room:
        shrunk *= room / size
    net = float(frozen.sum() + shrunk.sum())
    if abs(net) > max_net + _TOL:
        majority = shrunk * net > 0.0
        mass = float(np.abs(shrunk[majority]).sum())
        if mass > _TOL:
            shrunk[majority] *= max(0.0, 1.0 - (abs(net) - max_net) / mass)
    return np.asarray(frozen + shrunk)


def _outside_aggregate(book: FloatArray, max_net: float, max_gross: float) -> bool:
    return abs(float(book.sum())) > max_net + _TOL or float(np.abs(book).sum()) > max_gross + _TOL


def apply_position_guardrails(
    desired: FloatArray,
    *,
    previous: FloatArray,
    eligible: BoolArray,
    locked: BoolArray,
    cooldown: BoolArray,
    daily_volatility: FloatArray,
    rules: Guardrails,
    equity_usd: float,
    max_net: float = 0.05,
    max_gross: float = 2.0,
    min_order_notional_usd: float = 0.0,
    reduce_only: bool = False,
) -> PositionDecision:
    """One decision using only the caller's closed observations and at-risk NAV.

    Between scheduled signal updates ``reduce_only`` keeps the current signs and
    quantity ceilings, so risk checks cannot cause alpha rebalancing or re-entry.
    The floor gates actual order *deltas*, not holdings. A skipped delta leaves
    the old lot, not a free liquidation. Mandatory reduce-only orders may
    bypass the floor (explicit venue assumption). If skips make the aggregate
    caps infeasible, revert to a risk-only projection of the prior book.
    An unquoted locked lot is kept and flagged, not closed at a stale mark.
    """
    if (
        desired.ndim != 1
        or any(
            x.shape != desired.shape
            for x in (previous, eligible, locked, cooldown, daily_volatility)
        )
        or not (np.isfinite(desired).all() and np.isfinite(previous).all())
        or not (math.isfinite(equity_usd) and equity_usd > 0)
        or not (0 <= max_net <= max_gross and math.isfinite(max_gross))
        or not (math.isfinite(min_order_notional_usd) and min_order_notional_usd >= 0)
    ):
        raise ValueError("invalid position decision inputs")
    allowed = (
        eligible & ~cooldown & ~locked & (daily_volatility >= 0) & np.isfinite(daily_volatility)
    )
    cap = np.divide(
        rules.max_single_daily_vol_contrib,
        daily_volatility,
        out=np.full_like(desired, rules.max_single_weight),
        where=allowed & (daily_volatility > 0),
    )
    cap = np.where(allowed, np.minimum(cap, rules.max_single_weight), 0.0)
    # A locked lot has its own last causal vol cap, even if ineligible now.
    locked_cap = np.divide(
        rules.max_single_daily_vol_contrib,
        daily_volatility,
        out=np.full_like(desired, rules.max_single_weight),
        where=(daily_volatility > 0) & np.isfinite(daily_volatility),
    )
    cap = np.where(
        locked & ~cooldown & np.isfinite(daily_volatility),
        np.minimum(locked_cap, rules.max_single_weight),
        cap,
    )
    wish = np.where(allowed, previous if reduce_only else desired, 0.0)
    if reduce_only:
        cap = np.minimum(cap, np.abs(previous))
    frozen = np.where(locked, previous, 0.0)
    room = max(0.0, max_gross - float(np.abs(frozen).sum()))
    raw_gross = float(np.abs(wish).sum())
    scale = min(1.0, room / raw_gross) if raw_gross > 0 else 0.0
    long = np.maximum(wish, 0.0)
    short = np.maximum(-wish, 0.0)
    ideal = (
        frozen
        + _side_fill(long, cap, float(long.sum()) * scale)
        - _side_fill(short, cap, float(short.sum()) * scale)
    )
    ideal = _envelope(ideal, locked, max_net, max_gross)
    delta = np.abs(ideal - previous)
    requested = delta > _TOL
    entry = requested & (np.abs(previous) <= _TOL) & (np.abs(ideal) > _TOL)
    mandatory = (np.abs(previous) > _TOL) & ~locked & ~allowed
    rejected = np.zeros_like(locked)
    overridden = np.zeros_like(locked)
    book = ideal.copy()
    if min_order_notional_usd > 0:
        fixed = locked.copy()
        while True:
            order = np.abs(book - previous)
            small = (order > _TOL) & (order * equity_usd < min_order_notional_usd - _TOL)
            small &= ~fixed & ~mandatory
            if not small.any():
                break
            rejected |= small
            capped_prior = np.clip(previous[small], -cap[small], cap[small])
            overridden[small] |= np.abs(capped_prior - previous[small]) > _TOL
            book[small] = capped_prior
            fixed |= small
            book = _envelope(book, fixed, max_net, max_gross)
        if rejected.any() and _outside_aggregate(book, max_net, max_gross):
            # Do not flatten unrelated names because one unquoted lot exceeds
            # its individual cap. Only net/gross infeasibility needs a fallback.
            risk_only = np.where(locked, previous, np.clip(previous, -cap, cap))
            book = _envelope(risk_only, locked, max_net, max_gross)
            overridden = (~locked & ~mandatory) & (np.abs(book - previous) > _TOL)
    # Compare the intended order and the actual change along its direction.
    # Required sub-floor trims that fill in full are overrides, not lost orders.
    along = (book - previous) * np.sign(ideal - previous)
    lost = np.maximum(delta - np.maximum(along, 0.0), 0.0)
    truncated = requested & (lost > _TOL) & (min_order_notional_usd > 0)
    return PositionDecision(
        weights=book,
        orders_requested=int(np.count_nonzero(requested)),
        orders_truncated=int(np.count_nonzero(truncated)),
        entry_orders_requested=int(np.count_nonzero(entry)),
        entry_orders_truncated=int(np.count_nonzero(entry & truncated)),
        notional_requested_usd=float(delta[requested].sum() * equity_usd),
        notional_truncated_usd=float(lost[truncated].sum() * equity_usd),
        constraint_exception=(
            bool((np.abs(book) > cap + _TOL).any()) or _outside_aggregate(book, max_net, max_gross)
        ),
        risk_floor_overrides=int(np.count_nonzero(overridden)),
    )


@dataclass(frozen=True, slots=True)
class ClosedTrade:
    notional_pct: float
    pnl_on_notional: float
    holding_days: int


@dataclass(frozen=True, slots=True)
class DailyPropRecord:
    day: date
    net_return: float
    worst_1h_dd: float
    max_gross: float = 0.0
    closures: tuple[ClosedTrade, ...] = ()
    worst_4h_dd: float = 0.0
    soft_daily_stops: int = 0
    max_single_weight: float = 0.0
    max_abs_net: float = 0.0
    max_marked_weight: float = 0.0
    max_marked_gross: float = 0.0
    orders_requested: int = 0
    orders_truncated: int = 0
    entry_orders_requested: int = 0
    entry_orders_truncated: int = 0
    notional_requested_usd: float = 0.0
    notional_truncated_usd: float = 0.0
    intrabar_complete: bool = True
    qualifying_closures: int = 0
    unverified_closures: int = 0
    risk_floor_overrides: int = 0
    constraint_exceptions: int = 0
    emergency_cost_usd: float = 0.0

    @property
    def notional_truncated_fraction(self) -> float:
        return (
            self.notional_truncated_usd / self.notional_requested_usd
            if self.notional_requested_usd
            else 0.0
        )


@dataclass(frozen=True, slots=True)
class PropMarket:
    hourly: Features
    targets: FloatArray
    eligible: BoolArray
    locked: BoolArray
    pit_exit: BoolArray
    daily_volatility: FloatArray
    cooldown: BoolArray
    max_net: float
    max_gross: float
    pit_liquidation_bps: float
    rebalance_step_4h: int = 1


def prepare_prop_market(
    *,
    hourly: Features,
    decision: Features,
    raw: Simulation,
    spec: HypothesisSpec,
    rules: Guardrails,
) -> PropMarket:
    """Align S5's already shifted held targets with the previous 4h risk observations."""
    pit = spec.pit_universe
    execution = raw.pit_execution
    if pit is None or execution is None or hourly.bar_hours != 1 or decision.bar_hours != 4:
        raise ValueError("Prop Guard's frozen adapter requires the 4h PIT strategy and 1h klines")
    if (
        hourly.symbols != decision.symbols
        or decision.symbols != raw.symbols
        or len(hourly.ts) < 8
        or len(hourly.ts) != 4 * len(decision.ts)
        or not np.all(np.diff(hourly.ts) == np.timedelta64(1, "h"))
        or not np.array_equal(hourly.ts[::4], decision.ts)
        or not np.array_equal(decision.ts[1:], raw.ts)
        or raw.weights.shape != decision.close[1:].shape
    ):
        raise ValueError("1h, 4h and frozen execution grids do not align")
    clean, halted = _guard_halted_bars(decision)
    eligible, _ = _pit_masks(clean, pit)
    return PropMarket(
        hourly=hourly,
        targets=raw.weights,
        eligible=(eligible & clean.listed)[:-1],
        locked=execution.locked,
        pit_exit=execution.stale | execution.exited | halted[:-1],
        daily_volatility=causal_daily_volatility(clean.close)[:-1],
        cooldown=crash_cooldown_mask(clean.close, halted, rules)[:-1],
        max_net=spec.execution_net_cap,
        max_gross=spec.max_gross,
        pit_liquidation_bps=pit.liquidation_bps_per_side,
        rebalance_step_4h=spec.rebalance_hours // spec.horizon_hours,
    )


@dataclass(frozen=True, slots=True)
class PropSimulation:
    records: tuple[DailyPropRecord, ...]
    ts_4h: npt.NDArray[np.datetime64]
    net_4h: FloatArray
    attribution_4h: FloatArray
    unobserved_4h: BoolArray
    symbols: tuple[str, ...]
    pending_stop_at_end: bool
    pending_risk_exit_symbols: tuple[str, ...]


@dataclass(slots=True)
class _Lot:
    qty: float
    entry_price: float
    entry_nav: float
    fee_rate: float
    day_number: int
    funding_epoch: int
    funding_per_unit: float = 0.0


@dataclass(slots=True)
class _Day:
    day: date
    number: int
    start_nav: float
    closures: list[ClosedTrade] = field(default_factory=list)
    worst_1h: float = 0.0
    worst_4h: float = 0.0
    stops: int = 0
    max_single: float = 0.0
    max_gross: float = 0.0
    max_net: float = 0.0
    max_marked_weight: float = 0.0
    max_marked_gross: float = 0.0
    orders: int = 0
    skipped: int = 0
    entry_orders: int = 0
    entry_skipped: int = 0
    desired_notional: float = 0.0
    missed_notional: float = 0.0
    complete: bool = True
    unknown_closures: int = 0
    overrides: int = 0
    exceptions: int = 0
    emergency_cost: float = 0.0

    def finish(
        self, nav: float, *, qualifying_notional: float, qualifying_pnl: float
    ) -> DailyPropRecord:
        return DailyPropRecord(
            day=self.day,
            net_return=nav / self.start_nav - 1.0,
            worst_1h_dd=self.worst_1h,
            max_gross=self.max_gross,
            closures=tuple(self.closures),
            worst_4h_dd=self.worst_4h,
            soft_daily_stops=self.stops,
            max_single_weight=self.max_single,
            max_abs_net=self.max_net,
            max_marked_weight=self.max_marked_weight,
            max_marked_gross=self.max_marked_gross,
            orders_requested=self.orders,
            orders_truncated=self.skipped,
            entry_orders_requested=self.entry_orders,
            entry_orders_truncated=self.entry_skipped,
            notional_requested_usd=self.desired_notional,
            notional_truncated_usd=self.missed_notional,
            intrabar_complete=self.complete,
            qualifying_closures=sum(
                trade.notional_pct + _TOL >= qualifying_notional
                and abs(trade.pnl_on_notional) + _TOL >= qualifying_pnl
                for trade in self.closures
            ),
            unverified_closures=self.unknown_closures,
            risk_floor_overrides=self.overrides,
            constraint_exceptions=self.exceptions,
            emergency_cost_usd=self.emergency_cost,
        )

    def track(self, decision: PositionDecision) -> None:
        self.orders += decision.orders_requested
        self.skipped += decision.orders_truncated
        self.entry_orders += decision.entry_orders_requested
        self.entry_skipped += decision.entry_orders_truncated
        self.desired_notional += decision.notional_requested_usd
        self.missed_notional += decision.notional_truncated_usd
        self.overrides += decision.risk_floor_overrides
        self.exceptions += int(decision.constraint_exception)


class _Ledger:
    def __init__(self, size: int, nav: float) -> None:
        self.qty = np.zeros(size)
        self.mark = np.zeros(size)
        self.nav = nav
        self.lots: list[deque[_Lot]] = [deque() for _ in range(size)]
        self.funding_epoch = np.zeros(size, dtype=np.int64)

    def trade(
        self, target: FloatArray, rates: FloatArray, quote: BoolArray, day: _Day
    ) -> FloatArray:
        """Mark-price reference with explicit friction on each changed unit."""
        changes = target - self.qty
        traded = np.abs(changes * self.mark) > _TOL
        fees = np.where(traded, np.abs(changes * self.mark) * rates, 0.0)
        for i in np.flatnonzero(traded):
            before, delta = float(self.qty[i]), float(changes[i])
            price, rate = float(self.mark[i]), float(rates[i])
            size = abs(delta)
            remaining_close = min(size, abs(before)) if before * delta < 0 else 0.0
            new_qty = size - remaining_close
            lots = self.lots[i]
            while remaining_close > _TOL and lots:
                lot = lots[0]
                fragment = min(remaining_close, lot.qty)
                basis = lot.entry_price * fragment
                if quote[i] and lot.funding_epoch == self.funding_epoch[i]:
                    pnl_pct = (
                        math.copysign(1.0, before) * (price - lot.entry_price)
                        + lot.funding_per_unit
                        - lot.entry_price * lot.fee_rate
                        - price * rate
                    ) / lot.entry_price
                    day.closures.append(
                        ClosedTrade(basis / lot.entry_nav, pnl_pct, day.number - lot.day_number)
                    )
                else:
                    day.unknown_closures += 1
                lot.qty -= fragment
                remaining_close -= fragment
                if lot.qty <= _TOL:
                    lots.popleft()
            if new_qty > _TOL:
                lots.append(
                    _Lot(new_qty, price, self.nav, rate, day.number, int(self.funding_epoch[i]))
                )
            self.qty[i] = target[i]
            if self.qty[i] == 0:
                lots.clear()
        self.nav -= float(fees.sum())
        return np.asarray(-fees)

    def funding(self, rates: FloatArray, known: BoolArray) -> FloatArray:
        self.funding_epoch += (self.qty != 0.0) & ~known
        separate = -self.qty * self.mark * rates
        for i in np.flatnonzero(separate):
            per_unit = float(separate[i] / abs(self.qty[i]))
            for lot in self.lots[i]:
                lot.funding_per_unit += per_unit
        return np.asarray(separate)


def _rebalance(
    *,
    ledger: _Ledger,
    market: PropMarket,
    bucket: int,
    quote: BoolArray,
    forced: BoolArray,
    day: _Day,
    profile: PropProfile,
    guarded: bool,
    min_order: float,
    regular_rate: float,
    pit_rate: float,
) -> FloatArray:
    desired = market.targets[bucket]
    scheduled = bucket % market.rebalance_step_4h == 0
    locked = ~quote | (market.locked[bucket] & ~forced)
    old_notional = ledger.qty * ledger.mark
    nav = ledger.nav
    if guarded:
        funded = profile.funded
        max_gross = min(
            market.max_gross,
            funded.max_open_notional_mult,
            funded.max_margin_pct * funded.margin_leverage,
        )
        # Reserve a notional upper bound on costs so caps also hold at post-fee equity.
        max_turnover = float(np.abs(old_notional).sum()) + max_gross * nav
        budget = nav - max(regular_rate, pit_rate) * max_turnover
        if budget <= 0:
            raise ValueError("execution cost reserve exhausted NAV")
        decision = apply_position_guardrails(
            desired,
            previous=old_notional / budget,
            eligible=market.eligible[bucket] & quote & ~forced,
            locked=locked,
            cooldown=market.cooldown[bucket] | forced,
            daily_volatility=market.daily_volatility[bucket],
            rules=profile.guardrails,
            equity_usd=budget,
            max_net=min(market.max_net, max_gross),
            max_gross=max_gross,
            min_order_notional_usd=min_order,
            reduce_only=not scheduled,
        )
        day.track(decision)
        desired_notional = decision.weights * budget
    else:
        desired_notional = np.where(forced, 0.0, desired * nav if scheduled else old_notional)
    target = np.divide(
        desired_notional, ledger.mark, out=np.zeros_like(desired), where=ledger.mark > 0
    )
    unchanged = np.abs(desired_notional - old_notional) <= _TOL * nav
    target[locked | (unchanged & ~forced)] = ledger.qty[locked | (unchanged & ~forced)]
    pnl = ledger.trade(target, np.where(forced, pit_rate, regular_rate), quote, day)
    weight = np.abs(ledger.qty * ledger.mark) / ledger.nav
    day.max_single = max(day.max_single, float(weight.max(initial=0)))
    day.max_gross = max(day.max_gross, float(weight.sum()))
    day.max_net = max(day.max_net, abs(float(np.dot(ledger.qty, ledger.mark) / ledger.nav)))
    return pnl


def simulate_with_prop_guard(
    market: PropMarket,
    profile: PropProfile,
    *,
    cost: CostModel,
    base_cost: CostModel,
    guarded: bool = True,
    apply_min_order: bool = True,
) -> PropSimulation:
    """Run one continuous historical book, not an OMS or a live fill guarantee.

    Positions are fixed units between risk checks. Only scheduled signal rows
    can open or add, and 4h risk checks between them can only reduce. Missing
    hours carry the last close, mark the day incomplete, and cannot fill a
    pending stop. An already-latched stop remains pending across reset.
    """
    if market.rebalance_step_4h < 1:
        raise ValueError("rebalance interval must be at least one 4h bar")
    hourly = market.hourly
    days = (hourly.ts - np.timedelta64(profile.guardrails.daily_reset_utc_hour, "h")).astype(
        "datetime64[D]"
    )
    day_numbers = days.astype(np.int64)
    valid_quote = (
        np.isfinite(hourly.close)
        & (hourly.close > 0)
        & (hourly.volume > 0)
        & (hourly.quote_volume > 0)
    )
    valid_range = (
        valid_quote
        & np.isfinite(hourly.low)
        & np.isfinite(hourly.high)
        & (hourly.low > 0)
        & (hourly.low <= hourly.close)
        & (hourly.high >= hourly.close)
    )
    known = hourly.funding_known
    if known is None:
        known = np.ones_like(valid_quote)
    rates = np.nan_to_num(hourly.funding, nan=0.0) * cost.funding_scale
    regular_rate = cost.round_trip_bps / 10_000.0
    emergency_rate = max(regular_rate, 2.0 * base_cost.round_trip_bps / 10_000.0)
    pit_stress = 2.0 if cost.round_trip_bps > base_cost.round_trip_bps else 1.0
    pit_rate = max(regular_rate, market.pit_liquidation_bps * pit_stress / 10_000.0)
    min_order = profile.min_order_notional_usd if apply_min_order else 0.0
    ledger = _Ledger(len(hourly.symbols), profile.account_size_usd)
    step = profile.steps[0]
    records: list[DailyPropRecord] = []
    attribution = np.zeros_like(market.targets)
    unobserved = np.zeros_like(market.targets, dtype=bool)
    bucket_nav = ledger.nav
    risk_exit = np.zeros_like(ledger.qty, dtype=bool)
    pending = False
    stopped = False
    day = _Day(
        date.fromordinal(int(day_numbers[0]) + _EPOCH_ORDINAL), int(day_numbers[0]), ledger.nav
    )
    for h in range(len(hourly.ts)):
        day_number = int(day_numbers[h])
        if day_number != day.number:
            records.append(
                day.finish(
                    ledger.nav,
                    qualifying_notional=step.qualifying_min_notional_pct,
                    qualifying_pnl=step.qualifying_min_abs_pnl_on_notional,
                )
            )
            day = _Day(date.fromordinal(day_number + _EPOCH_ORDINAL), day_number, ledger.nav)
            stopped = False
        bucket = h // 4 - 1
        pnl = np.zeros_like(ledger.qty)
        unknown = np.zeros_like(valid_quote[h])
        if h % 4 == 0:
            bucket_nav = ledger.nav
            if bucket >= 0:
                forced = market.pit_exit[bucket] | risk_exit
                if guarded:
                    forced = forced | market.cooldown[bucket]
                risk_exit |= forced & (ledger.qty != 0.0)
                if not stopped and not pending:
                    pnl = _rebalance(
                        ledger=ledger,
                        market=market,
                        bucket=bucket,
                        quote=valid_quote[h - 1],
                        forced=forced,
                        day=day,
                        profile=profile,
                        guarded=guarded,
                        min_order=min_order,
                        regular_rate=regular_rate,
                        pit_rate=pit_rate,
                    )
                    risk_exit &= ledger.qty != 0.0
        day.worst_1h = min(day.worst_1h, ledger.nav / day.start_nav - 1.0)
        funding = ledger.funding(rates[h], known[h])
        close = np.where(valid_quote[h], hourly.close[h], ledger.mark)
        mark_pnl = ledger.qty * (close - ledger.mark) + funding
        held = ledger.qty != 0.0
        has_extrema = (
            valid_range[h] if profile.guardrails.use_1h_intrabar_worst_case else valid_quote[h]
        )
        unknown |= held & ~(has_extrema & known[h])
        if unknown.any():
            day.complete = False
        if profile.guardrails.use_1h_intrabar_worst_case:
            adverse = np.where(ledger.qty > 0, hourly.low[h], hourly.high[h])
            adverse = np.where(valid_range[h], adverse, close)
            # An incoming funding credit may occur after the adverse quote; don't
            # use it to cushion that bound. Known debits are charged in full.
            worst = ledger.nav + float(
                np.sum(ledger.qty * (adverse - ledger.mark) + np.minimum(funding, 0.0))
            )
            day.worst_1h = min(day.worst_1h, worst / day.start_nav - 1.0)
        ledger.nav += float(mark_pnl.sum())
        ledger.mark = close
        pnl += mark_pnl
        marked = np.abs(ledger.qty * ledger.mark)
        if ledger.nav > 0:
            day.max_marked_weight = max(day.max_marked_weight, float(marked.max()) / ledger.nav)
            day.max_marked_gross = max(day.max_marked_gross, float(marked.sum()) / ledger.nav)
        exits = valid_quote[h] & (risk_exit | pending)
        if (exits & (ledger.qty != 0.0)).any():
            # A missing quote keeps the risk in the book until a print returns.
            target = np.where(exits, 0.0, ledger.qty)
            exit_rate = emergency_rate if pending else pit_rate
            execution = ledger.trade(
                target, np.full_like(ledger.qty, exit_rate), valid_quote[h], day
            )
            if pending:
                day.emergency_cost -= float(execution.sum())
            pnl += execution
            risk_exit &= ledger.qty != 0.0
            pending = pending and bool((ledger.qty != 0.0).any())
        close_dd = ledger.nav / day.start_nav - 1.0
        if not math.isfinite(ledger.nav) or ledger.nav <= 0:
            raise ValueError(
                "book equity exhausted; cannot form additional normalized daily records"
            )
        day.worst_1h = min(day.worst_1h, close_dd)
        if guarded and not stopped and close_dd <= -profile.guardrails.soft_daily_stop + _TOL:
            stopped = True
            pending = bool((ledger.qty != 0.0).any())
            day.stops += 1
        if h % 4 == 3:
            day.worst_4h = min(day.worst_4h, close_dd)
        if bucket >= 0:
            attribution[bucket] += pnl / bucket_nav
            unobserved[bucket] |= unknown
    records.append(
        day.finish(
            ledger.nav,
            qualifying_notional=step.qualifying_min_notional_pct,
            qualifying_pnl=step.qualifying_min_abs_pnl_on_notional,
        )
    )
    return PropSimulation(
        tuple(records),
        hourly.ts[4::4],
        attribution.sum(axis=1),
        attribution,
        unobserved,
        hourly.symbols,
        pending,
        tuple(symbol for symbol, active in zip(hourly.symbols, risk_exit, strict=True) if active),
    )
