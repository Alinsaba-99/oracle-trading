"""IC screen di Lane B — costruzione dell'input dal backtest (Fase 0c).

La v1 del gate passava i **rendimenti giornalieri del portafoglio** come
fattore (`_build_ic_screen`, `archive/research-scripts/run_bl726_prereg_qualification.py:202`):
misurava l'autocorrelazione di una equity curve e la chiamava Information
Coefficient.  Il report lo ammetteva sotto "Methodology caveat".

Il fattore vero di Lane B è cross-sectional: a ogni rebalance, N titoli con
un composite score ciascuno.  La serie per-rebalance ora esiste
(`LaneBBacktestResult.rebalance_composite_scores`, 23 punti su 5 anni e
mezzo) — ma `screen_factor` è un IC time-series con `window=63` e
`_MIN_WINDOWS=4`, quindi richiede ≥252 osservazioni.

La decisione dell'operatore (2026-09-17) è stata di provare comunque, a
frequenza giornaliera: forward-fill del punteggio dei holdings correnti
sull'indice dei giorni di trading.  Questi test pinnano sia la costruzione
sia **la degenerazione che ne consegue**, che non va scoperta a runtime:
con un holding period di ~47 giorni e finestre da 63, quasi ogni finestra
contiene 1-2 valori distinti del fattore, e `_window_ics` la scarta
(`nunique() < 3`).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from analytics.research.factory.ic_screen import screen_factor
from tests.archived_scripts import import_research_script

qualification = import_research_script("run_bl726_prereg_qualification")
build_ic_inputs = qualification.build_ic_inputs


def _result(
    rebalance_dates: list[datetime],
    scores: list[float],
    *,
    initial_capital: float = 100_000.0,
    n_days: int = 60,
) -> SimpleNamespace:
    """Risultato fittizio con la forma di LaneBBacktestResult.

    ``equity_curve`` ha ``len(sorted_dates) + 1`` punti, come nel backtester
    reale: il primo è il capitale iniziale e i rendimenti giornalieri si
    ricavano dalle differenze successive.
    """
    equity = initial_capital * np.linspace(1.0, 1.0 + 0.001 * n_days, n_days + 1)
    return SimpleNamespace(
        rebalance_dates=rebalance_dates, rebalance_composite_scores=scores, equity_curve=equity
    )


def _trading_days(start: datetime, n: int) -> list[datetime]:
    return [start + timedelta(days=i) for i in range(n)]


# ---------------------------------------------------------------------------
# build_ic_inputs — forward-fill
# ---------------------------------------------------------------------------


def test_factor_is_forward_filled_onto_the_daily_index() -> None:
    """Il punteggio resta in vigore finché il book non viene rinnovato."""
    dates = [datetime(2020, 1, 1), datetime(2020, 2, 1)]
    r = _result(dates, [0.71, 0.68], n_days=60)
    day_index = _trading_days(datetime(2020, 1, 1), 60)

    factor, prices = build_ic_inputs(r, day_index)  # type: ignore[arg-type]

    assert len(factor) == len(prices) == 60
    # Dal 1° gennaio al 31: 0.71. Dal 1° febbraio: 0.68.
    assert factor.loc[pd.Timestamp(datetime(2020, 1, 15))] == pytest.approx(0.71)
    assert factor.loc[pd.Timestamp(datetime(2020, 2, 15))] == pytest.approx(0.68)


def test_factor_is_a_step_function_with_one_value_per_holding_period() -> None:
    """Il forward-fill produce gradini, non una serie continua."""
    dates = [datetime(2020, 1, 1), datetime(2020, 2, 1), datetime(2020, 3, 1)]
    r = _result(dates, [0.71, 0.68, 0.65], n_days=90)
    factor, _ = build_ic_inputs(r, _trading_days(datetime(2020, 1, 1), 90))  # type: ignore[arg-type]
    assert factor.nunique() == 3


def test_days_before_the_first_rebalance_are_dropped() -> None:
    """Prima del primo rebalance non c'è book: nessuna misura, non zero."""
    first_rebalance = datetime(2020, 2, 1)
    r = _result([first_rebalance], [0.71], n_days=60)
    day_index = _trading_days(datetime(2020, 1, 1), 60)

    factor, prices = build_ic_inputs(r, day_index)  # type: ignore[arg-type]

    expected = sum(1 for d in day_index if d >= first_rebalance)
    assert expected < 60, "il test non prova niente se nessun giorno precede il rebalance"
    assert len(factor) == len(prices) == expected
    assert not factor.isna().any()
    assert factor.index.min() == pd.Timestamp(first_rebalance)


def test_nan_rebalances_are_dropped_not_carried() -> None:
    """Un rebalance senza holdings (NaN) non forward-filla il punteggio precedente.

    Portare avanti il punteggio vecchio sarebbe un'affermazione falsa: quel
    book non c'è.  I giorni scoperti escono da entrambe le serie.
    """
    dates = [datetime(2020, 1, 1), datetime(2020, 2, 1), datetime(2020, 3, 1)]
    r = _result(dates, [0.71, float("nan"), 0.65], n_days=90)
    factor, prices = build_ic_inputs(r, _trading_days(datetime(2020, 1, 1), 90))  # type: ignore[arg-type]

    assert not factor.isna().any()
    assert len(factor) == len(prices)
    assert sorted(factor.unique()) == pytest.approx([0.65, 0.71])
    assert factor.index.min() == pd.Timestamp(datetime(2020, 1, 1))
    assert factor.index.max() >= pd.Timestamp(datetime(2020, 3, 1))


