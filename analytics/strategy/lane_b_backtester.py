"""BL-505b — Lane B backtester: Piotroski + Lakonishok + Greenblatt on SimFin historical.

Backtest the three academic value-investing factors on SimFin bulk data
to validate the Lane B turnaround process before any live deployment.

Strategy:
1. At each rebalance date (quarterly), screen the universe using:
   - Piotroski F-Score (high quality: F >= 7)
   - Greenblatt proxy rank (cross-sectional earnings yield)
   - Lakonishok value-momentum filter (cheap P/B + positive past return)
2. Equal-weight the long holdings (20-30 stocks)
3. Hold for the quarter, then rebalance
4. Compute Sharpe, return, drawdown over the backtest period

References
----------
- Piotroski (2000), Lakonishok/Shleifer/Vishny (1994), Greenblatt (2005)
- Deep-research synthesis 2026-08-15 §2.5
- ADR-019 (Lane B priority)

SimFin bulk statements are gated by the latest observed Publish Date or
Restated Date among the inputs to a score. The bulk snapshot has no trusted
intraday release timestamps or full as-filed version history. Null or absent
restatement dates provide no additional provenance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from math import isfinite, sqrt
from warnings import warn

import numpy as np
import polars as pl

from analytics.fundamental.simfin_loader import SimFinLoader
from analytics.strategy.catalog.value import CompositeLaneBScore, TurnaroundScreen


@dataclass(frozen=True)
class LaneBBacktestConfig:
    """Lane B backtest configuration.

    Attributes
    ----------
    initial_capital : float
        Starting capital in USD (default $100,000).
    rebalance_months : int
        Rebalance frequency in months (default 3 = quarterly).
    top_n_holdings : int
        Number of stocks to hold after screening (default 15, per ADR-019 v2;
        was 25 in v1 but produced Max DD 34.51% — too high).
    min_f_score : int
        Piotroski F-Score minimum (default 8, per ADR-019 v2; was 7 in v1).
    magic_rank_max : int
        Greenblatt Magic Formula rank max (default 50, per ADR-019).
    return_12m_min : float
        Minimum 12-month past return (default -0.10 in v2; was -0.20 in v1).
        Tighter: rejects falling knives.
    return_12m_max : float
        Maximum 12-month past return (default 0.50, avoid hyped).
    benchmark_simfin_id : int | None
        SimFinId of the benchmark (default 1072401 = SPY ETF, SPDR S&P 500).
    target_annual_vol : float
        Target annualized volatility for the portfolio. Default 0.12 (12%).
        BL-505d: increase to 0.20-0.30 for higher-return / higher-vol profile
        per 5%/mese tassativo exploration (BL-505e).
    sector_blacklist : tuple[str, ...]
        Sectors to exclude (e.g. ('Financials', 'Energy') during stress).
        Empty by default — set per backtest period.
    per_idea_stop_loss_pct : float | None
        Stop-loss per idea as fraction. A breach observed at close t includes
        the loss through that close and sets the holding flat for session t+1.
        This close-only convention marks the exit and cost at the breach close
        and does not model an executable next-open fill or overnight gap.
        Default 0.20. Set None to disable.
    cost_bps_per_side : float
        Cost on each side of rebalance turnover and stop exits. Default 0.
    min_price : float | None
        Minimum unadjusted close before the entry session. Default None.
    min_avg_dollar_volume_20d : float | None
        Minimum average dollar volume across the 20 closes before entry.
        Default None.
    delisting_penalty_return : float
        Return imposed at a stale exit after consecutive missing sessions.
        This is a proxy, not a verified delisting event. Default 0.
    """

    initial_capital: float = 100_000.0
    rebalance_months: int = 3
    top_n_holdings: int = 15
    min_f_score: int = 8
    magic_rank_max: int = 50
    return_12m_min: float = -0.10
    return_12m_max: float = 0.50
    benchmark_simfin_id: int | None = 1072401  # SPY ETF
    target_annual_vol: float = 0.12
    sector_blacklist: tuple[str, ...] = ()
    per_idea_stop_loss_pct: float | None = 0.20
    use_composite: bool = True
    composite_weights: tuple[float, float, float] = (0.40, 0.40, 0.20)
    composite_threshold: float = 0.65
    composite_return_band: tuple[float, float] = (-0.20, 0.50)
    cost_bps_per_side: float = 0.0
    min_price: float | None = None
    min_avg_dollar_volume_20d: float | None = None
    delisting_penalty_return: float = 0.0
    delisting_missing_sessions: int = 5

    def __post_init__(self) -> None:
        if self.rebalance_months < 1:
            raise ValueError("rebalance_months must be positive")
        if not 0.0 <= self.cost_bps_per_side <= 10_000.0:
            raise ValueError("cost_bps_per_side must be in [0, 10000]")
        if not -1.0 <= self.delisting_penalty_return <= 0.0:
            raise ValueError("delisting_penalty_return must be in [-1, 0]")
        if self.delisting_missing_sessions < 1:
            raise ValueError("delisting_missing_sessions must be positive")


@dataclass
class LaneBBacktestResult:
    """Aggregated result of a Lane B backtest run.

    Attributes
    ----------
    n_rebalances : int
        Number of rebalance dates in the backtest.
    n_holdings_per_rebalance : list[int]
        Number of positions held at each rebalance, including suspended incumbents.
    equity_curve : np.ndarray
        Equity curve over time (per-bar).
    total_return : float
        Cumulative return over the backtest.
    annual_return : float
        Annualised return.
    sharpe : float | None
        Annualised Sharpe ratio (or None if insufficient data).
    max_drawdown : float
        Max drawdown as fraction (e.g. 0.15 = -15%).
    n_unique_tickers : int
        Total unique tickers held across the backtest.
    hit_rate : float
        Fraction of rebalances that produced positive return.
    benchmark_return : float | None
        Buy&hold return of the benchmark over the portfolio's exact window.
        None if either endpoint close is unavailable or no benchmark is configured.
    alpha_vs_benchmark : float | None
        Backtest return - benchmark return.
    rebalance_dates : list[datetime]
        Date di ogni rebalance, in ordine cronologico.
    rebalance_composite_scores : list[float]
        Composite score medio dei titoli selezionati a ogni rebalance,
        allineato per indice con ``rebalance_dates``.  ``NaN`` quando il
        rebalance non ha selezionato nulla — non zero, che sarebbe
        un'affermazione falsa sul fattore.

        This describes selected holdings. Cross-sectional factor IC is
        reported separately in ``ic_series``.
    daily_dates, daily_returns, benchmark_daily_returns, daily_costs
        Aligned by session, including cash days. Missing benchmark returns
        are None. A benchmark return after an interior gap spans the gap.
        Costs are the fraction of NAV deducted on each session.
    delisted_holdings_count : int
        Number of held positions reaching an inferred delisting while active.
    ic_series : list[float | None]
        Cross-sectional Spearman score versus gross forward returns, aligned
        with rebalance_dates. None marks an incomplete horizon or undefined IC.
    cross_sectional_ic_mean, cross_sectional_ic_t, cross_sectional_ic_n
        Mean, one-sample t statistic and count of observed ICs. The t statistic
        requires at least two observations and nonzero sample variance.
    """

    n_rebalances: int
    n_holdings_per_rebalance: list[int]
    equity_curve: np.ndarray
    total_return: float
    annual_return: float
    sharpe: float | None
    max_drawdown: float
    n_unique_tickers: int
    hit_rate: float
    benchmark_return: float | None
    alpha_vs_benchmark: float | None
    rebalance_dates: list[datetime] = field(default_factory=list)
    rebalance_composite_scores: list[float] = field(default_factory=list)
    daily_dates: list[datetime] = field(default_factory=list)
    daily_returns: list[float] = field(default_factory=list)
    benchmark_daily_returns: list[float | None] = field(default_factory=list)
    daily_costs: list[float] = field(default_factory=list)
    delisted_holdings_count: int = 0
    ic_series: list[float | None] = field(default_factory=list)
    cross_sectional_ic_mean: float | None = None
    cross_sectional_ic_t: float | None = None
    cross_sectional_ic_n: int = 0


@dataclass(frozen=True)
class _HoldingMark:
    entry_close: float
    last_close: float
    missing_sessions: int = 0


@dataclass
class _HoldingPeriod:
    returns: dict[datetime, float] = field(default_factory=dict)
    stop_turnover: dict[datetime, float] = field(default_factory=dict)
    remaining_weights: dict[int, float] = field(default_factory=dict)
    remaining_marks: dict[int, _HoldingMark] = field(default_factory=dict)
    delisted_count: int = 0


class LaneBBacktester:
    """Backtester for Lane B value-investing strategies on SimFin data.

    The backtester uses SimFin's bulk data (income, balance, cashflow,
    shareprices). At each rebalance date, it:
        1. Loads the most recent quarterly statements per company
        2. Computes F-Score, Magic Formula rank, and 12-month past return
        3. Screens using TurnaroundScreen
        4. Equal-weights the top-N holdings
        5. Holds for the rebalance period, then re-screens

    The result is an equity curve + summary metrics. Compare to a
    benchmark (e.g. SPY SimFinId) for alpha attribution.
    """

    def __init__(self, loader: SimFinLoader, config: LaneBBacktestConfig | None = None) -> None:
        self.loader = loader
        self.config = config or LaneBBacktestConfig()
        self._income: pl.DataFrame | None = None
        self._balance: pl.DataFrame | None = None
        self._cashflow: pl.DataFrame | None = None
        self._prices: pl.DataFrame | None = None
        self._companies: pl.DataFrame | None = None

    def _load_all(self) -> None:
        if self._income is None:
            self._income = self.loader.income_statements()
        if self._balance is None:
            self._balance = self.loader.balance_sheets()
        if self._cashflow is None:
            self._cashflow = self.loader.cash_flows()
        if self._prices is None:
            self._prices = self.loader.daily_prices()
        if self._companies is None:
            self._companies = self.loader.companies()

    @staticmethod
    def _statement_dates(statement: pl.DataFrame, availability_col: str) -> pl.DataFrame:
        publish = pl.col("Publish Date").cast(pl.Date)
        dates = [publish]
        if "Restated Date" in statement.columns:
            dates.append(pl.col("Restated Date").cast(pl.Date))
        return statement.with_columns(
            publish.alias("Publish Date"), pl.max_horizontal(dates).alias(availability_col)
        ).rename({"Publish Date": "publish_date"})

    def _compute_piotroski_signals(
        self, income: pl.DataFrame, balance: pl.DataFrame, cashflow: pl.DataFrame
    ) -> pl.DataFrame:
        """Compute per-filing F-Score inputs and their availability date."""
        inc = self._statement_dates(income, "_income_available")
        bal = self._statement_dates(balance, "_balance_available")
        cf = self._statement_dates(cashflow, "_cashflow_available")

        # Join on SimFinId + publish_date
        merged = inc.join(
            bal.select(
                [
                    "SimFinId",
                    "publish_date",
                    "Total Assets",
                    "Total Current Assets",
                    "Total Current Liabilities",
                    "Long Term Debt",
                    "Total Equity",
                    "Shares (Diluted)",
                    "_balance_available",
                ]
            ),
            on=["SimFinId", "publish_date"],
            how="inner",
        )
        merged = merged.join(
            cf.select(
                "SimFinId",
                "publish_date",
                "Net Cash from Operating Activities",
                "_cashflow_available",
            ),
            on=["SimFinId", "publish_date"],
            how="inner",
        )

        # Keep filing order for period comparisons. A restated predecessor can
        # delay the current score because its raw values enter the deltas.
        merged = (
            merged.sort(["SimFinId", "publish_date"])
            .with_columns(
                pl.max_horizontal(
                    "_income_available", "_balance_available", "_cashflow_available"
                ).alias("_filing_available")
            )
            .with_columns(
                pl.max_horizontal(
                    "_filing_available", pl.col("_filing_available").shift(1).over("SimFinId")
                ).alias("_available_date")
            )
        )

        # Compute per-quarter metrics
        merged = merged.with_columns(
            (pl.col("Net Income") / pl.col("Total Assets")).alias("roa"),
            (pl.col("Net Cash from Operating Activities") / pl.col("Total Assets")).alias("cfo"),
            (pl.col("Total Current Assets") / pl.col("Total Current Liabilities")).alias(
                "current_ratio"
            ),
            (pl.col("Long Term Debt") / pl.col("Total Assets")).alias("leverage"),
            (pl.col("Gross Profit") / pl.col("Revenue")).alias("gross_margin"),
            (pl.col("Revenue") / pl.col("Total Assets")).alias("asset_turnover"),
        )

        # Per-SimFinId shift for prior-period comparison
        merged = merged.with_columns(
            [
                pl.col("roa").shift(1).over("SimFinId").alias("roa_prev"),
                pl.col("leverage").shift(1).over("SimFinId").alias("leverage_prev"),
                pl.col("current_ratio").shift(1).over("SimFinId").alias("current_ratio_prev"),
                pl.col("gross_margin").shift(1).over("SimFinId").alias("gross_margin_prev"),
                pl.col("asset_turnover").shift(1).over("SimFinId").alias("asset_turnover_prev"),
            ]
        )

        # F-Score components (binary 0/1)
        merged = merged.with_columns(
            [
                pl.when(pl.col("roa") > 0).then(1).otherwise(0).alias("fs_roa"),
                pl.when(pl.col("cfo") > 0).then(1).otherwise(0).alias("fs_cfo"),
                pl.when(pl.col("roa") > pl.col("roa_prev")).then(1).otherwise(0).alias("fs_droa"),
                pl.when(pl.col("cfo") > pl.col("roa")).then(1).otherwise(0).alias("fs_accruals"),
                pl.when(pl.col("leverage") < pl.col("leverage_prev"))
                .then(1)
                .otherwise(0)
                .alias("fs_dlev"),
                pl.when(pl.col("current_ratio") > pl.col("current_ratio_prev"))
                .then(1)
                .otherwise(0)
                .alias("fs_dcr"),
                # equity_issued: assume yes if Shares (Diluted) increased
                pl.when(
                    pl.col("Shares (Diluted)")
                    > pl.col("Shares (Diluted)").shift(1).over("SimFinId")
                )
                .then(0)
                .otherwise(1)
                .alias("fs_noissue"),
                pl.when(pl.col("gross_margin") > pl.col("gross_margin_prev"))
                .then(1)
                .otherwise(0)
                .alias("fs_dgm"),
                pl.when(pl.col("asset_turnover") > pl.col("asset_turnover_prev"))
                .then(1)
                .otherwise(0)
                .alias("fs_dat"),
            ]
        )

        # Total F-Score
        merged = merged.with_columns(
            (
                pl.col("fs_roa")
                + pl.col("fs_cfo")
                + pl.col("fs_droa")
                + pl.col("fs_accruals")
                + pl.col("fs_dlev")
                + pl.col("fs_dcr")
                + pl.col("fs_noissue")
                + pl.col("fs_dgm")
                + pl.col("fs_dat")
            ).alias("f_score")
        )

        return merged

    def _compute_greenblatt_signals(self, merged: pl.DataFrame) -> pl.DataFrame:
        """Compute the EBIT / total assets proxy for earnings yield.

        Rebalance snapshots rank this yield without a return-on-capital leg.
        """
        return merged.with_columns(
            (pl.col("Operating Income (Loss)") / pl.col("Total Assets")).alias("earnings_yield")
        )

    @staticmethod
    def _normalize_prices(prices: pl.DataFrame) -> pl.DataFrame:
        """Use adjusted close when provided, without per-row raw-close fallback."""
        pr = prices if "date" in prices.columns else prices.rename({"Date": "date"})
        close_col = "Adj. Close" if "Adj. Close" in pr.columns else "Close"
        if close_col == "Close":
            warn("Lane B: Adj. Close is absent; using raw Close", RuntimeWarning, stacklevel=2)
        return pr.with_columns(
            pl.col("date").cast(pl.Datetime("us")), pl.col(close_col).alias("_close")
        ).sort(["SimFinId", "date"])

    def _compute_past_returns(
        self, prices: pl.DataFrame, *, lookback_days: int = 252
    ) -> pl.DataFrame:
        """Compute adjusted trailing returns by security using session observations."""
        pr = self._normalize_prices(prices)
        close = pl.when(pl.col("_close").is_finite() & (pl.col("_close") > 0)).then(
            pl.col("_close")
        )
        return pr.with_columns(
            (close / close.shift(lookback_days).over("SimFinId") - 1.0).alias("return_12m")
        )

    def _attach_past_returns(self, merged: pl.DataFrame, pr: pl.DataFrame) -> pl.DataFrame:
        return (
            merged.with_columns(pl.col("publish_date").cast(pl.Datetime("us")))
            .sort("publish_date")
            .join_asof(
                pr.select("SimFinId", "date", "return_12m").sort("date"),
                left_on="publish_date",
                right_on="date",
                by="SimFinId",
                strategy="backward",
                check_sortedness=False,
            )
        )

    def _eligible_at_date(self, merged: pl.DataFrame, as_of_date: datetime) -> pl.DataFrame:
        availability_col = (
            "_available_date" if "_available_date" in merged.columns else "publish_date"
        )
        return (
            merged.filter(pl.col(availability_col) <= as_of_date)
            .sort("publish_date", descending=True)
            .unique("SimFinId", keep="first")
            .sort("SimFinId")
        )

    def _filter_liquidity(self, recent: pl.DataFrame, liquidity: pl.DataFrame) -> pl.DataFrame:
        if self.config.min_price is None and self.config.min_avg_dollar_volume_20d is None:
            return recent
        eligible = recent.join(liquidity, on="SimFinId", how="inner")
        if self.config.min_price is not None:
            eligible = eligible.filter(
                pl.col("Close").is_finite() & (pl.col("Close") >= self.config.min_price)
            )
        if self.config.min_avg_dollar_volume_20d is not None:
            eligible = eligible.filter(
                pl.col("_adv20").is_finite()
                & (pl.col("_adv20") >= self.config.min_avg_dollar_volume_20d)
            )
        return eligible

    def _composite_scorer(self) -> CompositeLaneBScore:
        w_f, w_m, w_r = self.config.composite_weights
        r_min, r_max = self.config.composite_return_band
        return CompositeLaneBScore(
            w_f_score=w_f,
            w_magic_rank=w_m,
            w_return_12m=w_r,
            return_band_min=r_min,
            return_band_max=r_max,
            min_composite_threshold=self.config.composite_threshold,
        )

    def _screen_at_date(self, merged: pl.DataFrame, as_of_date: datetime) -> pl.DataFrame:
        """Apply the configured strategy screen to the latest statements."""
        return self._screen(self._eligible_at_date(merged, as_of_date))

    def _screen(self, recent: pl.DataFrame) -> pl.DataFrame:
        if self.config.use_composite:
            return self._composite_scorer().screen(recent)
        return TurnaroundScreen(
            min_f_score=self.config.min_f_score,
            max_magic_formula_rank=self.config.magic_rank_max,
            min_past_return_12m=self.config.return_12m_min,
            max_past_return_12m=self.config.return_12m_max,
        ).screen(recent)

    def _exclude_sectors(self, merged: pl.DataFrame) -> pl.DataFrame:
        if not self.config.sector_blacklist or self._companies is None:
            return merged
        # Preserve the company-name heuristic for SimFin data without sector labels.
        blacklist = [name.upper() for name in self.config.sector_blacklist]
        excluded_ids = self._companies.filter(
            pl.col("Company Name").str.to_uppercase().str.contains_any(blacklist)
        )["SimFinId"].to_list()
        return merged.filter(~pl.col("SimFinId").is_in(excluded_ids))

    def run(self, *, start_date: datetime, end_date: datetime) -> LaneBBacktestResult:
        """Run on [start_date, end_date) using the union of observed market sessions.

        Select using information dated strictly before the entry close, which is
        the last market close before the first in-window return. A filing dated on
        the entry session has no trusted time of day and is excluded from that entry.
        """
        self._load_all()
        if (
            self._income is None
            or self._balance is None
            or self._cashflow is None
            or self._prices is None
        ):
            raise RuntimeError("failed to load SimFin bulk data")

        merged = self._compute_piotroski_signals(self._income, self._balance, self._cashflow)
        merged = self._exclude_sectors(self._compute_greenblatt_signals(merged))
        pr = self._compute_past_returns(self._prices).filter(pl.col("date") < end_date)
        merged = self._attach_past_returns(merged, pr)
        if self.config.min_avg_dollar_volume_20d is not None:
            dollar_volume = pl.when(
                pl.col("Close").is_finite()
                & (pl.col("Close") > 0)
                & pl.col("Volume").is_finite()
                & (pl.col("Volume") >= 0)
            ).then(pl.col("Close") * pl.col("Volume").cast(pl.Float64))
            pr = pr.with_columns(dollar_volume.rolling_mean(20).over("SimFinId").alias("_adv20"))

        sessions = pr["date"].unique().sort().to_list()
        quotes = self._valid_quotes(pr)
        rebalances = self._generate_rebalance_dates(start_date, end_date)
        first_session_index = next(
            (i for i, day in enumerate(sessions) if day >= start_date), len(sessions)
        )
        daily_dates = sessions[first_session_index:]
        benchmark_entry = sessions[first_session_index - 1] if first_session_index else None
        daily_returns = dict.fromkeys(daily_dates, 0.0)
        daily_costs = dict.fromkeys(daily_dates, 0.0)
        holdings_per_rebalance: list[set[int]] = []
        rebalance_scores: list[float] = []
        ic_series: list[float | None] = []
        period_returns: list[float] = []
        prior = _HoldingPeriod()
        delisted_count = 0
        cost_per_side = self.config.cost_bps_per_side / 10_000.0

        for start in rebalances:
            next_rebalance = self._next_rebalance_date(start)
            end = min(next_rebalance, end_date)
            period = [day for day in daily_dates if start <= day < end]
            holdings_per_rebalance.append(set())
            rebalance_scores.append(float("nan"))
            ic_series.append(None)
            period_returns.append(0.0)
            if not period:
                continue

            session_index = sessions.index(period[0])
            if session_index == 0:
                continue
            entry = sessions[session_index - 1]
            # Calendar-date precision only: use documents strictly before entry.
            eligible = self._eligible_at_date(merged, entry - timedelta(microseconds=1))
            if (
                self.config.min_price is not None
                or self.config.min_avg_dollar_volume_20d is not None
            ):
                # The snapshot comes from the previous market session, and its ADV
                # window ends there. Missing quotes are ineligible when filters apply.
                liquidity = (
                    pr.filter(pl.col("date") == sessions[session_index - 2])
                    if (session_index >= 2)
                    else pr.head(0)
                )
                eligible = self._filter_liquidity(eligible, liquidity)
            # One cross-section across the latest available filings, after liquidity.
            # SimFinId breaks equal-yield ordinal ranks deterministically.
            eligible = eligible.sort("SimFinId").with_columns(
                pl.when(pl.col("earnings_yield").is_finite())
                .then(pl.col("earnings_yield"))
                .rank(method="ordinal", descending=True)
                .alias("magic_formula_rank")
            )
            scored = self._composite_scorer().score(eligible, group_col=None)
            screened = self._screen(scored if self.config.use_composite else eligible)
            order_col = "composite_score" if self.config.use_composite else "magic_formula_rank"

            entry_quotes = quotes.filter(pl.col("date") == entry)
            entry_closes: dict[int, float] = dict(
                entry_quotes.select("SimFinId", "_close").iter_rows()
            )
            prior_weights = prior.remaining_weights
            # A suspended incumbent keeps its slot and marked notional. Only
            # the free NAV is available to the other selected slots.
            frozen = prior_weights.keys() - entry_closes.keys()
            weights = {sid: prior_weights[sid] for sid in frozen}
            marks = {sid: prior.remaining_marks[sid] for sid in frozen}
            selected = (
                screened.filter(~pl.col("SimFinId").is_in(list(frozen)))
                .sort([order_col, "SimFinId"], descending=[self.config.use_composite, False])
                .head(max(self.config.top_n_holdings - len(frozen), 0))
            )
            # A new name needs a valid entry close. An unfilled slot stays in cash.
            filled = selected.join(entry_quotes.select("SimFinId"), on="SimFinId", how="semi")
            slot_weight = max(1.0 - sum(weights.values()), 0.0) / max(selected.height, 1)
            if slot_weight > 0:
                for sid in filled["SimFinId"].to_list():
                    weights[sid] = slot_weight
                    marks[sid] = _HoldingMark(entry_closes[sid], entry_closes[sid])
                if self.config.use_composite and filled.height:
                    rebalance_scores[-1] = float(
                        filled.select(pl.col("composite_score").mean()).item()
                    )
            holdings_per_rebalance[-1] = set(weights)

            turnover = sum(
                abs(weights.get(sid, 0.0) - prior_weights.get(sid, 0.0))
                for sid in weights.keys() | prior_weights.keys()
            )
            daily_costs[period[0]] = cost_per_side * turnover
            holding_period = self._holding_period(
                quotes, weights, marks, period, self.config.per_idea_stop_loss_pct
            )
            prior = holding_period
            delisted_count += holding_period.delisted_count
            for day in period:
                stop_cost = cost_per_side * holding_period.stop_turnover.get(day, 0.0)
                retained = (1.0 - daily_costs[day]) * (1.0 - stop_cost)
                daily_costs[day] = 1.0 - retained
                daily_returns[day] = (1.0 + holding_period.returns.get(day, 0.0)) * retained - 1.0
            period_returns[-1] = float(np.prod([1.0 + daily_returns[day] for day in period]) - 1.0)

            if next_rebalance <= end_date:
                ic_series[-1] = self._compute_ic(scored, quotes, entry_quotes, period[-1])

        benchmark, benchmark_return = self._compute_benchmark_returns(
            quotes, daily_dates, benchmark_entry
        )
        benchmark_series = [benchmark.get(day) for day in daily_dates]
        rets = np.array(list(daily_returns.values()))
        equity = self.config.initial_capital * np.cumprod(1.0 + rets)
        total_return = float(np.prod(1.0 + rets) - 1.0)
        n_days = len(daily_dates)
        annual_return = (1.0 + total_return) ** (252.0 / n_days) - 1.0 if n_days >= 30 else 0.0
        std = float(np.std(rets, ddof=1)) if n_days >= 30 else 0.0
        sharpe = float(np.mean(rets) / std * sqrt(252.0)) if std > 0 else None
        # Include initial NAV in the high-water mark, including at the first loss.
        nav = np.concatenate(([self.config.initial_capital], equity))
        peak = np.maximum.accumulate(nav)
        max_drawdown = float(np.max((peak - nav) / peak))
        ic_values = [ic for ic in ic_series if ic is not None]
        ic_n = len(ic_values)
        ic_mean = float(np.mean(ic_values)) if ic_values else None
        ic_std = float(np.std(ic_values, ddof=1)) if ic_n > 1 else 0.0
        return LaneBBacktestResult(
            n_rebalances=len(rebalances),
            n_holdings_per_rebalance=[len(h) for h in holdings_per_rebalance],
            equity_curve=equity if n_days else nav,
            total_return=total_return,
            annual_return=annual_return,
            sharpe=sharpe,
            max_drawdown=max_drawdown,
            n_unique_tickers=len(set().union(*holdings_per_rebalance)),
            hit_rate=sum(r > 0 for r in period_returns) / max(len(rebalances), 1),
            benchmark_return=benchmark_return,
            alpha_vs_benchmark=None
            if benchmark_return is None
            else total_return - benchmark_return,
            rebalance_dates=rebalances,
            rebalance_composite_scores=rebalance_scores,
            daily_dates=daily_dates,
            daily_returns=list(daily_returns.values()),
            benchmark_daily_returns=benchmark_series,
            daily_costs=list(daily_costs.values()),
            delisted_holdings_count=delisted_count,
            ic_series=ic_series,
            cross_sectional_ic_mean=ic_mean,
            cross_sectional_ic_t=ic_mean * sqrt(ic_n) / ic_std
            if ic_mean is not None and ic_std > 0
            else None,
            cross_sectional_ic_n=ic_n,
        )

    def _next_rebalance_date(self, current: datetime) -> datetime:
        month = current.month - 1 + self.config.rebalance_months
        return datetime(current.year + month // 12, month % 12 + 1, 1)

    def _generate_rebalance_dates(self, start: datetime, end: datetime) -> list[datetime]:
        dates: list[datetime] = []
        while start < end:
            dates.append(start)
            start = self._next_rebalance_date(start)
        return dates

    @staticmethod
    def _valid_quotes(pr: pl.DataFrame) -> pl.DataFrame:
        return pr.filter(pl.col("_close").is_finite() & (pl.col("_close") > 0)).select(
            "SimFinId", "date", "_close"
        )

    def _holding_period(
        self,
        quotes: pl.DataFrame,
        weights: dict[int, float],
        marks: dict[int, _HoldingMark],
        sessions: list[datetime],
        stop_loss_pct: float | None,
    ) -> _HoldingPeriod:
        result = _HoldingPeriod(remaining_weights=weights.copy(), remaining_marks=marks.copy())
        if not weights or not sessions:
            return result
        relevant = quotes.filter(
            pl.col("SimFinId").is_in(list(weights))
            & pl.col("date").is_between(sessions[0], sessions[-1])
        )
        prices_by_day: dict[tuple[int, datetime], float] = {
            (sid, date): close for sid, date, close in relevant.iter_rows()
        }
        for day in sessions:
            gross = stop_turnover = 0.0
            closing: dict[int, float] = {}
            closing_marks: dict[int, _HoldingMark] = {}
            for sid, weight in result.remaining_weights.items():
                mark = result.remaining_marks[sid]
                close = prices_by_day.get((sid, day))
                if close is None:
                    missing_sessions = mark.missing_sessions + 1
                    if missing_sessions >= self.config.delisting_missing_sessions:
                        gross += weight * self.config.delisting_penalty_return
                        result.delisted_count += 1
                    else:
                        closing[sid] = weight
                        closing_marks[sid] = _HoldingMark(
                            mark.entry_close, mark.last_close, missing_sessions
                        )
                    continue
                marked = weight * close / mark.last_close
                gross += marked - weight
                # Include the breach close in P&L, then earn cash from t+1.
                # The stop is a close-only proxy, with no next-open fill modeled.
                if (
                    stop_loss_pct is not None
                    and stop_loss_pct > 0
                    and close / mark.entry_close <= 1.0 - stop_loss_pct
                ):
                    stop_turnover += marked
                else:
                    closing[sid] = marked
                    closing_marks[sid] = _HoldingMark(mark.entry_close, close)
            nav = 1.0 + gross
            result.returns[day] = gross
            result.stop_turnover[day] = stop_turnover / nav if nav > 0 else 0.0
            nav -= stop_turnover * self.config.cost_bps_per_side / 10_000.0
            result.remaining_weights = (
                {sid: value / nav for sid, value in closing.items()} if nav > 0 else {}
            )
            result.remaining_marks = closing_marks if nav > 0 else {}
        return result

    def _compute_equal_weight_returns(
        self,
        simfin_ids: list[int],
        *,
        start: datetime,
        end: datetime,
        stop_loss_pct: float | None = None,
    ) -> dict[datetime, float]:
        """Gross returns in [start, end) using each holding's last pre-start close."""
        if self._prices is None or not simfin_ids:
            return {}
        pr = self._normalize_prices(self._prices).filter(pl.col("date") < end)
        quotes = self._valid_quotes(pr)
        sessions = pr.filter(pl.col("date") >= start)["date"].unique().sort().to_list()
        baseline = (
            quotes.filter(pl.col("SimFinId").is_in(simfin_ids) & (pl.col("date") < start))
            .group_by("SimFinId")
            .last()
        )
        marks = {sid: _HoldingMark(close, close) for sid, _, close in baseline.iter_rows()}
        weights = dict.fromkeys(marks, 1.0 / len(set(simfin_ids)))
        return self._holding_period(quotes, weights, marks, sessions, stop_loss_pct).returns

    def _compute_benchmark_returns(
        self, quotes: pl.DataFrame, sessions: list[datetime], entry: datetime | None
    ) -> tuple[dict[datetime, float], float | None]:
        if self.config.benchmark_simfin_id is None or not sessions:
            return {}, None
        closes: dict[datetime, float] = dict(
            quotes.filter(pl.col("SimFinId") == self.config.benchmark_simfin_id)
            .select("date", "_close")
            .iter_rows()
        )
        entry_close = closes.get(entry) if entry is not None else None
        end_close = closes.get(sessions[-1])
        previous = entry_close
        returns: dict[datetime, float] = {}
        for day in sessions:
            close = closes.get(day)
            if close is not None:
                if previous is not None:
                    returns[day] = close / previous - 1.0
                previous = close
        total = (
            end_close / entry_close - 1.0
            if entry_close is not None and end_close is not None
            else None
        )
        return returns, total

    def _compute_ic(
        self,
        scored: pl.DataFrame,
        quotes: pl.DataFrame,
        entry_quotes: pl.DataFrame,
        end_session: datetime,
    ) -> float | None:
        # Use executable, eligible names before the strategy threshold and top-N.
        # Use observed endpoint returns; missing quotes are unobserved labels.
        eligible = (
            scored.select("SimFinId", "composite_score")
            .join(
                entry_quotes.select("SimFinId", pl.col("_close").alias("entry_close")),
                on="SimFinId",
            )
            .filter(pl.col("composite_score").is_finite())
        )
        if eligible.height < 2:
            return None
        closes = quotes.filter(pl.col("date") == end_session).select("SimFinId", "_close")
        pairs = (
            eligible.join(closes, on="SimFinId")
            .with_columns((pl.col("_close") / pl.col("entry_close") - 1.0).alias("forward_return"))
            .filter(pl.col("forward_return").is_finite())
        )
        ic: float | None = pairs.select(
            pl.corr(
                pl.col("composite_score").rank("average"), pl.col("forward_return").rank("average")
            )
        ).item()
        return ic if ic is not None and isfinite(ic) else None


__all__: list[str] = ["LaneBBacktestConfig", "LaneBBacktestResult", "LaneBBacktester"]
