"""Synthetic-price regressions for the Lane B trading and factor clocks."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from unittest.mock import Mock

import polars as pl
import pytest

from analytics.fundamental.simfin_loader import SimFinLoader
from analytics.strategy.lane_b_backtester import LaneBBacktestConfig, LaneBBacktester


def _day(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _prices(rows: Sequence[tuple[int, str, float, float | None, int]]) -> pl.DataFrame:
    return pl.DataFrame(
        [(sid, date.fromisoformat(day), raw, adj, volume) for sid, day, raw, adj, volume in rows],
        schema=["SimFinId", "Date", "Close", "Adj. Close", "Volume"],
        orient="row",
    )


class _TradingClockBacktester(LaneBBacktester):
    def _compute_piotroski_signals(
        self, income: pl.DataFrame, balance: pl.DataFrame, cashflow: pl.DataFrame
    ) -> pl.DataFrame:
        # Isolate the trading clock from the accounting-signal calculation.
        assert balance.is_empty() and cashflow.is_empty()
        return income


def _backtester(
    prices: pl.DataFrame,
    filings: list[tuple[int, str, int]],
    *,
    config: LaneBBacktestConfig | None = None,
) -> LaneBBacktester:
    loader = Mock(spec=SimFinLoader)
    loader.income_statements.return_value = pl.DataFrame(
        [(sid, date.fromisoformat(day), score) for sid, day, score in filings],
        schema={"SimFinId": pl.Int64, "publish_date": pl.Date, "f_score": pl.Int64},
        orient="row",
    ).with_columns(pl.lit(10).alias("Operating Income (Loss)"), pl.lit(100).alias("Total Assets"))
    loader.balance_sheets.return_value = pl.DataFrame()
    loader.cash_flows.return_value = pl.DataFrame()
    loader.daily_prices.return_value = prices
    loader.companies.return_value = pl.DataFrame()
    return _TradingClockBacktester(
        loader, config or LaneBBacktestConfig(composite_weights=(1.0, 0.0, 0.0), top_n_holdings=1)
    )


def test_stop_realizes_breach_and_keeps_exited_weight_in_cash() -> None:
    bt = _backtester(
        _prices(
            [
                (1, "2024-01-02", 100, 100, 100),
                (1, "2024-01-03", 95, 95, 100),
                (1, "2024-01-04", 70, 70, 100),
                (1, "2024-01-05", 90, 90, 100),
                (2, "2024-01-02", 100, 100, 100),
                (2, "2024-01-03", 100, 100, 100),
                (2, "2024-01-04", 100, 100, 100),
                (2, "2024-01-05", 110, 110, 100),
                (2, "2024-01-08", 200, 200, 100),
            ]
        ),
        [],
    )
    bt._load_all()
    returns = bt._compute_equal_weight_returns(
        [1, 2], start=_day("2024-01-03"), end=_day("2024-01-08"), stop_loss_pct=0.20
    )
    assert returns == pytest.approx(
        {
            _day("2024-01-03"): -0.025,
            _day("2024-01-04"): (85 / 97.5 - 1),
            _day("2024-01-05"): (90 / 85 - 1),
        }
    )


@pytest.mark.parametrize("use_adjusted", [True, False])
def test_price_basis_is_consistent_for_trailing_portfolio_and_benchmark(use_adjusted: bool) -> None:
    prices = _prices(
        [
            (1, "2023-12-28", 100, 50, 100),
            (1, "2023-12-29", 100, 50, 100),
            (1, "2024-01-02", 55, 55, 100),
            (9, "2023-12-29", 100, 50, 100),
            (9, "2024-01-02", 60, 60, 100),
        ]
    )
    if not use_adjusted:
        prices = prices.drop("Adj. Close")
    bt = _backtester(
        prices,
        [(1, "2023-12-28", 9)],
        config=LaneBBacktestConfig(composite_weights=(1.0, 0.0, 0.0), benchmark_simfin_id=9),
    )
    portfolio, benchmark = (0.10, 0.20) if use_adjusted else (-0.45, -0.40)
    trailing = bt._compute_past_returns(prices, lookback_days=1)
    assert trailing.filter(pl.col("SimFinId") == 1)["return_12m"][-1] == pytest.approx(portfolio)
    result = bt.run(start_date=_day("2024-01-02"), end_date=_day("2024-01-03"))
    assert result.daily_returns == pytest.approx([portfolio])
    assert result.benchmark_daily_returns == pytest.approx([benchmark])
    assert result.benchmark_return == pytest.approx(benchmark)
    assert result.max_drawdown == pytest.approx(max(-portfolio, 0))


def test_weekend_publication_uses_own_last_close_without_forward_match() -> None:
    prices = _prices(
        [
            (1, "2024-01-04", 90, 50, 100),
            (1, "2024-01-05", 99, 60, 100),
            (1, "2024-01-08", 120, 100, 100),
            (2, "2024-01-03", 40, 40, 100),
            (2, "2024-01-04", 50, 50, 100),
            (2, "2024-01-08", 70, 70, 100),
            (3, "2024-01-08", 70, 70, 100),
        ]
    )
    bt = _backtester(prices, [])
    filings = pl.DataFrame({"SimFinId": [2, 1, 3], "publish_date": [date(2024, 1, 6)] * 3})
    joined = bt._attach_past_returns(filings, bt._compute_past_returns(prices, lookback_days=1))
    assert joined.sort("SimFinId")["return_12m"].to_list() == pytest.approx([0.2, 0.25, None])


def test_same_entry_day_information_cannot_select_first_session_return() -> None:
    prices = _prices(
        [
            (1, "2024-01-05", 100, 100, 100),
            (2, "2024-01-05", 100, 100, 100),
            (1, "2024-01-08", 100, 100, 100),
            (2, "2024-01-08", 100, 100, 100),
            (1, "2024-01-09", 110, 110, 100),
            (2, "2024-01-09", 150, 150, 100),
        ]
    )
    bt = _backtester(
        prices,
        [(1, "2024-01-06", 7), (2, "2024-01-05", 5), (2, "2024-01-08", 9), (2, "2024-01-09", 9)],
    )
    result = bt.run(start_date=_day("2024-01-09"), end_date=_day("2024-01-10"))
    assert result.n_holdings_per_rebalance == [1]
    assert result.rebalance_composite_scores == pytest.approx([7 / 9])
    assert result.daily_returns == pytest.approx([0.10])


def test_liquidity_filters_use_pre_entry_raw_price_and_completed_adv20() -> None:
    days = [(date(2024, 1, 1) + timedelta(days=i)).isoformat() for i in range(22)]
    rows = [
        (sid, day, 3.0 if sid == 2 and i < 20 else 10.0, 100.0, 1 if sid == 3 and i < 20 else 1_000)
        for sid in range(1, 5)
        for i, day in enumerate(days)
        if sid != 4 or i != 0
    ]
    bt = _backtester(
        _prices(rows),
        [(1, "2024-01-01", 7), (2, "2024-01-01", 9), (3, "2024-01-01", 9), (4, "2024-01-01", 9)],
        config=LaneBBacktestConfig(
            composite_weights=(1.0, 0.0, 0.0),
            top_n_holdings=4,
            min_price=5,
            min_avg_dollar_volume_20d=5_000,
        ),
    )
    result = bt.run(start_date=_day(days[-1]), end_date=_day("2024-01-23"))
    assert result.n_holdings_per_rebalance == [1]
    assert result.rebalance_composite_scores == pytest.approx([7 / 9])


def test_costs_stop_exit_and_delisting_count_are_distinct() -> None:
    bt = _backtester(
        _prices(
            [
                (1, "2024-01-02", 100, 100, 100),
                (2, "2024-01-02", 100, 100, 100),
                (1, "2024-01-03", 80, 80, 100),
                (2, "2024-01-03", 100, 100, 100),
                (9, "2024-01-02", 100, 100, 100),
                (9, "2024-01-03", 100, 100, 100),
                (9, "2024-01-04", 100, 100, 100),
                (9, "2024-01-05", 100, 100, 100),
            ]
        ),
        [(1, "2024-01-01", 9), (2, "2024-01-01", 9)],
        config=LaneBBacktestConfig(
            composite_weights=(1.0, 0.0, 0.0),
            cost_bps_per_side=100,
            delisting_penalty_return=-0.4,
            delisting_missing_sessions=1,
            benchmark_simfin_id=9,
        ),
    )
    result = bt.run(start_date=_day("2024-01-03"), end_date=_day("2024-01-06"))
    assert result.delisted_holdings_count == 1
    assert result.daily_costs == pytest.approx([0.0144, 0.0, 0.0])
    assert result.daily_returns == pytest.approx([0.99 * 0.896 - 1, -0.2 / 0.896, 0.0])


def test_missing_adjusted_quote_marks_gap_without_using_raw_close() -> None:
    bt = _backtester(
        _prices(
            [
                (1, "2024-01-02", 100, 100, 100),
                (1, "2024-01-03", 1, None, 100),
                (1, "2024-01-04", 110, 110, 100),
                (9, "2024-01-02", 100, 100, 100),
                (9, "2024-01-03", 100, 100, 100),
                (9, "2024-01-04", 100, 100, 100),
            ]
        ),
        [(1, "2024-01-01", 9)],
    )
    result = bt.run(start_date=_day("2024-01-03"), end_date=_day("2024-01-05"))
    assert result.daily_returns == pytest.approx([0.0, 0.10])
    assert result.delisted_holdings_count == 0


def test_all_cash_days_keep_the_benchmark_calendar() -> None:
    bt = _backtester(
        _prices(
            [
                (9, "2024-01-02", 100, 100, 100),
                (9, "2024-01-03", 110, 110, 100),
                (9, "2024-01-04", 121, 121, 100),
            ]
        ),
        [],
        config=LaneBBacktestConfig(benchmark_simfin_id=9),
    )
    result = bt.run(start_date=_day("2024-01-03"), end_date=_day("2024-01-05"))
    assert result.daily_dates == [_day("2024-01-03"), _day("2024-01-04")]
    assert result.daily_returns == [0.0, 0.0]
    assert list(result.equity_curve) == [100_000.0, 100_000.0]
    assert result.benchmark_return == pytest.approx(0.21)
    assert result.alpha_vs_benchmark == pytest.approx(-0.21)
    assert math.isnan(result.rebalance_composite_scores[0])
    assert result.ic_series == [None]


def test_spearman_ic_uses_all_eligible_names_with_ties_and_full_horizon() -> None:
    prices = _prices(
        [
            (sid, day, close, close, 100)
            for sid, values in enumerate(
                [(100.0, 90.0, 117.0), (100, 100, 110), (100, 120, 120)], 1
            )
            for day, close in zip(["2023-12-29", "2024-03-28", "2024-06-28"], values, strict=True)
        ]
        + [
            (9, "2024-01-02", 100, 100, 100),
            (9, "2024-04-01", 100, 100, 100),
            (9, "2024-07-01", 100, 100, 100),
        ]
    )
    bt = _backtester(prices, [(1, "2023-12-28", 6), (2, "2023-12-28", 6), (3, "2023-12-28", 9)])
    result = bt.run(start_date=_day("2024-01-01"), end_date=_day("2024-07-02"))
    expected = math.sqrt(3) / 2
    assert result.n_holdings_per_rebalance == [1, 1, 1]
    assert result.ic_series == pytest.approx([expected, -expected, None])
    assert result.cross_sectional_ic_n == 2
    assert result.cross_sectional_ic_mean == pytest.approx(0.0)
    assert result.cross_sectional_ic_t == pytest.approx(0.0)