def test_prices_are_the_normalised_equity_curve() -> None:
    """Prezzi = equity normalizzata, come faceva la v1: nessuna fonte nuova."""
    r = _result([datetime(2020, 1, 1)], [0.71], n_days=30)
    _, prices = build_ic_inputs(r, _trading_days(datetime(2020, 1, 1), 30))  # type: ignore[arg-type]
    assert prices.iloc[0] == pytest.approx(float(r.equity_curve[1] / r.equity_curve[0]))
    assert prices.is_monotonic_increasing


def test_misaligned_equity_raises_instead_of_guessing() -> None:
    """Se equity e calendario non combaciano, il gate si ferma: non allinea a caso."""
    r = _result([datetime(2020, 1, 1)], [0.71], n_days=30)
    with pytest.raises(ValueError, match="equity_curve"):
        build_ic_inputs(r, _trading_days(datetime(2020, 1, 1), 25))  # type: ignore[arg-type]


def test_unsorted_rebalance_dates_are_handled() -> None:
    """Il backtester li produce in ordine, ma la funzione non deve dipenderne."""
    r = _result([datetime(2020, 3, 1), datetime(2020, 1, 1)], [0.65, 0.71], n_days=90)
    factor, _ = build_ic_inputs(r, _trading_days(datetime(2020, 1, 1), 90))  # type: ignore[arg-type]
    assert factor.iloc[0] == pytest.approx(0.71)
    assert factor.iloc[-1] == pytest.approx(0.65)


def test_empty_rebalance_series_produces_no_input() -> None:
    """Nessun rebalance registrato → niente da misurare, non un crash opaco."""
    r = _result([], [], n_days=30)
    factor, prices = build_ic_inputs(r, _trading_days(datetime(2020, 1, 1), 30))  # type: ignore[arg-type]
    assert len(factor) == len(prices) == 0


# ---------------------------------------------------------------------------
# La degenerazione — pinnata, non scoperta a runtime
# ---------------------------------------------------------------------------


def test_daily_forward_fill_starves_the_ic_windows() -> None:
    """La conseguenza della scelta a frequenza giornaliera, misurata.

    `screen_factor` usa finestre da 63 non sovrapposte e scarta ogni finestra
    con meno di 3 valori distinti del fattore.  Un fattore forward-fillato da
    10 rebalance con holding period di 47 giorni: una finestra da 63 ne copre
    ~1.34 periodi, quindi la maggior parte delle finestre contiene solo 1 o 2
    valori distinti del fattore e viene scartata dal filtro `nunique() < 3`.

    Qui l'aritmetica è esatta: holding period 47 giorni, finestra 63 → 1.34
    periodi per finestra → la maggior parte delle finestre ha solo 2 valori
    distinti (scartate) e solo le finestre che catturano una transizione con
    spazio sufficiente ne hanno 3 (2 su 7 finestre, qui).  Con meno di
    `_MIN_WINDOWS=4` finestre sopravvissute, il gate non produce una misura
    utilizzabile.  Se un giorno il conteggio delle finestre cambia, questo
    test fallisce e la ragione va riscritta — non aggiornata in silenzio.
    """
    from analytics.research.factory.ic_screen import _MIN_WINDOWS

    n_rebalances = 10
    holding_days = 47  # ~holding period reale di Lane B (23 rebalance / 1078 giorni)
    dates = [datetime(2020, 1, 1) + timedelta(days=i * holding_days) for i in range(n_rebalances)]
    scores = [0.70 - 0.01 * i for i in range(n_rebalances)]
    n_days = n_rebalances * holding_days
    r = _result(dates, scores, n_days=n_days)
    factor, prices = build_ic_inputs(r, _trading_days(datetime(2020, 1, 1), n_days))  # type: ignore[arg-type]

    ic = screen_factor(factor, prices, horizon=1, window=63, block_len=5, n_boot=200, seed=42)

    assert ic.n_windows < _MIN_WINDOWS, (
        f"attese <{_MIN_WINDOWS} finestre con holding period 47d e window=63 "
        f"(nunique starvation), ottenute {ic.n_windows}: "
        f"la degenerazione documentata va ricalcolata"
    )
    assert not ic.passes


def test_degeneracy_is_a_property_of_the_frequency_not_of_the_factor() -> None:
    """Stesso meccanismo, holding period più corto → le finestre si riempiono.

    Dimostra che il collo di bottiglia è il rapporto holding-period/finestra,
    non la qualità del punteggio: con holding period di 5 giorni una finestra
    da 63 copre ~12 periodi, abbastanza valori distinti da sopravvivere.
    """
    n_rebalances = 60
    holding_days = 5
    dates = [datetime(2020, 1, 1) + timedelta(days=i * holding_days) for i in range(n_rebalances)]
    scores = [0.50 + 0.005 * (i % 7) for i in range(n_rebalances)]
    n_days = n_rebalances * holding_days
    r = _result(dates, scores, n_days=n_days)
    factor, prices = build_ic_inputs(r, _trading_days(datetime(2020, 1, 1), n_days))  # type: ignore[arg-type]

    ic = screen_factor(factor, prices, horizon=1, window=63, block_len=5, n_boot=200, seed=42)
    assert ic.n_windows >= 1
