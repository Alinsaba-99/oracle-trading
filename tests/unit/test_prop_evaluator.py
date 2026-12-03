"""Synthetic vectors for the prop challenge and payout state machines."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import numpy as np
import numpy.typing as npt
import pytest

from analytics.qualification.prop_evaluator import (
    FailureCounts,
    TargetBlockCounts,
    historical_replay,
    monte_carlo,
    stationary_block_indices,
)
from analytics.qualification.prop_guard import ClosedTrade, DailyPropRecord
from analytics.qualification.prop_profiles import (
    ChallengeStep,
    FundedRules,
    MonteCarloRules,
    PropProfile,
)


def _step(**overrides: object) -> ChallengeStep:
    return ChallengeStep.model_validate(
        {
            "profit_target": 0.03,
            "daily_dd_limit": 0.05,
            "max_dd_limit": 0.10,
            "max_dd_mode": "static",
            **overrides,
        }
    )


def _funded(**overrides: object) -> FundedRules:
    return FundedRules.model_validate(
        {"daily_dd_limit": 0.05, "max_dd_limit": 0.08, "max_dd_mode": "trailing_eod", **overrides}
    )


def _profile(*steps: ChallengeStep, **overrides: object) -> PropProfile:
    return PropProfile.model_validate(
        {
            "profile_id": "synthetic",
            "account_size_usd": 10_000.0,
            "challenge_fee_usd": 100.0,
            "activation_fee_usd": 20.0,
            "fee_refunded_on_first_payout": True,
            "payout_split": 0.80,
            "min_payout_usd": 50.0,
            "steps": steps or (_step(),),
            "funded": _funded(),
            **overrides,
        }
    )


def _day(
    index: int,
    net: float,
    *,
    low: float | None = None,
    gross: float = 0.0,
    closures: tuple[ClosedTrade, ...] = (),
    complete: bool = True,
) -> DailyPropRecord:
    return DailyPropRecord(
        day=date(2024, 1, 1) + timedelta(days=index),
        net_return=net,
        worst_1h_dd=min(net, 0.0) if low is None else low,
        max_gross=gross,
        closures=closures,
        intrabar_complete=complete,
    )


def _indices(*paths: list[int]) -> npt.NDArray[np.intp]:
    return np.asarray(paths, dtype=np.intp)


def test_historical_phase_rates_expose_right_edge_and_next_day_reset() -> None:
    records = [_day(i, 0.04) for i in range(3)]
    profile = _profile(_step(profit_target=0.05), _step(profit_target=0.04))
    result = historical_replay(records, profile, "strict_hyro")
    p1, p2 = result.phase1, result.phase2
    assert result.n_starts == 3
    assert p2 is not None
    assert (p1.entered, p1.passed, p1.censored) == (3, 2, 1)
    assert (p2.entered, p2.passed, p2.censored) == (2, 1, 1)
    assert p1.failures.total == p2.failures.total == 0
    assert p1.p_pass_conditional == p1.p_pass_total == pytest.approx(2 / 3)
    assert p2.p_pass_conditional == 0.5
    assert p2.p_pass_total == result.p_funded == pytest.approx(1 / 3)
    assert p1.p_pass_resolved == p2.p_pass_resolved == 1.0
    assert (p1.median_days_to_pass, p2.median_days_to_pass) == (2.0, 1.0)
    assert (result.funded_paths, result.median_days_to_funded) == (1, 3.0)


def test_historical_uses_full_suffix_but_mc_caps_combined_calendar_time() -> None:
    records = [_day(i, 0.03 if i >= 364 else 0.0) for i in range(366)]
    profile = _profile(_step(), _step())
    actual = historical_replay(records, profile, "strict_hyro")
    assert (actual.phase1.passed, actual.funded_paths) == (366, 365)
    assert actual.phase2 is not None and actual.phase2.censored == 1

    modeled = monte_carlo(
        records, profile, "strict_hyro", haircut=0.0, indices=_indices(list(range(365)))
    )
    assert modeled.phase1.median_days_to_pass == 365.0
    assert modeled.phase2 is not None
    assert (modeled.phase2.entered, modeled.phase2.censored, modeled.funded_paths) == (1, 1, 0)
    assert modeled.phase2.failures.timeout == 0


def test_breach_takes_precedence_over_pass_and_timeout_and_includes_equality() -> None:
    records = [
        _day(0, 0.20, low=-0.04),
        _day(1, 0.20, low=-0.06),
        _day(2, 0.00),
        _day(3, 0.20, low=-0.04 + 1e-9),
    ]
    profile = _profile(_step(daily_dd_limit=0.04, max_dd_limit=0.06, max_days=1))
    result = historical_replay(records, profile, "strict_hyro")
    assert result.phase2 is None
    assert result.phase1.passed == 1
    assert result.phase1.failures == FailureCounts(1, 0, 1, 1, 0, 0)
    assert result.phase1.censored == 0
    assert result.phase1.target_blocked == TargetBlockCounts(0, 0, 0)


def test_trailing_max_uses_prior_peak_and_checks_close_if_hourly_low_omits_it() -> None:
    records = [_day(0, 0.10), _day(1, 0.20, low=-0.06), _day(2, -0.06, low=0.0)]
    trailing = _profile(
        _step(
            profit_target=0.20, daily_dd_limit=0.10, max_dd_limit=0.06, max_dd_mode="trailing_eod"
        )
    )
    static = trailing.model_copy(
        update={"steps": (trailing.steps[0].model_copy(update={"max_dd_mode": "static"}),)}
    )
    a = historical_replay(records, trailing, "strict_hyro")
    b = historical_replay(records, static, "strict_hyro")
    assert (a.phase1.passed, a.phase1.failures.max_dd) == (0, 3)
    assert (b.phase1.passed, b.phase1.failures.max_dd) == (1, 2)
    # A $0.06 loss per nominal dollar is smaller than 6% of the 1.10 EOD peak.
    under_limit = [records[0], replace(records[1], worst_1h_dd=-0.06 / 1.10)]
    assert historical_replay(under_limit, trailing, "strict_hyro").phase1.passed == 2


def test_qday_modes_only_drop_size_and_count_magnitude_of_net_pnl() -> None:
    hit = ClosedTrade(0.05, -0.01, 0)
    small = ClosedTrade(0.049, 0.01, 0)
    weak = ClosedTrade(0.08, 0.0099, 0)
    records = [
        _day(0, 0.03, closures=(hit, hit)),
        _day(1, 0.0, closures=(weak, small)),
        _day(2, 0.0, closures=(replace(hit, holding_days=2),)),
        _day(3, 0.0, closures=(replace(hit, holding_days=3),)),
    ]
    profile = _profile(_step(qualifying_days_required=4, max_days=4))
    strict = historical_replay(records, profile, "strict_hyro").phase1
    relaxed = historical_replay(records, profile, "no_qday_constraint").phase1
    assert (strict.passed, strict.failures.timeout, strict.target_blocked.qday_only) == (0, 1, 1)
    assert (relaxed.passed, relaxed.median_days_to_pass) == (1, 4.0)
    # Two good closures on day one are not two days; within a session fragments
    # are not aggregated and none of the remaining day-two fragments qualifies.
    records[1] = replace(records[1], closures=(weak, replace(weak, notional_pct=0.049)))
    assert historical_replay(records, profile, "no_qday_constraint").phase1.passed == 0


def test_qualifying_trade_cannot_predate_current_phase_even_on_bootstrap() -> None:
    closure = ClosedTrade(0.05, 0.01, holding_days=1)
    records = [
        _day(0, 0.03, closures=(replace(closure, holding_days=0),)),
        _day(1, 0.03, closures=(closure,)),
        _day(2, 0.0, closures=(closure,)),
    ]
    step = _step(qualifying_days_required=1)
    profile = _profile(step, step)
    actual = historical_replay(records, profile, "strict_hyro")
    assert actual.phase2 is not None
    assert (actual.phase2.passed, actual.phase2.median_days_to_pass) == (1, 2.0)
    assert actual.median_days_to_funded == 3.0
    # Resample a close twice: the original holding length is used as a phase-age
    # proxy, not evidence that the same trade was stitched back together.
    replay = monte_carlo(records, profile, "strict_hyro", haircut=0.0, indices=_indices([0, 1, 1]))
    assert replay.phase2 is not None and replay.phase2.median_days_to_pass == 2.0


def test_target_blocks_distinguish_both_rules_and_exclude_eventual_pass() -> None:
    hit = (ClosedTrade(0.05, 0.01, 0),)
    records = [
        _day(0, 0.04),
        _day(1, 0.015, closures=hit),
        _day(2, 0.06, closures=hit),
        _day(3, 0.10),
        _day(4, 0.05, closures=hit),
        _day(5, 0.0),
    ]
    profile = _profile(
        _step(
            profit_target=0.05, qualifying_days_required=2, consistency_best_day_cap=0.6, max_days=2
        )
    )
    result = monte_carlo(
        records,
        profile,
        "strict_hyro",
        haircut=0.0,
        indices=_indices([0, 0], [1, 2], [3, 5], [4, 4]),
    )
    assert result.phase1.failures.timeout == 3
    assert result.phase1.passed == 1
    assert result.phase1.target_blocked == TargetBlockCounts(1, 1, 1)
    partial = historical_replay([_day(0, 0.10)], profile, "strict_hyro").phase1
    assert partial.censored == partial.target_blocked.both == 1
    assert partial.p_pass_resolved is None


def test_consistency_uses_cash_profit_per_day_and_net_account_profit() -> None:
    cap = _profile(_step(profit_target=0.08, consistency_best_day_cap=0.5, max_days=2))
    # With equal fractional returns, the second day's cash profit is larger.
    uneven = historical_replay([_day(0, 0.0625), _day(1, 0.0625)], cap, "strict_hyro").phase1
    assert uneven.passed == 0 and uneven.target_blocked.consistency_only == 1
    equal = historical_replay([_day(0, 0.0625), _day(1, 1 / 17)], cap, "strict_hyro").phase1
    assert equal.passed == 1  # each day earns precisely 6.25% of the initial balance

    net_cap = _profile(_step(profit_target=0.075, consistency_best_day_cap=0.70, max_days=3))
    with_loss = historical_replay(
        [_day(0, 0.07), _day(1, -0.03), _day(2, 0.04)], net_cap, "strict_hyro"
    ).phase1
    assert with_loss.passed == 0 and with_loss.target_blocked.consistency_only == 1


def test_haircut_uses_positive_full_history_mean_and_lowers_intraday_bound() -> None:
    records = [_day(0, 0.04, low=-0.035), _day(1, 0.08)]
    profile = _profile(_step(profit_target=0.02))
    indices = _indices([0])  # mean must include the unsampled second record
    raw = monte_carlo(records, profile, "strict_hyro", haircut=0.0, indices=indices)
    cut = monte_carlo(records, profile, "strict_hyro", haircut=0.25, indices=indices)
    assert raw.funded_paths == 1
    assert cut.drift_removed_per_day == pytest.approx(0.015)
    assert cut.funded_paths == 0 and cut.phase1.failures.daily_dd == 1
    assert cut.p95_fees_until_funded_usd is None
    assert cut.p95_challenge_fees_until_funded_usd is None
    assert cut.expected_refund_usd_given_funded is None
    assert cut.p_three_fail == 1.0 and cut.expected_payout_count_given_funded is None
    assert (cut.ev_usd, cut.roi) == (-100, -1.0)
    assert np.array_equal(indices, _indices([0]))

    negative = [_day(0, -0.04), _day(1, 0.03)]
    cut_negative = monte_carlo(negative, profile, "strict_hyro", haircut=1.0, indices=_indices([1]))
    assert (cut_negative.drift_removed_per_day, cut_negative.funded_paths) == (0.0, 1)


@pytest.mark.parametrize("refund", [False, True])
def test_mc_economics_charge_activation_without_payout_and_refund_once(refund: bool) -> None:
    records = [
        _day(0, 0.03),
        _day(1, 0.10),
        _day(2, 0.046),
        _day(3, 0.003),
        _day(4, 0.09, low=-0.05),
        _day(5, 0.0),
        _day(6, -0.05),
    ]
    result = monte_carlo(
        records,
        _profile(fee_refunded_on_first_payout=refund),
        "strict_hyro",
        haircut=0.0,
        indices=_indices([0, 1, 2, 3, 4], [5, 5, 5, 5, 0], [6, 1, 1, 1, 1]),
    )
    # First payout capped at $400; its excess is discarded. Peak reset also
    # lets the next cycle survive. The last day violates DD before harvesting.
    cash = 400.0 + (0.046 + 1.046 * 0.003) * 8_000
    refund_cash = 100.0 * refund
    expected_fees = 100.0 + 20.0 * (2 / 3)
    assert result.phase2 is None and result.funded_paths == 2
    assert result.p_funded == pytest.approx(2 / 3)
    assert result.funded_failures.daily_dd == 1
    assert result.paid_paths == 1
    assert result.p_payout_given_funded == 0.5
    assert result.p_payout == pytest.approx(1 / 3)
    assert result.expected_payout_count_given_funded == 1.0
    assert result.expected_net_payout_usd_given_funded == pytest.approx(cash / 2)
    assert result.median_days_to_first_payout == 2.0
    assert result.expected_refund_usd_given_funded == refund_cash / 2
    assert result.ev_usd == pytest.approx((cash + refund_cash) / 3 - expected_fees)
    attempt_cash = [cash + refund_cash - 120.0, -120.0, -100.0]
    assert result.ev_mc_standard_error_usd == pytest.approx(
        np.std(attempt_cash, ddof=1) / np.sqrt(3)
    )
    assert result.roi == pytest.approx(((cash + refund_cash) / 3 - expected_fees) / 100.0)
    assert result.p_three_fail == pytest.approx((1 / 3) ** 3)
    assert result.p95_challenge_fees_until_funded_usd == 300.0
    assert result.p95_fees_until_funded_usd == 320.0
    assert result.ladder == ()


def test_zero_entry_fee_keeps_roi_undefined_even_with_activation() -> None:
    records = [_day(0, 0.03)]
    profile = _profile(challenge_fee_usd=0.0)
    result = monte_carlo(records, profile, "strict_hyro", haircut=0.0, indices=_indices([0]))
    assert result.p_funded == 1.0
    assert (result.ev_usd, result.roi) == (-20.0, None)
    assert result.expected_refund_usd_given_funded == 0.0
    assert result.p95_challenge_fees_until_funded_usd == 0.0
    assert result.p95_fees_until_funded_usd == 20.0


@pytest.mark.parametrize(
    ("minimum", "payout_day", "trader_cash"),
    [(388.0, 2.0, 388.0), (400.0, 3.0, 400.0), (400.01, None, 0.0)],
)
def test_min_payout_applies_to_capped_share_before_refund(
    minimum: float, payout_day: float | None, trader_cash: float
) -> None:
    records = [_day(0, 0.03), _day(1, 0.0485), _day(2, 0.002)]
    profile = _profile(min_payout_usd=minimum)
    result = monte_carlo(
        records,
        profile,
        "strict_hyro",
        haircut=0.0,
        indices=_indices([0, 1, 2]),
        next_profile=_profile(),
    )
    assert result.median_days_to_first_payout == payout_day
    assert result.expected_net_payout_usd_given_funded == pytest.approx(trader_cash)
    assert result.expected_refund_usd_given_funded == (100.0 if payout_day is not None else 0.0)
    if payout_day is None:
        assert result.ev_usd == -120.0
        assert all(goal.theoretical_min_payout_count is None for goal in result.ladder)


@pytest.mark.parametrize(("gross_cap", "margin_pct"), [(2.0, 0.15), (1.5, 0.25)])
def test_funded_exposure_is_a_breach_not_retroactive_resizing(
    gross_cap: float, margin_pct: float
) -> None:
    records = [
        _day(0, 0.03, gross=3.0),
        _day(1, 0.10, gross=1.5),
        replace(_day(2, 0.10, gross=1.49), max_marked_gross=1.50001),
        _day(3, 0.10, low=-0.05, gross=1.50001),
    ]
    profile = _profile(funded=_funded(max_open_notional_mult=gross_cap, max_margin_pct=margin_pct))
    result = monte_carlo(
        records, profile, "strict_hyro", haircut=0.0, indices=_indices([0, 1], [0, 2], [0, 3])
    )
    assert result.funded_paths == 3 and result.paid_paths == 1
    assert result.funded_failures == FailureCounts(0, 0, 0, 0, 1, 1)


def test_funded_throttle_scales_next_day_only_and_releases_at_threshold() -> None:
    profile = _profile(funded=_funded(max_margin_pct=0.15))
    records = [
        _day(0, 0.03),
        _day(1, -0.04),
        _day(2, 2 * (0.98 / 0.96 - 1), low=-0.07, gross=3.0),
        _day(3, 0.08, gross=1.5),
    ]
    result = monte_carlo(
        records, profile, "strict_hyro", haircut=0.0, indices=_indices([0, 1, 2, 3])
    )
    # Exact trigger at day-2 close: next day raw low and gross would breach,
    # but scaled values do not. Exact release at -2% permits day 4's payout.
    assert result.funded_failures.total == 0
    assert result.median_days_to_first_payout == 4.0
    assert result.expected_net_payout_usd_given_funded == pytest.approx(400.0)


def test_throttle_observes_cycle_peak_and_stays_on_between_trigger_and_release() -> None:
    funded = _funded(daily_dd_limit=0.08, max_dd_limit=0.14, max_margin_pct=0.15)
    records = [
        _day(0, 0.03),
        _day(1, 0.03, low=-0.045),  # recover to a new EOD peak; no throttle yet
        _day(2, -0.05),  # below nominal by 2.15%, but down 5% from the cycle peak
        _day(3, 2.0 * (0.97 / 0.95 - 1.0), gross=3.0),  # recover to 3% below peak
        _day(4, 0.11, low=-0.11, gross=3.0),  # must still use 0.5x
    ]
    result = monte_carlo(
        records,
        _profile(funded=funded),
        "strict_hyro",
        haircut=0.0,
        indices=_indices([0, 1, 2, 3, 4]),
    )
    assert result.funded_failures.total == 0
    assert result.median_days_to_first_payout == 5.0


def test_ladder_uses_realized_variable_cash_and_first_attainment() -> None:
    records = [_day(0, 0.03), _day(1, 0.06), _day(2, 0.0485), _day(3, 0.0), _day(4, -0.05)]
    result = monte_carlo(
        records,
        _profile(),
        "no_qday_constraint",
        haircut=0.0,
        indices=_indices([0, 1, 1, 3], [0, 2, 2, 2], [0, 2, 2, 3], [4, 1, 1, 1]),
        next_profile=_profile(challenge_fee_usd=200.0, activation_fee_usd=380.0),
    )
    two, three = result.ladder
    assert (two.next_attempts, two.budget_usd) == (2, 780.0)
    assert (three.next_attempts, three.budget_usd) == (3, 980.0)
    assert (two.reached_paths, two.p_reach, two.p_reach_given_funded) == (2, 0.5, 2 / 3)
    assert (three.reached_paths, three.p_reach, three.p_reach_given_funded) == (1, 0.25, 1 / 3)
    assert (two.median_payout_count_to_budget, three.median_payout_count_to_budget) == (2.5, 3.0)
    assert (two.theoretical_min_payout_count, three.theoretical_min_payout_count) == (2, 3)


def test_incomplete_observations_flag_consuming_paths_not_breaches() -> None:
    records = [_day(0, 0.03), _day(1, 0.06, complete=False), _day(2, -0.05)]
    actual = historical_replay(records, _profile(), "strict_hyro")
    modeled = monte_carlo(
        records, _profile(), "strict_hyro", haircut=0.0, indices=_indices([0, 1], [2, 1])
    )
    assert (actual.incomplete_paths, actual.phase1.passed, actual.phase1.failures.total) == (
        1,
        2,
        1,
    )
    assert (modeled.incomplete_paths, modeled.paid_paths, modeled.funded_failures.total) == (
        1,
        1,
        0,
    )


def test_bootstrap_seed_restart_and_circular_continuation() -> None:
    indices = stationary_block_indices(31, 200, 64, 8.0, 17)
    assert indices.shape == (200, 64)
    assert np.array_equal(indices, stationary_block_indices(31, 200, 64, 8.0, 17))
    assert not np.array_equal(indices, stationary_block_indices(31, 200, 64, 8.0, 18))
    assert indices.min() == 0 and indices.max() == 30
    continuation = indices[:, 1:] == (indices[:, :-1] + 1) % 31
    assert float(continuation.mean()) == pytest.approx(7 / 8 + 1 / (8 * 31), abs=0.02)
    wrapped = stationary_block_indices(3, 10, 8, 1e20, 17)
    assert np.all(wrapped[:, 1:] == (wrapped[:, :-1] + 1) % 3)
    iid = stationary_block_indices(31, 200, 64, 1.0, 17)
    assert float((iid[:, 1:] == (iid[:, :-1] + 1) % 31).mean()) == pytest.approx(1 / 31, abs=0.015)
    assert np.all(stationary_block_indices(1, 3, 5, 2.0, 0) == 0)


def test_default_mc_paths_match_precomputed_indices() -> None:
    records = [_day(0, 0.03), _day(1, 0.049), _day(2, -0.05)]
    profile = _profile(monte_carlo=MonteCarloRules(n_paths=8, horizon_days=4, seed=13))
    shared = stationary_block_indices(3, 8, 4, profile.monte_carlo.mean_block_days, 13)
    assert monte_carlo(records, profile, "strict_hyro", haircut=0.2) == monte_carlo(
        records, profile, "strict_hyro", haircut=0.2, indices=shared
    )


def test_empty_and_nonconsecutive_observations_are_not_success() -> None:
    empty = historical_replay([], _profile(), "strict_hyro")
    assert empty.p_funded is None and empty.phase1.p_pass_total is None
    with pytest.raises(ValueError, match="at least one"):
        monte_carlo([], _profile(), "strict_hyro", haircut=0.0)
    with pytest.raises(ValueError, match="consecutive"):
        historical_replay([_day(0, 0.0), _day(2, 0.0)], _profile(), "strict_hyro")
    with pytest.raises(ValueError, match="invalid daily"):
        historical_replay([_day(0, 0.0, low=float("nan"))], _profile(), "strict_hyro")
    with pytest.raises(ValueError, match="haircut must be"):
        monte_carlo([_day(0, 0.03)], _profile(), "strict_hyro", haircut=1.01)


@pytest.mark.parametrize(
    ("indices", "error"),
    [
        (np.asarray([0]), "2-D"),
        (np.empty((0, 1)), "2-D"),
        (np.asarray([[0.0]]), "2-D"),
        (np.asarray([[-1]]), "existing"),
        (np.asarray([[1]], dtype=np.uint8), "existing"),
        (np.zeros((1, 366), dtype=np.intp), "combined horizon"),
    ],
)
def test_mc_rejects_invalid_common_samples(indices: npt.NDArray[Any], error: str) -> None:
    with pytest.raises(ValueError, match=error):
        monte_carlo([_day(0, 0.03)], _profile(), "strict_hyro", haircut=0.0, indices=indices)
