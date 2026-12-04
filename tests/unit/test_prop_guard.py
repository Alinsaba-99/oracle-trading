from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from analytics.qualification.prop_guard import (
    PositionDecision,
    PropMarket,
    apply_position_guardrails,
    causal_daily_volatility,
    crash_cooldown_mask,
    simulate_with_prop_guard,
)
from analytics.qualification.prop_profiles import Guardrails, PropProfile, load_prop_profile
from analytics.research.crypto_families import Features, FundingAlignment
from analytics.research.loop import CostModel

_PROFILE_DIR = Path(__file__).resolve().parents[2] / "config/qualification/prop_profiles"
_BASE = CostModel(fee_bps=6.0, slippage_bps=2.0)
_STRESS = CostModel(fee_bps=12.0, slippage_bps=4.0)
_FREE = CostModel(fee_bps=0.0, slippage_bps=0.0)


def _profile() -> PropProfile:
    return load_prop_profile(_PROFILE_DIR / "hyrotrader_2step_micro_1k_template.json")


def _market(hours: int = 48, names: tuple[str, ...] = ("CRASH",)) -> PropMarket:
    start = np.datetime64("2024-01-01T00", "h")
    ts = start + np.arange(hours).astype("timedelta64[h]")
    shape = (hours, len(names))
    price = np.full(shape, 100.0)
    volume = np.ones(shape)
    hourly = Features(
        ts=ts,
        symbols=names,
        close=price,
        high=price.copy(),
        low=price.copy(),
        open=price.copy(),
        volume=volume,
        quote_volume=volume.copy(),
        funding=np.zeros(shape),
        listed=np.ones(shape, bool),
        bar_hours=1,
        funding_alignment=FundingAlignment(0, 0, 0, 0, 0.0),
        funding_known=np.ones(shape, bool),
    )
    dim = (hours // 4 - 1, len(names))
    return PropMarket(
        hourly=hourly,
        targets=np.full(dim, 0.05),
        eligible=np.ones(dim, bool),
        locked=np.zeros(dim, bool),
        pit_exit=np.zeros(dim, bool),
        daily_volatility=np.full(dim, 0.02),
        cooldown=np.zeros(dim, bool),
        max_net=0.05,
        max_gross=2.0,
        pit_liquidation_bps=0.0,
    )


def test_hyro_profiles_are_recursive_immutable_explicit_baselines() -> None:
    # The five frozen HyroTrader tiers are a different cohort from the FX profiles.
    profiles = [load_prop_profile(path) for path in sorted(_PROFILE_DIR.glob("hyrotrader_*.json"))]
    assert sorted((p.account_size_usd, p.challenge_fee_usd) for p in profiles) == [
        (1_000, 9),
        (5_000, 59),
        (25_000, 199),
        (50_000, 349),
        (100_000, 579),
    ]
    assert all(p.guardrails == Guardrails() and p.min_order_notional_usd == 10 for p in profiles)
    first = profiles[0]
    assert isinstance(first.steps, tuple) and isinstance(first.monte_carlo.haircuts, tuple)
    with pytest.raises(ValidationError, match="frozen_instance"):
        first.guardrails.max_single_weight = 0.07
    with pytest.raises(ValidationError, match="extra_forbidden"):
        PropProfile.model_validate({**first.model_dump(), "unexpected_fee": 5})
    with pytest.raises(ValidationError, match="finite_number"):
        PropProfile.model_validate({**first.model_dump(), "challenge_fee_usd": float("inf")})


def test_causal_vol_and_crash_exact_cooldown_on_crash_and_halt() -> None:
    price = np.full((220, 2), 100.0)
    price[6, 0] = 70.0
    halted = np.zeros_like(price, dtype=bool)
    halted[10:13, 1] = True
    rules = Guardrails()
    blocked = crash_cooldown_mask(price, halted, rules)
    np.testing.assert_array_equal(np.flatnonzero(blocked[:, 0]), np.arange(6, 48))
    np.testing.assert_array_equal(np.flatnonzero(blocked[:, 1]), np.arange(10, 52))
    original = causal_daily_volatility(price)
    assert np.isnan(original[59]).all()
    assert original[60, 0] > 0
    future = price.copy()
    future[100:] = 100 * np.exp(np.arange(120)[:, None] / -25.0)
    np.testing.assert_array_equal(causal_daily_volatility(future)[:100], original[:100])
    np.testing.assert_array_equal(crash_cooldown_mask(future, halted, rules)[:100], blocked[:100])


def test_weight_and_vol_caps_redistribute_proportionally_by_sign() -> None:
    desired = np.array([0.09, 0.02, 0.01, -0.06, -0.06])
    ready = np.ones_like(desired, dtype=bool)
    no = ~ready
    sigma = np.array([0.2, 0.04, 0.04, 0.04, 0.04])
    result = apply_position_guardrails(
        desired,
        previous=np.zeros_like(desired),
        eligible=ready,
        locked=no,
        cooldown=no,
        daily_volatility=sigma,
        rules=Guardrails(),
        equity_usd=1000,
    )
    np.testing.assert_allclose(result.weights, [0.02, 0.06, 0.04, -0.06, -0.06])
    assert not result.constraint_exception
    cooldown = no.copy()
    cooldown[4] = True
    risk = apply_position_guardrails(
        desired,
        previous=result.weights,
        eligible=ready,
        locked=no,
        cooldown=cooldown,
        daily_volatility=sigma,
        rules=Guardrails(),
        equity_usd=1000,
        max_gross=0.11,
        max_net=0.01,
    )
    w = risk.weights
    assert w[4] == 0
    assert abs(w.sum()) <= 0.01 + 1e-12 and np.abs(w).sum() <= 0.11 + 1e-12
    assert (np.abs(w) <= 0.06 + 1e-12).all() and (np.abs(w) * sigma <= 0.004 + 1e-12).all()


def test_minimum_gates_order_deltas_in_current_equity_not_existing_positions() -> None:
    desired = np.array([0.004, 0.04, -0.042, 0.023])
    old = np.array([0.0, 0.0, 0.0, 0.02])
    ready = np.ones(4, bool)

    def decide(equity: float) -> PositionDecision:
        return apply_position_guardrails(
            desired,
            equity_usd=equity,
            previous=old,
            eligible=ready,
            locked=~ready,
            cooldown=~ready,
            daily_volatility=np.full(4, 0.04),
            rules=Guardrails(),
            min_order_notional_usd=10.0,
        )

    micro = decide(1000)
    large = decide(5000)
    np.testing.assert_allclose(micro.weights, [0, 0.04, -0.042, 0.02])
    np.testing.assert_allclose(large.weights, desired)
    assert micro.orders_requested == 4 and micro.orders_truncated == 2
    assert micro.entry_orders_requested == 3 and micro.entry_orders_truncated == 1
    assert micro.notional_truncated_usd == pytest.approx(7)
    assert large.orders_truncated == 0


def test_locked_lot_is_not_erased_and_infeasible_cap_is_flagged() -> None:
    result = apply_position_guardrails(
        np.array([0.05, 0.0]),
        previous=np.array([0.07, 0.0]),
        eligible=np.array([False, True]),
        locked=np.array([True, False]),
        cooldown=np.array([True, False]),
        daily_volatility=np.array([0.5, 0.1]),
        rules=Guardrails(),
        equity_usd=1000,
    )
    np.testing.assert_array_equal(result.weights, [0.07, 0.0])
    assert result.constraint_exception


def test_subminimum_risk_trim_is_not_a_lost_order_or_full_liquidation() -> None:
    previous = np.array([0.061, -0.04])
    eligible = np.ones(2, dtype=bool)
    result = apply_position_guardrails(
        previous,
        previous=previous,
        eligible=eligible,
        locked=~eligible,
        cooldown=~eligible,
        daily_volatility=np.full(2, 0.05),
        rules=Guardrails(),
        equity_usd=1000,
        min_order_notional_usd=10,
        reduce_only=True,
    )
    np.testing.assert_allclose(result.weights, [0.06, -0.04])
    assert result.risk_floor_overrides == 1
    assert result.orders_truncated == 0 and result.notional_truncated_usd == 0
    assert not result.constraint_exception


def test_skipped_hedge_restores_net_with_reduce_only_fallback() -> None:
    result = apply_position_guardrails(
        np.array([0.055, -0.006]),
        previous=np.array([0.055, 0.0]),
        eligible=np.array([True, True]),
        locked=np.array([False, False]),
        cooldown=np.array([False, False]),
        daily_volatility=np.full(2, 0.05),
        rules=Guardrails(),
        equity_usd=1000,
        min_order_notional_usd=10,
    )
    np.testing.assert_allclose(result.weights, [0.05, 0.0])
    assert result.risk_floor_overrides == result.orders_truncated == 1
    assert result.notional_truncated_usd == pytest.approx(6)
    assert not result.constraint_exception


def test_locked_individual_exception_does_not_flatten_unrelated_trades() -> None:
    result = apply_position_guardrails(
        np.array([0.0, 0.004, -0.02, -0.03]),
        previous=np.array([0.055, 0.0, -0.02, 0.0]),
        eligible=np.ones(4, dtype=bool),
        locked=np.array([True, False, False, False]),
        cooldown=np.array([True, False, False, False]),
        daily_volatility=np.full(4, 0.05),
        rules=Guardrails(),
        equity_usd=1000,
        min_order_notional_usd=10,
    )
    np.testing.assert_allclose(result.weights, [0.055, 0.0, -0.02, -0.03])
    assert result.orders_truncated == 1 and result.risk_floor_overrides == 0
    assert result.constraint_exception


@pytest.mark.parametrize("cost", [_BASE, _STRESS])
def test_closed_hour_stop_fills_next_quote_at_twice_base_cost_and_resets(cost: CostModel) -> None:
    market = _market()
    for values in (market.hourly.close, market.hourly.high, market.hourly.low):
        values[4:6, 0] = [48.0, 40.0]
    report = simulate_with_prop_guard(market, _profile(), cost=cost, base_cost=_BASE)
    first, second = report.records
    rate = cost.round_trip_bps / 10_000
    qty = 0.05 * (1000 - 2000 * rate) / 100
    emergency = qty * 40 * (2 * _BASE.round_trip_bps / 10_000)
    expected_eod = (-60 * qty - 100 * qty * rate - emergency) / 1000
    assert first.net_return == pytest.approx(expected_eod)
    assert first.worst_1h_dd == pytest.approx(expected_eod)
    assert first.emergency_cost_usd == pytest.approx(emergency)
    assert first.soft_daily_stops == 1 and second.soft_daily_stops == 0
    assert first.orders_requested == 1  # no reopens through 20:00 UTC
    assert second.orders_requested > 0 and second.max_single_weight > 0
    assert not report.pending_stop_at_end
    assert np.prod(1 + report.net_4h[:5]) - 1 == pytest.approx(first.net_return)


def test_wick_is_hard_breach_not_an_optimistic_soft_stop_signal() -> None:
    market = _market(24, ("SHORT",))
    market.targets[:] = -0.05
    market.hourly.high[4, 0] = 202.0
    record = simulate_with_prop_guard(market, _profile(), cost=_FREE, base_cost=_FREE).records[0]
    assert record.worst_1h_dd == pytest.approx(-0.051)
    assert record.net_return == record.worst_4h_dd == 0.0
    assert record.soft_daily_stops == 0


def test_missing_quote_defers_pending_stop_across_midnight_and_is_not_safety() -> None:
    market = _market()
    for values in (market.hourly.close, market.hourly.high, market.hourly.low):
        values[23:26, 0] = [48.0, np.nan, 30.0]
    report = simulate_with_prop_guard(market, _profile(), cost=_BASE, base_cost=_BASE)
    first, second = report.records
    assert first.soft_daily_stops == 1 and first.emergency_cost_usd == 0.0
    assert second.emergency_cost_usd > 0.0 and not second.intrabar_complete
    assert second.worst_1h_dd < 0.0 and not report.pending_stop_at_end


def test_pit_exit_on_halt_keeps_gap_loss_until_first_recovered_quote() -> None:
    market = _market(24)
    market.pit_exit[1, 0] = True
    for values in (market.hourly.close, market.hourly.high, market.hourly.low):
        values[7:10, 0] = [np.nan, np.nan, 67.0]
    result = simulate_with_prop_guard(
        replace(market, rebalance_step_4h=6), _profile(), cost=_FREE, base_cost=_FREE
    )
    day = result.records[0]
    assert day.net_return == pytest.approx(-0.05 * 0.33)
    assert day.worst_1h_dd == pytest.approx(day.net_return)
    assert not day.intrabar_complete and day.constraint_exceptions == 1
    assert len(day.closures) == 1
    assert day.closures[0].pnl_on_notional == pytest.approx(-0.33)
    assert result.pending_risk_exit_symbols == ()

    market.hourly.close[9:, 0] = np.nan
    unresolved = simulate_with_prop_guard(market, _profile(), cost=_FREE, base_cost=_FREE)
    assert unresolved.pending_risk_exit_symbols == ("CRASH",)
    assert not unresolved.records[0].intrabar_complete
    assert unresolved.records[0].closures == ()


def test_future_hours_do_not_change_prior_days_or_closed_bucket_pnl() -> None:
    market = _market()
    original = simulate_with_prop_guard(market, _profile(), cost=_BASE, base_cost=_BASE)
    hourly = replace(market.hourly, close=market.hourly.close.copy(), low=market.hourly.low.copy())
    hourly.close[24:] = 22
    hourly.low[24:] = 5
    shocked = simulate_with_prop_guard(
        replace(market, hourly=hourly), _profile(), cost=_BASE, base_cost=_BASE
    )
    assert original.records[0] == shocked.records[0]
    np.testing.assert_array_equal(original.net_4h[:5], shocked.net_4h[:5])
    assert shocked.records[1].worst_1h_dd < original.records[1].worst_1h_dd


def test_between_scheduled_rebalances_only_risk_reductions_are_allowed() -> None:
    # A benign increase would induce resizing in a target-weight ledger, but
    # we hold constant units between frozen signal decisions unless a cap binds.
    market = replace(_market(24, ("LONG", "SHORT")), rebalance_step_4h=3)
    market.targets[:] = [0.03, -0.03]
    market.targets[1:3] = [0.05, -0.05]
    for values in (market.hourly.close, market.hourly.high, market.hourly.low):
        values[4:, 0] = 102
    # Only the off-cycle risk cap can close the long; it cannot re-open at 12:00.
    market.cooldown[1, 0] = True
    market.targets[3:] = 0
    result = simulate_with_prop_guard(market, _profile(), cost=_FREE, base_cost=_FREE)
    guarded = result.records[0]
    assert (guarded.orders_requested, guarded.entry_orders_requested) == (4, 2)
    assert len(guarded.closures) == 2
    assert guarded.closures[0].notional_pct == pytest.approx(0.03)
    assert guarded.closures[0].pnl_on_notional == pytest.approx(0.02)
    raw = simulate_with_prop_guard(market, _profile(), cost=_FREE, base_cost=_FREE, guarded=False)
    assert len(raw.records[0].closures) == 2
    assert raw.records[0].net_return == pytest.approx(guarded.net_return)


def test_fifo_closed_trade_includes_funding_and_checks_same_fragment() -> None:
    market = _market(24, ("LONG", "SHORT"))
    market.targets[0] = [0.055, -0.055]
    market.targets[1:] = 0.0
    for values in (market.hourly.close, market.hourly.high, market.hourly.low):
        values[4:, 0] = 102
    market.hourly.funding[5, 0] = 0.001
    r = simulate_with_prop_guard(market, _profile(), cost=_FREE, base_cost=_FREE).records[0]
    assert len(r.closures) == 2 and r.qualifying_closures == 1
    long = next(t for t in r.closures if t.pnl_on_notional > 0)
    assert long.notional_pct == pytest.approx(0.055)
    assert long.pnl_on_notional == pytest.approx(0.02 - 0.00102)
    assert long.holding_days == 0
    assert market.hourly.funding_known is not None
    market.hourly.funding_known[5, 0] = False
    r = simulate_with_prop_guard(market, _profile(), cost=_FREE, base_cost=_FREE).records[0]
    assert not r.intrabar_complete and r.qualifying_closures == 0 and r.unverified_closures == 1
