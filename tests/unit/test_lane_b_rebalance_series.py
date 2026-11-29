"""BL-727 v2 — la serie per-rebalance del composite score.

L'IC screen v1 riceveva i rendimenti giornalieri del portafoglio come
proxy del fattore: misurava l'autocorrelazione di una equity curve e la
chiamava Information Coefficient. Questi test pinnano la serie che il
backtester deve esporre perché lo screen possa misurare il fattore vero.
"""

from __future__ import annotations

import math
from datetime import datetime

import numpy as np

from analytics.strategy.lane_b_backtester import LaneBBacktestResult


def _result(**over: object) -> LaneBBacktestResult:
    base: dict[str, object] = {
        "n_rebalances": 3,
        "n_holdings_per_rebalance": [15, 15, 0],
        "equity_curve": np.array([1.0, 1.1, 1.2]),
        "total_return": 0.2,
        "annual_return": 0.1,
        "sharpe": 1.0,
        "max_drawdown": 0.05,
        "n_unique_tickers": 20,
        "hit_rate": 0.6,
        "benchmark_return": 0.1,
        "alpha_vs_benchmark": 0.1,
        "rebalance_dates": [datetime(2020, 1, 1), datetime(2020, 4, 1), datetime(2020, 7, 1)],
        "rebalance_composite_scores": [0.71, 0.68, float("nan")],
    }
    base.update(over)
    return LaneBBacktestResult(**base)  # type: ignore[arg-type]


def test_result_carries_rebalance_series() -> None:
    r = _result()
    assert len(r.rebalance_dates) == 3
    assert len(r.rebalance_composite_scores) == 3
    assert r.rebalance_dates[0] == datetime(2020, 1, 1)


def test_series_are_index_aligned() -> None:
    r = _result()
    assert len(r.rebalance_dates) == len(r.rebalance_composite_scores)


def test_empty_rebalance_holds_nan() -> None:
    """Un rebalance senza holdings non ha un punteggio: NaN, non zero.

    Zero sarebbe una affermazione falsa sul fattore; NaN è l'assenza di
    affermazione, ed e' quello che l'IC screen deve ricevere.
    """
    r = _result()
    assert math.isnan(r.rebalance_composite_scores[2])


def test_series_can_be_zipped_into_a_series() -> None:
    """La forma che serve a screen_factor: due serie allineate."""
    import pandas as pd

    r = _result()
    factor = pd.Series(r.rebalance_composite_scores, index=pd.DatetimeIndex(r.rebalance_dates))
    prices = pd.Series([1.0, 1.1, 1.2], index=pd.DatetimeIndex(r.rebalance_dates))
    joined = pd.concat([factor.rename("factor"), prices.rename("px")], axis=1).dropna()
    assert len(joined) == 2  # il NaN del terzo rebalance e' escluso
    assert list(joined["factor"]) == [0.71, 0.68]


def test_default_series_are_empty_not_none() -> None:
    """Un costruttore che omette le serie ottiene liste vuote, allineate fra loro.

    Vuoto e' onesto: dice "nessun rebalance registrato". None non lo sarebbe,
    perche' romperebbe len() e l'IC screen con un TypeError invece che con
    zero punti.
    """
    r = LaneBBacktestResult(
        n_rebalances=0,
        n_holdings_per_rebalance=[],
        equity_curve=np.array([1.0]),
        total_return=0.0,
        annual_return=0.0,
        sharpe=None,
        max_drawdown=0.0,
        n_unique_tickers=0,
        hit_rate=0.0,
        benchmark_return=None,
        alpha_vs_benchmark=None,
    )
    assert r.rebalance_dates == []
    assert r.rebalance_composite_scores == []
