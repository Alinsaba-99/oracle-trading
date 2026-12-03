"""Research-only daily prop replay and stationary block-bootstrap economics.

Daily returns and intraday lows are relative to that session's starting equity;
replay converts them to cash on the evolving account. Maximum loss is measured
from initial equity or the prior EOD high-water mark, as a fraction of that
reference. Limits count at equality; the close also bounds the session loss.
Incomplete inputs remain modeled observations, not proof of safety.

Bootstrap samples whole days, not stitched positions. For qualifying days, the
fragment's original calendar holding length is a proxy for whether it opened in the
current phase. A drift haircut shifts daily P&L and its intraday low together, but
does not alter the recorded trade fragments or the sample indices.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from math import ceil, isfinite, log, log1p
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import numpy.typing as npt

from analytics.qualification.prop_profiles import ChallengeStep, DrawdownMode, PropProfile

if TYPE_CHECKING:
    from analytics.qualification.prop_guard import DailyPropRecord

QDayMode = Literal["strict_hyro", "no_qday_constraint"]

__all__ = [
    "FailureCounts",
    "LadderSummary",
    "MonteCarloSummary",
    "PhaseSummary",
    "QDayMode",
    "ReplaySummary",
    "TargetBlockCounts",
    "historical_replay",
    "monte_carlo",
    "stationary_block_indices",
]

type _Floats = npt.NDArray[np.float64]
type _Ints = npt.NDArray[np.intp]
type _Bools = npt.NDArray[np.bool_]
type _Codes = npt.NDArray[np.uint8]
type _IndexInput = npt.NDArray[np.integer[Any]]

# Absolute comparison tolerances for fractions and USD respectively.
_EPS = 1e-12
_USD_EPS = 1e-9
_DAILY, _MAX, _DAILY_AND_MAX = 1, 2, 3
_EXPOSURE_BIT = 4
_TIMEOUT = 8
_QDAY, _CONSISTENCY, _BOTH_BLOCKS = 1, 2, 3


@dataclass(frozen=True, slots=True)
class FailureCounts:
    """Exclusive terminal causes; combined hits share a category, not a chronology."""

    daily_dd: int
    max_dd: int
    daily_and_max_dd: int
    timeout: int
    exposure: int
    exposure_and_dd: int

    @property
    def total(self) -> int:
        return (
            self.daily_dd
            + self.max_dd
            + self.daily_and_max_dd
            + self.timeout
            + self.exposure
            + self.exposure_and_dd
        )


@dataclass(frozen=True, slots=True)
class TargetBlockCounts:
    """Unpassed paths ever blocked at an otherwise safe EOD target, including censors.

    ``both`` means both rules blocked at least once, not necessarily on the same day.
    These diagnostics are not additional terminal failure causes.
    """

    qday_only: int
    consistency_only: int
    both: int


@dataclass(frozen=True, slots=True)
class PhaseSummary:
    """Phase rates among entrants, all starts, and resolved entrants respectively.

    A P1 pass is a P2 entrant even if there are no days left to observe P2. Median
    pass time is counted from the start of this phase, among phase passes only.
    """

    entered: int
    passed: int
    censored: int
    failures: FailureCounts
    target_blocked: TargetBlockCounts
    median_days_to_pass: float | None
    p_pass_conditional: float | None
    p_pass_total: float | None
    p_pass_resolved: float | None


@dataclass(frozen=True, slots=True)
class ReplaySummary:
    """Challenge outcomes over all consecutive rolling starts; no funded-day replay."""

    n_starts: int
    phase1: PhaseSummary
    phase2: PhaseSummary | None
    funded_paths: int
    p_funded: float | None
    median_days_to_funded: float | None
    incomplete_paths: int


@dataclass(frozen=True, slots=True)
class LadderSummary:
    """First attainment of ``K * next entry fee + next activation`` while funded.

    Available cash is trader payouts plus any refund minus the current entry and
    activation fees. The theoretical count uses the cap at every payout and the
    refund only once; it is not a projection of when the budget will be reached.
    """

    next_attempts: int
    budget_usd: float
    reached_paths: int
    p_reach_given_funded: float | None
    p_reach: float
    median_payout_count_to_budget: float | None
    theoretical_min_payout_count: int | None


@dataclass(frozen=True, slots=True)
class MonteCarloSummary:
    """Modeled challenge and funded cash flows inside one combined horizon.

    Conditional means include funded paths with zero payouts. Net payout cash is
    after the split and excludes the separately reported refund. ROI divides EV
    by the entry fee. The first-payout median uses paid paths only and counts
    calendar days from attempt start (day 1). The retry metrics assume IID
    attempts: nonfunding by the horizon counts as failure. Gross p95 fees include
    one activation but no refunds. Missing intrabar evidence is flagged by
    ``incomplete_paths``, not treated as a measured breach. Rates are not guarantees.
    ``funded_paths`` counts EOD qualifications even on the last day, when activation
    is due but there is no funded day to trade.
    """

    n_paths: int
    horizon_days: int
    haircut: float
    drift_removed_per_day: float
    phase1: PhaseSummary
    phase2: PhaseSummary | None
    funded_paths: int
    p_funded: float
    median_days_to_funded: float | None
    incomplete_paths: int
    funded_failures: FailureCounts
    paid_paths: int
    p_payout_given_funded: float | None
    p_payout: float
    expected_payout_count_given_funded: float | None
    expected_net_payout_usd_given_funded: float | None
    expected_refund_usd_given_funded: float | None
    median_days_to_first_payout: float | None
    ev_usd: float
    ev_mc_standard_error_usd: float | None
    roi: float | None
    p_three_fail: float
    p95_challenge_fees_until_funded_usd: float | None
    p95_fees_until_funded_usd: float | None
    ladder: tuple[LadderSummary, ...]


@dataclass(frozen=True, slots=True)
class _DailyInputs:
    returns: _Floats
    worst: _Floats
    gross: _Floats
    incomplete: _Bools
    min_holding_days: tuple[_Ints | None, ...]
    drift_removed: float


@dataclass(frozen=True, slots=True)
class _Paths:
    n_days: int
    samples: _IndexInput | None = None

    def durations(self) -> _Ints:
        if self.samples is None:
            return np.arange(self.n_days, 0, -1, dtype=np.intp)
        return np.full(self.samples.shape[0], self.samples.shape[1], dtype=np.intp)

    def rows(self, paths: _Ints, days: _Ints) -> _Ints:
        if self.samples is None:
            return paths + days
        return np.asarray(self.samples[paths, days], dtype=np.intp)


@dataclass(frozen=True, slots=True)
class _ChallengeResult:
    phases: tuple[PhaseSummary, ...]
    funded_paths: _Ints
    funded_after: _Ints
    incomplete: _Bools


@dataclass(frozen=True, slots=True)
class _LadderTarget:
    attempts: int
    budget_usd: float
    paid_cash_required: float
    count_at_reach: _Ints


@dataclass(frozen=True, slots=True)
class _FundedResult:
    payout_count: _Ints
    paid_cash: _Floats
    first_payout_day: _Ints
    failures: _Codes
    ladder: tuple[_LadderTarget, ...]


def stationary_block_indices(
    n_days: int, n_paths: int, horizon_days: int, mean_block_days: float, seed: int
) -> _Ints:
    """Sample ``(n_paths, horizon_days)`` indices, with circular block continuation.

    Start each path uniformly. On each subsequent day independently restart at a
    uniform index with probability ``1 / mean_block_days``; otherwise advance one
    row modulo ``n_days``. Keep this matrix to use common paths across scenarios
    whose input days are aligned. It is not modified by ``monte_carlo``.
    """
    if min(n_days, n_paths, horizon_days) < 1:
        raise ValueError("n_days, n_paths and horizon_days must be positive")
    if not isfinite(mean_block_days) or mean_block_days < 1:
        raise ValueError("mean_block_days must be finite and at least 1")
    if seed < 0:
        raise ValueError("seed must be nonnegative")
    rng = np.random.default_rng(seed)
    indices = np.empty((n_paths, horizon_days), dtype=np.intp, order="F")
    indices[:, 0] = rng.integers(n_days, size=n_paths, dtype=np.intp)
    p_restart = 1.0 / mean_block_days
    for day in range(1, horizon_days):
        restart = rng.random(n_paths) < p_restart
        indices[:, day] = (indices[:, day - 1] + 1) % n_days
        indices[restart, day] = rng.integers(n_days, size=int(restart.sum()), dtype=np.intp)
    return indices


def _daily_inputs(
    records: Sequence[DailyPropRecord],
    steps: tuple[ChallengeStep, ...],
    mode: QDayMode,
    haircut: float,
) -> _DailyInputs:
    if mode not in ("strict_hyro", "no_qday_constraint"):
        raise ValueError("mode must be 'strict_hyro' or 'no_qday_constraint'")
    if not 0.0 <= haircut <= 1.0:
        raise ValueError("haircut must be in [0, 1]")
    n = len(records)
    returns = np.empty(n, dtype=np.float64)
    worst = np.empty_like(returns)
    gross = np.empty_like(returns)
    incomplete = np.empty(n, dtype=np.bool_)
    no_closure = np.iinfo(np.intp).max
    min_ages = tuple(
        np.full(n, no_closure, dtype=np.intp) if step.qualifying_days_required else None
        for step in steps
    )
    thresholds = tuple(
        (
            step.qualifying_min_notional_pct if mode == "strict_hyro" else 0.0,
            step.qualifying_min_abs_pnl_on_notional,
        )
        for step in steps
    )
    previous = None
    for i, record in enumerate(records):
        if previous is not None and (record.day - previous).days != 1:
            raise ValueError("records must have consecutive calendar dates in ascending order")
        previous = record.day
        if (
            not isfinite(record.net_return)
            or not isfinite(record.worst_1h_dd)
            or record.worst_1h_dd > _EPS
            or not isfinite(record.max_gross)
            or record.max_gross < 0
            or not isfinite(record.max_marked_gross)
            or record.max_marked_gross < 0
        ):
            raise ValueError(f"invalid daily replay observation on {record.day}")
        returns[i] = record.net_return
        worst[i] = min(0.0, record.worst_1h_dd, record.net_return)
        gross[i] = max(record.max_gross, record.max_marked_gross)
        incomplete[i] = not record.intrabar_complete
        for fragment in record.closures:
            if (
                not isfinite(fragment.notional_pct)
                or fragment.notional_pct < 0
                or not isfinite(fragment.pnl_on_notional)
                or not 0 <= fragment.holding_days < no_closure
            ):
                raise ValueError(f"invalid closed trade on {record.day}")
            for ages, (notional, abs_pnl) in zip(min_ages, thresholds, strict=True):
                if (
                    ages is not None
                    and fragment.notional_pct >= notional - _EPS
                    and abs(fragment.pnl_on_notional) >= abs_pnl - _EPS
                    and fragment.holding_days < ages[i]
                ):
                    ages[i] = fragment.holding_days
    drift = max(0.0, float(returns.mean())) * haircut if n and haircut else 0.0
    return _DailyInputs(returns - drift, worst - drift, gross, incomplete, min_ages, drift)


def _drawdown_causes(
    profit: _Floats,
    peak: _Floats,
    worst: _Floats,
    daily_limit: float,
    max_limit: float,
    max_mode: DrawdownMode,
) -> _Codes:
    # Work in profit fractions (equity minus 1) to avoid subtracting nearby balances.
    trough = profit + (1.0 + profit) * worst
    max_floor = peak - (1.0 + peak) * max_limit if max_mode == "trailing_eod" else -max_limit
    causes = (worst <= -daily_limit + _EPS).astype(np.uint8)
    causes |= (trough <= max_floor + _EPS).astype(np.uint8) * _MAX
    return causes


def _failure_counts(causes: _Codes) -> FailureCounts:
    counts = np.bincount(causes, minlength=_TIMEOUT + 1)
    return FailureCounts(
        daily_dd=int(counts[_DAILY]),
        max_dd=int(counts[_MAX]),
        daily_and_max_dd=int(counts[_DAILY_AND_MAX]),
        timeout=int(counts[_TIMEOUT]),
        exposure=int(counts[_EXPOSURE_BIT]),
        exposure_and_dd=int(counts[_EXPOSURE_BIT + 1 : _TIMEOUT].sum()),
    )


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _median(samples: _Ints) -> float | None:
    return float(np.median(samples)) if samples.size else None


def _replay_challenge(
    paths: _Paths, durations: _Ints, daily: _DailyInputs, steps: tuple[ChallengeStep, ...]
) -> _ChallengeResult:
    n_paths = durations.size
    entrants = np.arange(n_paths, dtype=np.intp)
    offsets = np.zeros(n_paths, dtype=np.intp)
    incomplete = np.zeros(n_paths, dtype=np.bool_)
    phases: list[PhaseSummary] = []
    for step, min_ages in zip(steps, daily.min_holding_days, strict=True):
        summary, entrants, offsets = _challenge_step(
            paths, daily, step, min_ages, entrants, offsets, durations, incomplete
        )
        phases.append(summary)
    return _ChallengeResult(tuple(phases), entrants, offsets, incomplete)


def _challenge_step(
    paths: _Paths,
    daily: _DailyInputs,
    step: ChallengeStep,
    min_ages: _Ints | None,
    entrants: _Ints,
    offsets: _Ints,
    durations: _Ints,
    incomplete: _Bools,
) -> tuple[PhaseSummary, _Ints, _Ints]:
    n = entrants.size
    available = durations[entrants] - offsets
    running = np.ones(n, dtype=np.bool_)
    profit = np.zeros(n, dtype=np.float64)
    peak = np.zeros_like(profit)
    best_day = np.zeros_like(profit)
    qdays = np.zeros(n, dtype=np.intp)
    days_to_pass = np.zeros_like(qdays)
    failures = np.zeros(n, dtype=np.uint8)
    blocks = np.zeros_like(failures)
    for age in range(min(step.max_days, int(available.max(initial=0)))):
        local = np.flatnonzero(running & (available > age))
        if not local.size:
            break
        active = entrants[local]
        rows = paths.rows(active, offsets[local] + age)
        incomplete[active] |= daily.incomplete[rows]
        prev = profit[local]
        causes = _drawdown_causes(
            prev,
            peak[local],
            daily.worst[rows],
            step.daily_dd_limit,
            step.max_dd_limit,
            step.max_dd_mode,
        )
        safe = causes == 0
        pnl = (1.0 + prev) * daily.returns[rows]
        close = prev + pnl
        profit[local] = close
        if step.max_dd_mode == "trailing_eod":
            peak[local] = np.maximum(peak[local], close)
        if min_ages is not None:
            qdays[local] += min_ages[rows] <= age
        qday_block = qdays[local] < step.qualifying_days_required
        consistency_block = np.zeros(local.size, dtype=np.bool_)
        if step.consistency_best_day_cap is not None:
            best_day[local] = np.maximum(best_day[local], pnl)
            consistency_block = best_day[local] > (step.consistency_best_day_cap + _EPS) * close
        at_target = safe & (close > 0.0) & (close >= step.profit_target - _EPS)
        blocks[local] |= (at_target & qday_block).astype(np.uint8) * _QDAY
        blocks[local] |= (at_target & consistency_block).astype(np.uint8) * _CONSISTENCY
        passed = at_target & ~qday_block & ~consistency_block
        days_to_pass[local[passed]] = age + 1
        if age + 1 == step.max_days:
            causes[safe & ~passed] = _TIMEOUT
        failures[local] = causes
        running[local] = (causes == 0) & ~passed
    passed_mask = days_to_pass > 0
    passes = int(np.count_nonzero(passed_mask))
    failure_counts = _failure_counts(failures)
    unresolved_blocks = np.bincount(blocks[~passed_mask], minlength=_BOTH_BLOCKS + 1)
    censored = n - passes - failure_counts.total
    phase_summary = PhaseSummary(
        entered=n,
        passed=passes,
        censored=censored,
        failures=failure_counts,
        target_blocked=TargetBlockCounts(
            qday_only=int(unresolved_blocks[_QDAY]),
            consistency_only=int(unresolved_blocks[_CONSISTENCY]),
            both=int(unresolved_blocks[_BOTH_BLOCKS]),
        ),
        median_days_to_pass=_median(days_to_pass[passed_mask]),
        p_pass_conditional=_ratio(passes, n),
        p_pass_total=_ratio(passes, durations.size),
        p_pass_resolved=_ratio(passes, n - censored),
    )
    # The next phase observes the record after the successful EOD, with fresh state.
    return phase_summary, entrants[passed_mask], offsets[passed_mask] + days_to_pass[passed_mask]


def historical_replay(
    records: Sequence[DailyPropRecord], profile: PropProfile, mode: QDayMode
) -> ReplaySummary:
    """Replay one challenge attempt at every start, with right-edge censoring.

    Use the full consecutive suffix, with a separate deadline for each challenge
    phase but no combined horizon. Pass probabilities use all starts/entrants
    (including censors) unless marked ``resolved``. ``no_qday_constraint`` drops
    only the fragment notional minimum, not the qualifying-day count or P&L test.
    Incomplete flags count paths that consulted such records before stopping.
    """
    paths = _Paths(len(records))
    daily = _daily_inputs(records, profile.steps, mode, haircut=0.0)
    challenge = _replay_challenge(paths, paths.durations(), daily, profile.steps)
    funded = challenge.funded_paths.size
    return ReplaySummary(
        n_starts=len(records),
        phase1=challenge.phases[0],
        phase2=challenge.phases[1] if len(challenge.phases) == 2 else None,
        funded_paths=funded,
        p_funded=_ratio(funded, len(records)),
        median_days_to_funded=_median(challenge.funded_after),
        incomplete_paths=int(np.count_nonzero(challenge.incomplete)),
    )


def _ladder_targets(
    profile: PropProfile, next_profile: PropProfile | None, n_funded: int
) -> tuple[_LadderTarget, ...]:
    if next_profile is None:
        return ()
    our_fees = profile.challenge_fee_usd + profile.activation_fee_usd
    targets: list[_LadderTarget] = []
    for attempts in (2, 3):
        budget = attempts * next_profile.challenge_fee_usd + next_profile.activation_fee_usd
        needed = budget + our_fees
        count_at_reach = np.full(n_funded, 0 if needed == 0.0 else -1, dtype=np.intp)
        targets.append(_LadderTarget(attempts, budget, needed, count_at_reach))
    return tuple(targets)


def _refund(profile: PropProfile) -> float:
    return profile.challenge_fee_usd if profile.fee_refunded_on_first_payout else 0.0


def _replay_funded(
    paths: _Paths,
    durations: _Ints,
    daily: _DailyInputs,
    challenge: _ChallengeResult,
    profile: PropProfile,
    next_profile: PropProfile | None,
) -> _FundedResult:
    """Scale by prior EOD throttle, then check observed exposure and loss before payout."""
    n = challenge.funded_paths.size
    available = durations[challenge.funded_paths] - challenge.funded_after
    rules = profile.funded
    exposure_limit = min(rules.max_open_notional_mult, rules.max_margin_pct * rules.margin_leverage)
    cash_per_profit = profile.account_size_usd * profile.payout_split
    refund = _refund(profile)
    ladder = _ladder_targets(profile, next_profile, n)
    payout_count = np.zeros(n, dtype=np.intp)
    first_payout_day = np.zeros_like(payout_count)
    paid_cash = np.zeros(n, dtype=np.float64)
    profit = np.zeros_like(paid_cash)
    peak = np.zeros_like(paid_cash)
    throttled = np.zeros(n, dtype=np.bool_)
    failures = np.zeros(n, dtype=np.uint8)
    for age in range(int(available.max(initial=0))):
        local = np.flatnonzero((failures == 0) & (available > age))
        if not local.size:
            break
        active = challenge.funded_paths[local]
        day = challenge.funded_after[local] + age
        rows = paths.rows(active, day)
        challenge.incomplete[active] |= daily.incomplete[rows]
        scale = np.where(throttled[local], rules.funded_dd_throttle_scale, 1.0)
        prev = profit[local]
        causes = _drawdown_causes(
            prev,
            peak[local],
            daily.worst[rows] * scale,
            rules.daily_dd_limit,
            rules.max_dd_limit,
            rules.max_dd_mode,
        )
        # This is an ex-post breach check, never a sizing input for this session.
        exposure = daily.gross[rows] * scale > exposure_limit + _EPS
        causes |= exposure.astype(np.uint8) * _EXPOSURE_BIT
        failures[local] = causes
        close = prev + (1.0 + prev) * daily.returns[rows] * scale
        new_peak = np.maximum(peak[local], close)
        profit[local] = close
        peak[local] = new_peak
        drawdown = (new_peak - close) / (1.0 + new_peak)
        throttled[local] = np.where(
            throttled[local],
            drawdown > rules.funded_dd_throttle_release + _EPS,
            drawdown >= rules.funded_dd_throttle_trigger - _EPS,
        )
        payout = np.minimum(close, rules.payout_cap_pct) * cash_per_profit
        pay = (
            (causes == 0)
            & (close >= rules.auto_harvest_trigger_pct - _EPS)
            & (payout > 0.0)
            & (payout >= profile.min_payout_usd - _USD_EPS)
        )
        if not pay.any():
            continue
        paid = local[pay]
        first = payout_count[paid] == 0
        first_payout_day[paid[first]] = day[pay][first] + 1
        paid_cash[paid] += payout[pay]
        payout_count[paid] += 1
        # All paths in this subset have now earned any one-time entry refund.
        for target in ladder:
            reached = (target.count_at_reach[paid] < 0) & (
                paid_cash[paid] + refund >= target.paid_cash_required - _USD_EPS
            )
            target.count_at_reach[paid[reached]] = payout_count[paid[reached]]
        # Profit beyond the paid cap is not carried into the new cycle. No attempt
        # or activation fees are assessed on this reset.
        profit[paid] = 0.0
        peak[paid] = 0.0
        throttled[paid] = False
    return _FundedResult(payout_count, paid_cash, first_payout_day, failures, ladder)


def _ladder_summary(target: _LadderTarget, profile: PropProfile, n_paths: int) -> LadderSummary:
    reached = target.count_at_reach >= 0
    hits = int(np.count_nonzero(reached))
    best_payout = profile.account_size_usd * profile.payout_split * profile.funded.payout_cap_pct
    theoretical: int | None = None
    if target.paid_cash_required == 0.0:
        theoretical = 0
    elif best_payout > 0.0 and best_payout >= profile.min_payout_usd - _USD_EPS:
        theoretical = max(
            1, ceil((target.paid_cash_required - _refund(profile) - _USD_EPS) / best_payout)
        )
    return LadderSummary(
        next_attempts=target.attempts,
        budget_usd=target.budget_usd,
        reached_paths=hits,
        p_reach_given_funded=_ratio(hits, reached.size),
        p_reach=hits / n_paths,
        median_payout_count_to_budget=_median(target.count_at_reach[reached]),
        theoretical_min_payout_count=theoretical,
    )


def _p95_attempts(p_funded: float) -> int | None:
    if p_funded == 0.0:
        return None
    return 1 if p_funded >= 0.95 else ceil(log(0.05) / log1p(-p_funded))


def monte_carlo(
    records: Sequence[DailyPropRecord],
    profile: PropProfile,
    mode: QDayMode,
    *,
    haircut: float,
    indices: _IndexInput | None = None,
    next_profile: PropProfile | None = None,
) -> MonteCarloSummary:
    """Replay challenge and funded days on common sampled paths, not IID daily returns.

    A supplied integer matrix selects the path count and may shorten the profile's
    horizon. A challenge unpassed when the combined horizon ends is recorded as
    censored unless the phase actually reached a terminal rule or deadline.

    Funded sizing uses the prior EOD throttle. EOD equity loss from the cycle peak
    as a fraction of that peak sets the next throttle state. Scaled observed gross
    above either funded cap is a breach, not a retroactive resize. Successful
    auto-harvest resets the account, high-water mark, and throttle to the nominal
    starting state; profit above the cap is discarded, with no residual buffer.
    """
    if not records:
        raise ValueError("monte_carlo requires at least one daily record")
    rules = profile.monte_carlo
    daily = _daily_inputs(records, profile.steps, mode, haircut)
    if indices is None:
        indices = stationary_block_indices(
            len(records), rules.n_paths, rules.horizon_days, rules.mean_block_days, rules.seed
        )
    else:
        if indices.ndim != 2 or not indices.size or indices.dtype.kind not in "iu":
            raise ValueError("indices must be a nonempty 2-D integer matrix")
        if indices.shape[1] > rules.horizon_days:
            raise ValueError("indices exceed the profile's combined horizon")
        if int(indices.min()) < 0 or int(indices.max()) >= len(records):
            raise ValueError("indices must reference existing daily records")
    paths = _Paths(len(records), indices)
    durations = paths.durations()
    challenge = _replay_challenge(paths, durations, daily, profile.steps)
    funded = _replay_funded(paths, durations, daily, challenge, profile, next_profile)
    n_paths = durations.size
    n_funded = challenge.funded_paths.size
    p_funded = n_funded / n_paths
    paid = funded.payout_count > 0
    n_paid = int(np.count_nonzero(paid))
    p_payout_given_funded = _ratio(n_paid, n_funded)
    mean_paid_cash = float(funded.paid_cash.mean()) if n_funded else None
    mean_refund = (
        p_payout_given_funded * _refund(profile) if p_payout_given_funded is not None else None
    )
    entry_fee = profile.challenge_fee_usd
    activation_fee = profile.activation_fee_usd
    ev = p_funded * ((mean_paid_cash or 0.0) + (mean_refund or 0.0) - activation_fee) - entry_fee
    # Precision conditional on this empirical bootstrap, not parameter/model uncertainty.
    attempt_cash = np.full(n_paths, -entry_fee, dtype=np.float64)
    attempt_cash[challenge.funded_paths] += (
        funded.paid_cash + paid * _refund(profile) - activation_fee
    )
    ev_mc_se = float(attempt_cash.std(ddof=1) / np.sqrt(n_paths)) if n_paths > 1 else None
    attempts_p95 = _p95_attempts(p_funded)
    entry_fees_p95 = None if attempts_p95 is None else attempts_p95 * entry_fee
    return MonteCarloSummary(
        n_paths=n_paths,
        horizon_days=indices.shape[1],
        haircut=haircut,
        drift_removed_per_day=daily.drift_removed,
        phase1=challenge.phases[0],
        phase2=challenge.phases[1] if len(challenge.phases) == 2 else None,
        funded_paths=n_funded,
        p_funded=p_funded,
        median_days_to_funded=_median(challenge.funded_after),
        incomplete_paths=int(np.count_nonzero(challenge.incomplete)),
        funded_failures=_failure_counts(funded.failures),
        paid_paths=n_paid,
        p_payout_given_funded=p_payout_given_funded,
        p_payout=n_paid / n_paths,
        expected_payout_count_given_funded=float(funded.payout_count.mean()) if n_funded else None,
        expected_net_payout_usd_given_funded=mean_paid_cash,
        expected_refund_usd_given_funded=mean_refund,
        median_days_to_first_payout=_median(funded.first_payout_day[paid]),
        ev_usd=ev,
        ev_mc_standard_error_usd=ev_mc_se,
        roi=ev / entry_fee if entry_fee else None,
        p_three_fail=(1.0 - p_funded) ** 3,
        p95_challenge_fees_until_funded_usd=entry_fees_p95,
        p95_fees_until_funded_usd=None
        if entry_fees_p95 is None
        else entry_fees_p95 + activation_fee,
        ladder=tuple(_ladder_summary(target, profile, n_paths) for target in funded.ladder),
    )
