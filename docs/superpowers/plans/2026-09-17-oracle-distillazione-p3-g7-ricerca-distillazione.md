# Oracle Distillazione — Piano P3 (Fase 0b + Fase 3) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rispondere con fonti primarie alle domande che decidono se G7-CFD esiste, e — solo se esiste — archiviare ciò che non è più raggiungibile e sostituire ciò che è più costoso mantenere che comprare (a $0/mese).

**Architecture:** Questo piano è in **due metà separate da un cancello**. La prima metà (Task 1-5) produce una risposta, non un sistema: se FTMO e The5ers non offrono single-stock CFD sull'universo che Lane B seleziona davvero, G7-CFD cade, il traguardo 3-6 mesi della spec perde il suo canale prop-firm e la seconda metà va riscritta. La seconda metà (Task 6-9) è distillazione: un tag di archivio per ciò che sparisce, una ricerca esterna su quattro assi, e due valutazioni di sostituzione che possono concludersi con un NO-GO — che è un risultato, non un fallimento.

**Tech Stack:** Python 3.12, pytest, polars, uv. Per la verifica esterna: i server MCP di ricerca (Tavily primario, SearXNG secondario, Brave/Exa/DuckDuckGo di riserva, tutti a $0), `scripts/fetch_firm_snapshots.py` per gli snapshot, `extract_snapshot_text.py` per il testo. Per la prova di copertura: il bridge MT5 già in `execution/brokers/metatrader.py` (ADR-022).

**Spec:** `docs/superpowers/specs/2026-09-17-oracle-distillation-design.md` — §1.3 (G7-CFD e i suoi tre rischi aperti), §3 Fase 0b e Fase 3, §3.1 (P3), §4 (criterio di verifica di 0b), §7 (fuori scope).

**Dipendenze:** Task 1 dipende da **P1 Task 5** (`LaneBBacktestResult.rebalance_dates` e `rebalance_composite_scores`). Task 5 dipende da **P2** per `scripts/measure/boundary.py` e `config/boundary.yaml`. Il resto è indipendente.

## Global Constraints

- **Il verdetto di 0b si scrive qualunque sia.** Se la copertura fallisce, il verdetto è NO-GO e si scrive che è NO-GO. Un cancello che si aggira quando dà la risposta sbagliata non è un cancello.
- **$0/mese di dati finanziari** (ADR-020). Nessun servizio che richieda una carta, nemmeno con credito gratuito: la carta viene rifiutata, ed è già stato verificato una volta.
- **`policy/prop_firm/fixtures.py` si tocca solo dopo l'ADR.** PROJECT.md riga 137: *«Modificare il profilo versionato di una prop-firm senza ADR»* è nella lista di ciò che non si fa. Task 5 scrive l'ADR **prima** del codice, e ADR-013 è il suo riferimento.
- **Nessuna cancellazione di documenti** (§2.2). L'archivio del **codice** è un tag git, non una cancellazione: `git rm` su un branch dedicato con il tag che lo precede rende ogni riga recuperabile.
- **`.github/` non si tocca** (CLAUDE.md). Se Task 8 rimuove `apps/dashboard/`, il job `frontend` di `ci.yml` (righe 91-110: `npm ci`, `npm run build`, `npm run test`, `npm audit`) si rompe. Il piano **consegna** la modifica al job, non la esegue — vedi Task 8 Step 6.
- **Vietato `git push`, merge su `main`, `git branch -D`, `git worktree remove`** (§5).
- La allowlist lean-ctx blocca heredoc, `python3 -c`, `$(…)`, `find -exec`, e spezza i comandi con `|` dentro un pattern quotato (per le regex: classi di caratteri, mai alternanza). **Ogni script di supporto si scrive su file e poi si esegue.**
- **Il gate di ammissione a `scripts/`** (P2 Task 8): aggiungere uno script significa aggiungerlo a `scripts/README.md` **e** a `ALLOWED` in `tests/unit/test_scripts_admission.py`. Il test fallisce finché non l'hai fatto — è il comportamento voluto, non un ostacolo.
- Commit message in italiano, formato `tipo(scope): descrizione`, con la riga `Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>` in coda.

### I tre numeri che 0b deve produrre

La spec §1.3 apre **due** domande — copertura simboli e costo di swap — e §3 Fase 0b ne nomina **tre**. La terza non è scritta in §1.3, e questo piano non finge di citarla: la ricostruisce dal calcolo che §1.3 fa (Monte Carlo 200k path, barriere statiche, dai numeri BL-726: 19,68%/anno, σ 13,77%/anno → 68,3% di pass a 1×, 41,1% a 3×) e la dichiara come ricostruita. Se l'utente intendeva una terza domanda diversa, questa va sostituita: **chiederlo prima di Task 4**, non dopo.

| # | Domanda | Origine | Bloccante? |
|---|---|---|---|
| i | FTMO e The5ers offrono single-stock CFD su **tutti** i ticker che Lane B seleziona? | §1.3, esplicita | **Sì.** Se fallisce, G7-CFD cade |
| ii | Quanto costa il finanziamento (swap) su un hold trimestrale, contro un 19,68%/anno? | §1.3, esplicita | **Sì.** Se erode il rendimento oltre la soglia, l'eval non è conveniente |
| iii | Un book long-only equal-weight a 15 gambe è **esprimibile** nel conto: 15 posizioni concorrenti overnight, margine disponibile dentro il cap, leva effettiva compatibile con l'aritmetica a 1×? | **Ricostruita da questo piano** (l'aritmetica di §1.3 la assume, non la verifica) | **Sì.** Il 68,3% di §1.3 vale solo se il book ci sta |

---

## File Structure

| File | Responsabilità | Azione |
|---|---|---|
| `analytics/strategy/lane_b_backtester.py` | `LaneBBacktestResult` porta anche `rebalance_holdings` | Modifica |
| `scripts/g7_cfd_coverage.py` | l'universo selezionato ∩ la lista simboli della firm | Crea |
| `scripts/g7_cfd_financing.py` | il costo di finanziamento su un hold trimestrale | Crea |
| `tests/unit/test_g7_cfd_coverage.py` | la copertura, su liste sintetiche | Crea |
| `tests/unit/test_lane_b_holdings_series.py` | la serie di holdings per-rebalance | Crea |
| `docs/firm_sources/ftmo/2026-09-17-instruments.*` | snapshot della lista strumenti FTMO (fonte primaria) | Crea |
| `docs/firm_sources/the5ers/2026-09-17-instruments.*` | snapshot della lista strumenti The5ers | Crea |
| `docs/reports/g7-cfd/2026-09-17-coverage.md` | la risposta a (i): i 15 ticker, uno per uno | Crea |
| `docs/reports/g7-cfd/2026-09-17-financing.md` | la risposta a (ii) | Crea |
| `docs/reports/g7-cfd/2026-09-17-expressibility.md` | la risposta a (iii) | Crea |
| `docs/reports/g7-cfd/2026-09-17-verdict.md` | il verdetto di 0b, qualunque sia | Crea |
| `docs/ADR/ADR-024-cfd-symbol-catalog.md` | `allowed_products` per i profili CFD: la decisione che PROJECT.md pretende | Crea |
| `policy/prop_firm/fixtures.py` | `allowed_products` per FTMO e The5ers | Modifica (dopo l'ADR) |
| `tests/policy/test_prop_firm_golden.py` | i golden dei profili CFD | Modifica |
| `docs/archive/` | il registro dell'archivio con tag | Modifica |
| `analytics/strategy/*` (35 moduli off-path), `genetics/`, `experiments/` | archiviati dietro tag | Rimuovi con `git rm` |
| `docs/research/2026-09-17-ricerca-esterna.md` | i quattro assi di ricerca | Crea |
| `docs/reports/distillation/2026-09-17-dashboard.md` | valutazione: dashboard custom vs OSS | Crea |
| `docs/reports/distillation/2026-09-17-alerting.md` | valutazione: `alerting/` vs servizio self-hosted | Crea |

---

## Task 1: l'universo selezionato — `rebalance_holdings`

**Perché:** la domanda (i) non è nemmeno formulabile senza sapere **quali** ticker Lane B seleziona. Il report di qualifica registra `n_unique_tickers: 120`, che è il numeratore di un rapporto, non una lista. Il manifest dice `top_n_holdings=15` su 23 rebalance in 5 anni e mezzo: l'unione dei selezionati è l'universo che le firm devono coprire, e nessuno l'ha mai vista scritta.

**Files:**
- Modify: `analytics/strategy/lane_b_backtester.py` (`LaneBBacktestResult`, dopo i campi di P1 Task 5)
- Create: `scripts/g7_cfd_coverage.py`
- Test: `tests/unit/test_lane_b_holdings_series.py` (crea)

**Interfaces:**
- Consumes: `LaneBBacktestResult.rebalance_dates` e `.rebalance_composite_scores` (P1 Task 5, allineati per indice).
- Produces:
  - `LaneBBacktestResult.rebalance_holdings: list[list[str]]` — i ticker selezionati a ciascun rebalance, allineati per indice con `rebalance_dates`; lista vuota nei rebalance senza holdings;
  - `scripts/g7_cfd_coverage.py`: `selected_universe(result) -> dict[str, int]` (ticker → numero di rebalance in cui è stato selezionato) e `check_coverage(universe, tradable, mapper) -> CoverageReport`.

- [ ] **Step 1: Write the failing test for the holdings series**

Creare `tests/unit/test_lane_b_holdings_series.py`:

```python
"""L'universo che Lane B seleziona davvero (Fase 0b, domanda i).

`n_unique_tickers: 120` nel report di qualifica e' il numeratore di un
rapporto, non una lista. La domanda "le firm CFD coprono l'universo di
Lane B?" richiede l'unione dei ticker selezionati nei 23 rebalance, e
finora quel dato non esisteva da nessuna parte.
"""

from __future__ import annotations

from datetime import datetime

import numpy as np
import pytest

from analytics.strategy.lane_b_backtester import LaneBBacktestResult


def _result(**over: object) -> LaneBBacktestResult:
    base: dict[str, object] = {
        "n_rebalances": 3,
        "n_holdings_per_rebalance": [2, 2, 0],
        "equity_curve": np.array([1.0, 1.1, 1.2]),
        "total_return": 0.2,
        "annual_return": 0.1,
        "sharpe": 1.0,
        "max_drawdown": 0.05,
        "n_unique_tickers": 3,
        "hit_rate": 0.6,
        "benchmark_return": 0.1,
        "alpha_vs_benchmark": 0.1,
        "rebalance_dates": [datetime(2020, 1, 1), datetime(2020, 4, 1), datetime(2020, 7, 1)],
        "rebalance_composite_scores": [0.71, 0.68, float("nan")],
        "rebalance_holdings": [["AAA", "BBB"], ["BBB", "CCC"], []],
    }
    base.update(over)
    return LaneBBacktestResult(**base)  # type: ignore[arg-type]


def test_result_carries_holdings_per_rebalance() -> None:
    r = _result()
    assert r.rebalance_holdings == [["AAA", "BBB"], ["BBB", "CCC"], []]


def test_holdings_are_index_aligned_with_dates() -> None:
    r = _result()
    assert len(r.rebalance_holdings) == len(r.rebalance_dates)


def test_holdings_refuse_to_disagree_with_the_count() -> None:
    """`n_holdings_per_rebalance` e `rebalance_holdings` dicono la stessa cosa.

    Se divergono, uno dei due mente, e non si sa quale: meglio un errore
    all'atto della costruzione che un report di copertura costruito su un
    numero sbagliato.
    """
    with pytest.raises(ValueError, match="n_holdings_per_rebalance"):
        _result(n_holdings_per_rebalance=[2, 3, 0])


def test_empty_rebalance_has_no_holdings() -> None:
    r = _result()
    assert r.rebalance_holdings[2] == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_lane_b_holdings_series.py -q`
Expected: FAIL — `TypeError: __init__() got an unexpected keyword argument 'rebalance_holdings'`

- [ ] **Step 3: Add the field**

In `analytics/strategy/lane_b_backtester.py`, aggiungere a `LaneBBacktestResult`:

```python
rebalance_holdings: list[list[str]] = field(default_factory=list)
"""Ticker selezionati a ciascun rebalance, allineati con `rebalance_dates`.

Serve alla verifica di copertura G7-CFD (Fase 0b): le firm CFD devono
coprire l'unione di queste liste, non "un universo di 120 ticker".
"""


def __post_init__(self) -> None:
    """I due conteggi delle holdings devono concordare."""
    if not self.rebalance_holdings:
        return
    expected = [len(h) for h in self.rebalance_holdings]
    if expected != list(self.n_holdings_per_rebalance):
        raise ValueError(
            "rebalance_holdings e n_holdings_per_rebalance non concordano: "
            f"{expected} vs {list(self.n_holdings_per_rebalance)}"
        )
```

**Attenzione al nome del campo:** `field` va importato da `dataclasses` — P1 Task 5 lo ha già aggiunto all'import (era un difetto della prima stesura di quel piano). Verificare con `grep -n 'from dataclasses' analytics/strategy/lane_b_backtester.py` prima di scrivere.

Poi popolare `rebalance_holdings` nel loop di rebalance (riga ~433-460, lo stesso punto in cui P1 Task 5 popola `rebalance_composite_scores`): dove il backtester seleziona i top-N, registrare i ticker selezionati nell'ordine in cui li seleziona. Se il backtester tiene già la lista delle holdings in una variabile locale per calcolare i pesi, è quella: **non ricalcolare la selezione**, registrare quella che il backtest usa davvero — una seconda selezione è una seconda verità.

- [ ] **Step 4: Run the test**

Run: `uv run pytest tests/unit/test_lane_b_holdings_series.py -q`
Expected: PASS — 4 test.

Run: `uv run pytest tests/unit/ -q -k lane_b`
Expected: PASS — nessuna regressione.

- [ ] **Step 5: Write the coverage tool's pure part and its test**

Creare `tests/unit/test_g7_cfd_coverage.py`:

```python
"""Copertura simboli G7-CFD (Fase 0b, domanda i).

La domanda e' una sola e va posta ticker per ticker: la firm offre un CFD
su QUESTO titolo? Una risposta aggregata ("copriamo le azioni USA") non
serve a niente, perche' un universo ristretto cambia la strategia, non
solo il venue.
"""

from __future__ import annotations

import pytest

from scripts.g7_cfd_coverage import check_coverage, selected_universe


class _Result:
    """Minimo sindacale di LaneBBacktestResult per questi test."""

    def __init__(self, holdings: list[list[str]]) -> None:
        self.rebalance_holdings = holdings


def test_selected_universe_counts_rebalances() -> None:
    r = _Result([["AAA", "BBB"], ["BBB", "CCC"], []])
    assert selected_universe(r) == {"AAA": 1, "BBB": 2, "CCC": 1}  # type: ignore[arg-type]


def test_selected_universe_is_empty_for_an_empty_run() -> None:
    assert selected_universe(_Result([])) == {}  # type: ignore[arg-type]


def test_coverage_splits_covered_and_missing() -> None:
    universe = {"AAA": 3, "BBB": 2, "CCC": 1}
    report = check_coverage(universe, tradable={"AAA", "BBB"})
    assert report.covered == ("AAA", "BBB")
    assert report.missing == ("CCC",)


def test_coverage_weights_the_missing_by_selection_frequency() -> None:
    """Mancare un titolo selezionato 5 volte non e' come mancarne uno preso 1."""

    universe = {"AAA": 5, "BBB": 1}
    report = check_coverage(universe, tradable={"AAA"})
    assert report.missing_selections == 1
    assert report.total_selections == 6
    assert report.coverage_by_selection == pytest.approx(5 / 6)


def test_coverage_is_complete_when_everything_is_tradable() -> None:
    report = check_coverage({"AAA": 2}, tradable={"AAA"})
    assert report.missing == ()
    assert report.coverage_by_selection == 1.0


def test_coverage_of_an_empty_universe_is_not_a_division_by_zero() -> None:
    report = check_coverage({}, tradable={"AAA"})
    assert report.total_selections == 0
    assert report.coverage_by_selection == 1.0
```

- [ ] **Step 6: Write `scripts/g7_cfd_coverage.py`**

```python
"""Copertura simboli G7-CFD — Fase 0b, domanda (i).

Lane B seleziona single-stock USA value/small-mid cap. FTMO e The5ers
offrono single-stock CFD, ma le liste strumenti delle firm CFD sono
tipicamente ristrette alle large cap: un universo ristretto cambia la
strategia, non solo il venue.

Questo script risponde alla domanda per iscritto, ticker per ticker, a
partire da due input entrambi verificabili:

* l'universo selezionato, che viene dal backtester (Task 1 di questo piano);
* la lista simboli della firm, che viene da uno snapshot in
  `docs/firm_sources/<firm>/` con URL e data nel manifest `SNAPSHOTS.tsv`.

Non decide: misura. La decisione e' il verdetto di Task 4.

Uso::

    uv run python scripts/g7_cfd_coverage.py --firm ftmo --symbols <file>
    uv run python scripts/g7_cfd_coverage.py --firm the5ers --symbols <file> --json
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]

__all__ = ["CoverageReport", "check_coverage", "parse_symbol_list", "selected_universe"]


@dataclass(frozen=True)
class CoverageReport:
    """Esito della copertura di un universo contro la lista di una firm.

    Gli insiemi sono tuple ordinate: un report che cambia ordine fra due
    esecuzioni non e' confrontabile in un diff.
    """

    covered: tuple[str, ...]
    missing: tuple[str, ...]
    missing_selections: int
    total_selections: int

    @property
    def coverage_by_selection(self) -> float:
        """Frazione delle *selezioni* coperte, non dei ticker.

        Un titolo selezionato in 5 rebalance su 23 pesa cinque volte un
        titolo selezionato una volta: e' la selezione che la strategia
        avrebbe dovuto fare, ed e' quella che manca.
        """
        if self.total_selections == 0:
            return 1.0
        return (self.total_selections - self.missing_selections) / self.total_selections


def selected_universe(result: Any) -> dict[str, int]:
    """Ticker -> numero di rebalance in cui e' stato selezionato."""
    counts: dict[str, int] = {}
    for holdings in result.rebalance_holdings:
        for ticker in holdings:
            counts[ticker] = counts.get(ticker, 0) + 1
    return counts


def check_coverage(universe: Mapping[str, int], tradable: Iterable[str]) -> CoverageReport:
    """Interseca l'universo selezionato con i simboli disponibili."""
    available = set(tradable)
    covered = tuple(sorted(t for t in universe if t in available))
    missing = tuple(sorted(t for t in universe if t not in available))
    return CoverageReport(
        covered=covered,
        missing=missing,
        missing_selections=sum(universe[t] for t in missing),
        total_selections=sum(universe.values()),
    )


def parse_symbol_list(path: Path) -> set[str]:
    """Simboli da un file estratto da uno snapshot.

    Formato: un simbolo per riga, `#` per i commenti, righe vuote ignorate.
    Nessuna euristica sul contenuto: la lista simboli della firm si trascrive
    dallo snapshot, non si indovina da una pagina HTML.
    """
    symbols: set[str] = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            symbols.add(line.upper())
    return symbols


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="g7_cfd_coverage", description=__doc__)
    parser.add_argument("--firm", required=True, help="nome della firm (per il report)")
    parser.add_argument("--symbols", required=True, type=Path, help="file della lista simboli")
    parser.add_argument("--universe", type=Path, default=None, help="universo selezionato (JSON)")
    parser.add_argument("--json", action="store_true", help="output JSON")
    args = parser.parse_args(argv)

    tradable = parse_symbol_list(args.symbols)
    if args.universe is None:
        print(
            "ERRORE: --universe richiesto. Generarlo dal backtester di qualifica: "
            "l'universo selezionato non si ricostruisce a mano.",
            file=sys.stderr,
        )
        return 2
    universe = json.loads(args.universe.read_text(encoding="utf-8"))
    report = check_coverage(universe, tradable)

    if args.json:
        print(
            json.dumps(
                {
                    "firm": args.firm,
                    "covered": list(report.covered),
                    "missing": list(report.missing),
                    "missing_selections": report.missing_selections,
                    "total_selections": report.total_selections,
                    "coverage_by_selection": report.coverage_by_selection,
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0

    print(f"{args.firm}: {len(report.covered)}/{len(universe)} ticker coperti")
    print(f"  selezioni coperte: {report.coverage_by_selection:.1%}")
    if report.missing:
        print("  MANCANTI:")
        for ticker in report.missing:
            print(f"    {ticker} (selezionato {universe[ticker]} volte)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

**Aggiungere lo script al gate di ammissione.** `scripts/README.md` e `ALLOWED` in `tests/unit/test_scripts_admission.py` (P2 Task 8). Motivo per il README: *entrypoint operativo — produce il report di copertura di Fase 0b, un artefatto committato*. Il test `test_no_unclassified_script` fallisce finché non è fatto: è il comportamento progettato.

- [ ] **Step 7: Run tests to verify they pass**

Run: `uv run pytest tests/unit/test_g7_cfd_coverage.py tests/unit/test_lane_b_holdings_series.py -q`
Expected: PASS — 10 test.

Run: `uv run pytest tests/unit/test_scripts_admission.py -q`
Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add analytics/strategy/lane_b_backtester.py scripts/g7_cfd_coverage.py scripts/README.md tests/unit/test_g7_cfd_coverage.py tests/unit/test_lane_b_holdings_series.py tests/unit/test_scripts_admission.py
git commit -m "feat(BL-726/0b): l'universo che Lane B seleziona, e la sua copertura

n_unique_tickers=120 nel report e' il numeratore di un rapporto, non una
lista: la domanda 'le firm CFD coprono l'universo di Lane B?' non era
formulabile. LaneBBacktestResult porta ora rebalance_holdings, allineato
con rebalance_dates, e i due conteggi delle holdings devono concordare
all'atto della costruzione.

g7_cfd_coverage misura la copertura per ticker e la pesa per numero di
selezioni: un titolo preso 5 volte su 23 non e' come uno preso una volta."
```

---

## Task 2: la risposta a (i) — copertura simboli

**Perché:** è la domanda bloccante. Se fallisce, G7-CFD cade e i Task 6-9 vanno riscritti: la spec §1.3 lo dice — *«Se (i) fallisce, G7-CFD cade»*.

**Files:**
- Modify: `scripts/fetch_firm_snapshots.py` (`TARGETS`)
- Create: `docs/firm_sources/ftmo/2026-09-17-instruments.{html,txt}`
- Create: `docs/firm_sources/the5ers/2026-09-17-instruments.{html,txt}`
- Create: `docs/firm_sources/ftmo/2026-09-17-instruments.symbols` (la lista trascritta)
- Create: `docs/firm_sources/the5ers/2026-09-17-instruments.symbols`
- Create: `docs/firm_sources/the5ers/2026-09-17-swap-rates.{html,txt}`
- Create: `docs/reports/g7-cfd/2026-09-17-coverage.md`

**Interfaces:**
- Consumes: `check_coverage`, `parse_symbol_list` (Task 1); `scripts/fetch_firm_snapshots.py`, `scripts/extract_snapshot_text.py` (esistenti).
- Produces: `docs/reports/g7-cfd/2026-09-17-coverage.md` con la risposta a (i), ticker per ticker, e ogni affermazione con la sua fonte primaria.

- [ ] **Step 1: Find the primary sources**

La fonte primaria è la lista strumenti **pubblicata dalla firm**, non un forum, non un broker terzo, non un articolo. Cercare, in quest'ordine:

1. la pagina strumenti/simboli del sito ufficiale (`ftmo.com`, `the5ers.com`);
2. la knowledge base ufficiale (`help.ftmo.com`, `help.the5ers.com`);
3. i termini e condizioni, che spesso contengono l'elenco dei prodotti ammessi.

Tavily è il primario, SearXNG il secondario, Brave/Exa/DuckDuckGo la riserva. Cercare in inglese **e** nella lingua locale della firm: le liste strumenti sono spesso tradotte solo in parte.

**Se la lista non è pubblicata**, la fonte primaria diventa il terminale: il bridge MT5 esiste (`execution/brokers/metatrader.py`, `MT5Client` Protocol, ADR-022) e un conto demo ha la stessa lista simboli del conto reale dello stesso server. In quel caso la lista si estrae dal terminale e si archivia come snapshot con la stessa disciplina — `SNAPSHOTS.tsv` registra che la fonte è il terminale, con server e data.

**Non inventare la lista.** Se una delle due firm non pubblica la lista per intero, il report dice «non pubblicata, copertura verificata su N ticker campione» — e quella è metà di una risposta, dichiarata come tale.

- [ ] **Step 2: Snapshot the sources**

In `scripts/fetch_firm_snapshots.py`, aggiungere le tuple a `TARGETS`:

```python
# Fase 0b (P3 Task 2): liste strumenti per la verifica di copertura G7-CFD.
(("https://ftmo.com/en/symbols/", "ftmo/2026-09-17-instruments.html"),)
(("https://the5ers.com/trading-conditions/", "the5ers/2026-09-17-instruments.html"),)
```

**Verificare che quegli URL esistano prima di scriverli nel codice.** `fetch_firm_snapshots.py` scarica e registra in `SNAPSHOTS.tsv`; un 404 nel manifest è rumore permanente. Se una pagina non esiste con quel percorso, correggere l'URL — l'elenco qui sopra è un punto di partenza, non un fatto.

```bash
uv run python scripts/fetch_firm_snapshots.py
uv run python scripts/extract_snapshot_text.py
git diff docs/firm_sources/SNAPSHOTS.tsv
```

Expected: due righe nuove nel manifest, con URL, timestamp, sha256 e byte; i `.txt` accanto agli `.html`.

- [ ] **Step 3: Transcribe the symbol list**

Trascrivere la lista in `docs/firm_sources/<firm>/2026-09-17-instruments.symbols`, un simbolo per riga, in maiuscolo, con un commento di testa che cita la fonte:

```
# FTMO — strumenti CFD azionari single-name.
# Fonte: docs/firm_sources/ftmo/2026-09-17-instruments.html
#        (https://ftmo.com/en/symbols/, sha256 in SNAPSHOTS.tsv)
# Trascritta il 2026-09-17. Formato: un simbolo per riga.
AAPL
MSFT
...
```

**Questo è un passaggio umano e va fatto come tale:** aprire lo snapshot, leggere, trascrivere. Nessuna espressione regolare su HTML produce una lista simboli affidabile, e un errore qui produce un verdetto sbagliato con l'aria di un fatto. Se la lista è lunga, trascriverne una parte dichiarando la parte: `parse_symbol_list` legge un simbolo per riga, e il report dice quante righe.

- [ ] **Step 4: Produce the selected universe**

Serve il file `--universe`, cioè l'unione dei ticker selezionati dai 23 rebalance. Si genera dal backtester di qualifica **dopo** P1 Task 5 e questo Task 1:

```bash
uv run python scripts/run_bl726_prereg_qualification.py --manifest docs/research/prereg/BL-726-v2.manifest.json --emit-universe docs/reports/g7-cfd/selected-universe.json
```

Se il runner non ha un flag `--emit-universe`, **non aggiungerlo in questo task**: il flag appartiene a P1, e allargare il runner di qualifica per comodità di un altro piano è il tipo di modifica che P1 esiste per rendere impossibile. In alternativa, scrivere un piccolo script in `.scratch/` che istanzia il backtester, chiama `run()` e serializza `selected_universe(result)` — dichiarandolo nel report come «generato fuori dal runner canonico, a partire dal suo stesso backtester».

- [ ] **Step 5: Run the coverage check**

```bash
uv run python scripts/g7_cfd_coverage.py --firm ftmo --symbols docs/firm_sources/ftmo/2026-09-17-instruments.symbols --universe docs/reports/g7-cfd/selected-universe.json
uv run python scripts/g7_cfd_coverage.py --firm the5ers --symbols docs/firm_sources/the5ers/2026-09-17-instruments.symbols --universe docs/reports/g7-cfd/selected-universe.json --json
```

- [ ] **Step 6: Write the report**

Creare `docs/reports/g7-cfd/2026-09-17-coverage.md`:

```markdown
# G7-CFD — Fase 0b, domanda (i): copertura simboli

> Data: 2026-09-17 · Fonte primaria: <URL>, snapshot `docs/firm_sources/<firm>/...`
> (sha256 in `SNAPSHOTS.tsv`, recuperato il 2026-09-17)
> Universo: unione dei ticker selezionati nei 23 rebalance di BL-726 v2
> (`docs/reports/g7-cfd/selected-universe.json`)

## La domanda

FTMO e The5ers offrono single-stock CFD su **tutti** i ticker che Lane B
seleziona? Un universo ristretto cambia la strategia, non solo il venue:
se la firm copre solo le large cap, il fattore value small/mid cap —
che è il fattore di Lane B — non è esprimibile.

## Risposta

| Firm | Ticker coperti | Selezioni coperte | Verdetto |
|---|---|---|---|
| FTMO | <N>/<M> | <X>% | <COPERTURA PIENA / PARZIALE / ASSENTE> |
| The5ers | <N>/<M> | <X>% | <...> |

## I ticker mancanti

| Ticker | Selezionato in | Perché conta |
|---|---|---|
| <T> | <n> rebalance | <...> |

## Cosa significa

<Se la copertura è piena: G7-CFD resta in piedi, e questo report è la sua
evidenza. Se è parziale: quantificare — la percentuale di selezioni coperte
è la frazione di strategia che sopravvive, e va confrontata con il costo di
sostituire i mancanti con i loro sostituti nel ranking. Se è assente:
G7-CFD cade, e i Task 6-9 di questo piano vanno riscritti.>

## Fonti

| Affermazione | Fonte | Snapshot |
|---|---|---|
| <...> | <URL> | `docs/firm_sources/...`, sha256 `<...>` |
```

**Ogni riga della tabella Fonti cita uno snapshot committato.** Se la fonte è il terminale MT5 e non una pagina, la riga lo dice con server e data.

- [ ] **Step 7: Commit**

```bash
git add scripts/fetch_firm_snapshots.py docs/firm_sources docs/reports/g7-cfd
git commit -m "docs(0b): copertura simboli CFD dell'universo Lane B - domanda (i)

Snapshot delle liste strumenti FTMO e The5ers con sha256 in SNAPSHOTS.tsv,
poi la verifica ticker per ticker contro l'unione dei selezionati nei 23
rebalance. La risposta decide se G7-CFD esiste: se la copertura manca,
il traguardo prop-firm cade e P3 va riscritto."
```

---

## Task 3: la risposta a (ii) — costo di finanziamento

**Perché:** Lane B tiene un book a 15 nomi per un trimestre. Su un CFD, un hold lungo paga lo swap ogni notte. Su un rendimento ipotizzato di 19,68%/anno, uno swap di 5%/anno se ne mangia un quarto — e il calcolo MC di §1.3 (68,3% di pass a 1×) non lo include.

**Files:**
- Modify: `scripts/fetch_firm_snapshots.py` (`TARGETS` — se la pagina swap non è già stata presa in Task 2)
- Create: `docs/firm_sources/ftmo/2026-09-17-swap-rates.{html,txt}`
- Create: `docs/firm_sources/the5ers/2026-09-17-swap-rates.{html,txt}`
- Create: `scripts/g7_cfd_financing.py`
- Create: `docs/reports/g7-cfd/2026-09-17-financing.md`
- Test: `tests/unit/test_g7_cfd_financing.py` (crea)

**Interfaces:**
- Consumes: il verdetto di copertura (Task 2) — il calcolo gira sull'universo coperto, non su quello teorico.
- Produces:
  - `swap_annual_cost(annual_swap_pct: float, hold_days: int, days_per_year: int = 360) -> float` — frazione di capitale pagata in un hold;
  - `net_annual_return(gross_annual: float, annual_swap_pct: float, turnover_per_year: float) -> float`;
  - `breakeven_swap_pct(gross_annual: float, target_annual: float, turnover_per_year: float) -> float` — il costo swap annuo oltre il quale l'eval non regge il target.

- [ ] **Step 1: Write the failing test**

Creare `tests/unit/test_g7_cfd_financing.py`:

```python
"""Costo di finanziamento su un hold trimestrale (Fase 0b, domanda ii).

Il rendimento di BL-726 e' 19,68%/anno su un book long-only tenuto a
trimestri. Su CFD ogni notte si paga lo swap: il numero che conta non e'
il tasso, e' quanto del rendimento sopravvive.

Convenzione dei giorni: 360, non 365. E' lo standard dei tassi money-market
ed e' quello che le firm usano nelle loro tabelle swap. Un anno di 365
sottostima il costo del ~1,4%, che su 5 anni non e' arrotondamento.
"""

from __future__ import annotations

import pytest

from scripts.g7_cfd_financing import breakeven_swap_pct, net_annual_return, swap_annual_cost


def test_swap_cost_scales_with_the_hold() -> None:
    """Un quarto d'anno paga un quarto del costo annuo."""
    assert swap_annual_cost(annual_swap_pct=0.06, hold_days=90) == pytest.approx(0.015)


def test_swap_cost_is_zero_for_no_hold() -> None:
    assert swap_annual_cost(annual_swap_pct=0.06, hold_days=0) == pytest.approx(0.0)


def test_swap_cost_uses_360_day_convention() -> None:
    assert swap_annual_cost(annual_swap_pct=0.36, hold_days=360) == pytest.approx(0.36)


def test_net_return_subtracts_the_cost_at_turnover() -> None:
    """Un book girato 4 volte l'anno paga 4 hold da un quarto ciascuno."""
    net = net_annual_return(gross_annual=0.1968, annual_swap_pct=0.06, turnover_per_year=4.0)
    assert net == pytest.approx(0.1968 - 0.06)


def test_net_return_can_flip_sign() -> None:
    net = net_annual_return(gross_annual=0.05, annual_swap_pct=0.08, turnover_per_year=4.0)
    assert net < 0


def test_breakeven_is_the_swap_rate_that_zeroes_the_margin() -> None:
    """Il tasso swap al quale il netto scende al target."""
    rate = breakeven_swap_pct(gross_annual=0.1968, target_annual=0.10, turnover_per_year=4.0)
    assert rate == pytest.approx(0.0968)


def test_breakeven_is_negative_when_the_target_exceeds_the_gross() -> None:
    """Se il lordo non basta nemmeno a swap zero, il verdetto e' negativo:
    e va detto con un numero, non con un'eccezione."""
    rate = breakeven_swap_pct(gross_annual=0.05, target_annual=0.10, turnover_per_year=4.0)
    assert rate < 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_g7_cfd_financing.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'scripts.g7_cfd_financing'`

- [ ] **Step 3: Write the module**

```python
"""Costo di finanziamento CFD su un hold trimestrale (Fase 0b, domanda ii).

Lane B tiene un book long-only a 15 nomi, ri-bilanciato ogni tre mesi, su
un rendimento ipotizzato di 19,68%/anno (BL-726 v2). Su un CFD long si paga
lo swap ogni notte: questo modulo calcola quanto sopravvive.

I tre numeri che produce sono quelli che servono al verdetto:

* `swap_annual_cost` — quanto costa un singolo hold;
* `net_annual_return` — il rendimento dopo il finanziamento;
* `breakeven_swap_pct` — il tasso swap oltre il quale l'eval non regge.

Tutti prendono il tasso swap *annuo* in frazione (0.06 = 6%/anno), non il
punto swap per lotto: la conversione dalla tabella della firm e' un
passaggio di trascrizione, e sta nel report con la sua fonte.
"""

from __future__ import annotations

__all__ = ["breakeven_swap_pct", "net_annual_return", "swap_annual_cost"]

#: Convenzione money-market, ed e' quella delle tabelle swap delle firm.
DAYS_PER_YEAR = 360


def swap_annual_cost(
    annual_swap_pct: float, hold_days: int, days_per_year: int = DAYS_PER_YEAR
) -> float:
    """Frazione di capitale pagata in un hold di *hold_days* giorni."""
    if hold_days < 0:
        raise ValueError(f"hold_days non puo' essere negativo: {hold_days}")
    return annual_swap_pct * hold_days / days_per_year


def net_annual_return(
    gross_annual: float, annual_swap_pct: float, turnover_per_year: float
) -> float:
    """Rendimento annuo netto del finanziamento.

    *turnover_per_year* e' quante volte l'anno il book si rinnova: un
    trimestrale e' 4. Il costo si paga su tutto il capitale tenuto, quindi
    non si moltiplica per la frazione investita.
    """
    if turnover_per_year < 0:
        raise ValueError(f"turnover_per_year non puo' essere negativo: {turnover_per_year}")
    return gross_annual - annual_swap_pct * turnover_per_year / 4.0


def breakeven_swap_pct(
    gross_annual: float, target_annual: float, turnover_per_year: float
) -> float:
    """Il tasso swap annuo che porta il netto esattamente a *target_annual*.

    Un valore negativo significa che il lordo non raggiunge il target
    nemmeno a finanziamento zero: e' una risposta, non un errore.
    """
    if turnover_per_year <= 0:
        raise ValueError(f"turnover_per_year deve essere positivo: {turnover_per_year}")
    return (gross_annual - target_annual) * 4.0 / turnover_per_year
```

**Attenzione:** il rendimento lordo è quello *misurato*. Se P1 Task 6 (IC screen sul fattore vero) o il verdetto di qualifica cambiano il numero — 19,68%/anno è il valore del report v1, rieseguito su albero pulito può essere diverso — **usare il numero misurato dal verdetto v2**, non questo. Il report cita la fonte esatta del numero lordo.

- [ ] **Step 4: Snapshot the swap tables and transcribe them**

Le tabelle swap sono per strumento e per direzione (long/short), spesso in punti anziché in percentuale. Trascriverle nel report con la fonte. La conversione punti → percentuale annua richiede il prezzo dello strumento e la size del contratto: farla **nel report**, mostrando la formula e i due input, non dentro lo script — uno script che indovina la conversione produce un numero che nessuno può verificare.

- [ ] **Step 5: Run the calculation, register the script, and write the report**

Aggiungere `g7_cfd_financing.py` al gate di ammissione, come in Task 1 Step 6: `scripts/README.md` (motivo: *entrypoint operativo — produce il report di finanziamento di Fase 0b, un artefatto committato*) e `ALLOWED` in `tests/unit/test_scripts_admission.py`. Poi:

```bash
uv run pytest tests/unit/test_scripts_admission.py -q
```

Expected: PASS. Fallisce finché il registro non è aggiornato — è il comportamento progettato dal gate di P2.

Creare `docs/reports/g7-cfd/2026-09-17-financing.md`:

```markdown
# G7-CFD — Fase 0b, domanda (ii): costo di finanziamento

> Data: 2026-09-17 · Rendimento lordo: <X>%/anno, da <report BL-726 v2>
> Hold: trimestrale (turnover 4/anno) · Convenzione giorni: 360

## Il conto

| Firm | Swap long annuo | Costo per hold | Costo annuo | Netto su <X>% lordo |
|---|---|---|---|---|
| FTMO | <a>% | <b>% | <c>% | <d>% |
| The5ers | <a>% | <b>% | <c>% | <d>% |

## Il breakeven

Il tasso swap annuo oltre il quale l'eval non regge un target del 10%/anno:

| Firm | Breakeven | Margine rispetto allo swap reale |
|---|---|---|
| FTMO | <x>% | <y> punti percentuali |

## Conversione dei punti swap

<La formula, gli input (prezzo, contract size), e la fonte della tabella.>

## Cosa significa

<Se il netto regge: il verdetto lo cita come margine. Se non regge: G7-CFD
cade sul costo, non sulla copertura, e il fallback e' dichiarato.>
```

- [ ] **Step 6: Verify and commit**

Run: `uv run pytest tests/unit/test_g7_cfd_financing.py -q`
Expected: PASS — 7 test.

```bash
git add scripts/fetch_firm_snapshots.py scripts/g7_cfd_financing.py docs/firm_sources docs/reports/g7-cfd tests/unit/test_g7_cfd_financing.py tests/unit/test_scripts_admission.py scripts/README.md
git commit -m "docs(0b): costo di finanziamento su hold trimestrale - domanda (ii)

Lane B tiene un book long-only a trimestri: su CFD ogni notte si paga lo
swap. Calcolato il netto sul rendimento misurato e il breakeven oltre il
quale l'eval non regge il target. Convenzione 360 giorni, ed e' quella
delle tabelle delle firm - un anno di 365 sottostima del ~1.4%."
```

---

## Task 4: la risposta a (iii) — esprimibilità del book

**Perché:** il 68,3% di pass a 1× di §1.3 viene da un Monte Carlo con barriere statiche, che assume che 15 posizioni long concorrenti overnight siano possibili dentro il cap di margine del conto. Se il conto da 100k di FTMO non regge 15 posizioni single-stock CFD contemporanee, quel numero non descrive niente di realizzabile — e peggiora con la leva (41,1% a 3×), quindi non si aggiusta alzando la leva.

**Files:**
- Create: `docs/reports/g7-cfd/2026-09-17-expressibility.md`
- Modify: `docs/reports/g7-cfd/2026-09-17-coverage.md` (se la verifica cambia il numero di gambe)

**Interfaces:**
- Consumes: leva e margine dai profili `FTMO_2_STEP_P1`/`THE5ERS_*` in `policy/prop_firm/fixtures.py`; la copertura di Task 2.
- Produces: nessuna interfaccia di codice — un documento con numeri verificabili.

- [ ] **Step 1: Collect the four inputs from primary sources**

| input | dove | note |
|---|---|---|
| leva massima per single-stock CFD | pagina condizioni di trading della firm | spesso distinta per classe di strumento |
| margine richiesto per posizione | idem | in percentuale del nozionale |
| numero massimo di posizioni aperte | regole della firm | se non dichiarato, dirlo |
| requisito di margine di mantenimento | idem | è quello che fa scattare la margin call |

**Non dedurre la leva da `leverage: 30` di `MockMT5Client`** (`execution/brokers/metatrader.py:157`): quel valore è un default del mock, non un fatto su FTMO. Va letto dalla fonte.

- [ ] **Step 2: Compute the margin profile**

Per un conto da 100.000 con 15 posizioni equal-weight (6,67% del nozionale ciascuna), calcolare:

- margine richiesto per posizione e totale, alla leva dichiarata;
- frazione del conto impegnata a margine;
- margine disponibile residuo, e quanto vale in punti di drawdown prima della margin call — da confrontare con il `max_daily_loss_pct=0.05` e `max_overall_loss_pct=0.10` di `FTMO_2_STEP_P1`.

Il numero che decide è l'ultimo: **un book che consuma il margine disponibile prima che scatti il limite di drawdown della firm trasforma una regola di rischio in una regola di margine**, e il Monte Carlo di §1.3 non lo sa.

- [ ] **Step 3: Write the report**

```markdown
# G7-CFD — Fase 0b, domanda (iii): esprimibilità del book

> Data: 2026-09-17 · Domanda **ricostruita da questo piano**, non citata in
> §1.3 della spec: l'aritmetica di §1.3 la assume, non la verifica.
> Conto: 100.000 · Book: <N> gambe equal-weight dalle selezioni di BL-726 v2

## Gli input, con la loro fonte

| Input | Valore | Fonte | Snapshot |
|---|---|---|---|
| Leva single-stock CFD | <x:1> | <URL> | `docs/firm_sources/...` |
| Margine per posizione | <y>% | <URL> | `...` |
| Max posizioni concorrenti | <z o "non dichiarato"> | <URL> | `...` |
| Margine di mantenimento | <w>% | <URL> | `...` |

## Il conto

| | FTMO | The5ers |
|---|---|---|
| Nozionale per gamba | 6.667 | 6.667 |
| Margine per gamba | <m> | <m> |
| Margine totale (15 gambe) | <M> | <M> |
| % del conto | <p>% | <p>% |
| Margine residuo | <r> | <r> |
| Drawdown assorbito dal residuo | <d>% | <d>% |
| Limite di drawdown della firm | 5% / 10% | <...> |

## Cosa significa

<Se il margine assorbe piu' drawdown del limite della firm, il vincolo
dominante non e' il rendimento: e' il margine, e l'aritmetica di §1.3 va
rifatta con quel vincolo. Coerente con BL-094: in un envelope eval il
vincolo dominante e' il drawdown, non il rendimento.>
```

- [ ] **Step 4: Commit**

```bash
git add docs/reports/g7-cfd
git commit -m "docs(0b): esprimibilita' del book CFD - domanda (iii)

Domanda ricostruita: §1.3 apre due domande e §3 ne nomina tre. Il Monte
Carlo a 1x assume 15 posizioni long concorrenti overnight dentro il cap di
margine; questo report lo verifica alla leva dichiarata dalla firm e
confronta il margine residuo con il limite di drawdown.

Se il margine assorbe piu' drawdown del limite, il vincolo dominante e' il
margine, non il rendimento (BL-094)."
```

---

## Task 5: il verdetto di 0b, l'ADR e i fixtures

**Perché:** le tre risposte diventano una decisione, e la decisione va scritta dove le decisioni di questo repo vivono: un report per l'evidenza, un ADR per la norma. Il popolamento di `allowed_products` è vietato senza ADR (PROJECT.md riga 137) — quindi l'ADR viene **prima** del codice, non dopo.

**Files:**
- Create: `docs/reports/g7-cfd/2026-09-17-verdict.md`
- Create: `docs/ADR/ADR-024-cfd-symbol-catalog.md`
- Modify: `docs/ADR/README.md` (indice)
- Modify: `policy/prop_firm/fixtures.py` (`allowed_products` per FTMO e The5ers)
- Modify: `tests/policy/test_prop_firm_golden.py`
- Modify: `docs/ORACLE_AUTOPILOT_STATUS.md` (la riga G7)

**Interfaces:**
- Consumes: i tre report di Task 2-4.
- Produces: `FirmProgramProfile.allowed_products` popolato per i profili CFD; ADR-024 con stato ACCEPTED o REJECTED; il verdetto GO / NO-GO su G7-CFD.

- [ ] **Step 1: Write the verdict, before anything else**

Creare `docs/reports/g7-cfd/2026-09-17-verdict.md`. **Il verdetto si scrive qualunque sia**, e si scrive prima di toccare i fixtures: un verdetto scritto dopo il codice è un codice con una giustificazione appiccicata.

```markdown
# G7-CFD — verdetto di Fase 0b

> Data: 2026-09-17 · Decide: <GO / NO-GO / GO CONDIZIONATO>

## Le tre risposte

| # | Domanda | Risposta | Report |
|---|---|---|---|
| i | Copertura simboli | <...> | `2026-09-17-coverage.md` |
| ii | Costo di finanziamento | <...> | `2026-09-17-financing.md` |
| iii | Esprimibilità del book | <...> | `2026-09-17-expressibility.md` |

## Il verdetto

<GO: le tre risposte sostengono G7-CFD, e il margine e' quantificato.>

<NO-GO: la ragione, in una riga, e cosa cade con essa. Se e' (i): il
traguardo G7-CFD della spec §1.3 cade, il canale prop-firm per Lane B non
esiste su single-stock CFD, e i Task 6-9 di P3 vanno riscritti — l'archivio
e la ricerca esterna restano validi, perche' non dipendono dal canale.>

<GO CONDIZIONATO: cosa deve essere vero perche' diventi GO, e come si
verifica.>

## Cosa NON e' stato verificato

<Onesta' dichiarata: cosa resta ignoto. Esempi possibili: il comportamento
dello swap su posizioni tenute a cavallo del weekend (triplo swap il
mercoledi'), la divergenza di prezzo fra il CFD e il sottostante su titoli
small cap poco liquidi, la possibilita' che la firm cambi la lista strumenti
dopo l'apertura del conto.>
```

- [ ] **Step 2: Write ADR-024**

Seguire `docs/ADR/template.md`. La decisione è: **`allowed_products` per i profili CFD si popola dalla lista strumenti della firm, con la data dello snapshot che la sostiene**, e si popola solo per le firm verificate.

```markdown
# ADR-024: Catalogo simboli CFD per i profili prop-firm

**Data:** 2026-09-17
**Status:** <ACCEPTED / REJECTED>
**Deciders:** Alin (operator)
**Supersedes:** —
**Related:** ADR-013 (versioned prop-firm rule catalog), ADR-018 (structural EV
deployment gate), ADR-020 (zero-cost data strategy), ADR-022 (MT5 Linux bridge),
BL-726 v2, Fase 0b della spec di distillazione

## Context

`FirmProgramProfile.allowed_products` (`policy/prop_firm/profile.py:257`) è
popolato **solo** per Topstep (`fixtures.py:58`, `["ES", "MES"]`). Per i
profili CFD il campo è `None`, cioè «nessun vincolo dichiarato» — che è
l'affermazione più pericolosa delle due, perché un profilo senza catalogo
dichiara di accettare tutto.

La Fase 0b ha verificato la copertura simboli dell'universo selezionato da
Lane B (`docs/reports/g7-cfd/2026-09-17-coverage.md`). Popolare il campo è
una modifica a un profilo versionato di una prop-firm: PROJECT.md riga 137
la vieta senza ADR. Questo è l'ADR.

## Decision

<Il catalogo si popola dalla lista strumenti pubblicata dalla firm, con data
e sha256 dello snapshot in `docs/firm_sources/`. Il campo contiene i simboli
nella forma canonica di Oracle (senza suffisso di broker): il suffisso è
responsabilità di `SymbolMapper` (`execution/brokers/metatrader.py:71`),
che è per-firm e non per-profilo.>

## Consequences

<Positive: un profilo CFD non dichiara piu' di accettare tutto; il governor
puo' rifiutare un ordine su uno strumento che la firm non offre, prima di
scoprirlo con un reject dal broker. Negative: il catalogo invecchia quando
la firm cambia la lista — mitigazione: il campo ha una data nello snapshot,
e `rule_version`/`source_checked_at` del profilo la registrano.>

## Alternatives considered

<Non popolare il campo e documentare il gap: scartata, perché sposta il
controllo al broker e un reject a mercato aperto è peggio di un rifiuto a
priori. Popolare con la lista completa degli strumenti MT5 della firm: scartata
perché MT5 offre piu' strumenti di quelli che la firm ammette.>
```

**Se il verdetto è NO-GO**, ADR-024 si scrive comunque — con `Status: REJECTED` e una sezione `Decision` che dice di non popolare il campo perché il canale non esiste. Un ADR REJECTED è una decisione registrata, e risparmia la prossima sessione dall'rifare la stessa domanda.

- [ ] **Step 3: Update the ADR index**

In `docs/ADR/README.md`, aggiungere la riga:

```markdown
| [024](ADR-024-cfd-symbol-catalog.md) | Catalogo simboli CFD per i profili prop-firm | <ACCEPTED/REJECTED> | Da Fase 0b; estende ADR-013 ai profili CFD |
```

- [ ] **Step 4: Populate `allowed_products` — solo se l'ADR è ACCEPTED**

In `policy/prop_firm/fixtures.py`, aggiungere a `FTMO_2_STEP_P1`, `FTMO_2_STEP_P2` e ai profili The5ers coinvolti:

```python
# ADR-024: catalogo dei single-stock CFD ammessi dalla firm.
# Fonte: docs/firm_sources/ftmo/2026-09-17-instruments.html
#        (sha256 in SNAPSHOTS.tsv, recuperato il 2026-09-17).
# Solo i titoli dell'universo Lane B che la firm copre davvero: il
# campo dichiara cosa il governor puo' ammettere, non cosa MT5 offre.
allowed_products = ([...],)
```

**Il catalogo è quello verificato, non quello sperato.** Se la copertura è parziale, `allowed_products` elenca i coperti: il governor rifiuterà gli altri, ed è esattamente ciò che deve fare.

- [ ] **Step 5: Update the golden tests**

In `tests/policy/test_prop_firm_golden.py`, accanto alle asserzioni esistenti su `FTMO_2_STEP_P1` (righe 369-372), aggiungere:

```python
        # ADR-024: il catalogo CFD e' dichiarato, non assente.
        assert FTMO_2_STEP_P1.allowed_products is not None
        assert "AAPL" not in FTMO_2_STEP_P1.allowed_products  # <verificare>
```

Sostituire l'asserzione negativa con un caso reale dal report di copertura: un ticker **coperto** deve essere presente, e — se esiste — un ticker **mancante** deve essere assente. Il test vale solo se entrambe le direzioni sono verificate; un test che asserisce solo la presenza non distingue un catalogo da una lista di tutto.

Run: `uv run pytest tests/policy/ -q`
Expected: PASS.

- [ ] **Step 6: Update STATUS.md to reflect G7**

Nella riga di G7 in `docs/ORACLE_AUTOPILOT_STATUS.md`, sostituire lo stato con quello reale e citare il verdetto:

```markdown
| **G7** | <🟢 GO / 🔴 NO-GO> — verifica di copertura, finanziamento ed esprimibilità complete il 2026-09-17: <esito in una riga>. | `docs/reports/g7-cfd/2026-09-17-verdict.md` |
```

Run: `grep -rn "G7" docs/ORACLE_AUTOPILOT_STATUS.md`
Expected: la riga aggiornata, e nessun'altra riga che contraddica il verdetto.

- [ ] **Step 7: Commit**

```bash
git add docs/reports/g7-cfd/2026-09-17-verdict.md docs/ADR/ADR-024-cfd-symbol-catalog.md docs/ADR/README.md policy/prop_firm/fixtures.py tests/policy/test_prop_firm_golden.py docs/ORACLE_AUTOPILOT_STATUS.md
git commit -m "docs(0b): verdetto G7-CFD, ADR-024 e catalogo simboli

Le tre risposte diventano un verdetto scritto, e il verdetto precede il
codice: un verdetto scritto dopo e' un codice con una giustificazione
appiccicata.

ADR-024 prima dei fixtures: PROJECT.md vieta di modificare un profilo
versionato di una prop-firm senza ADR. allowed_products smette di essere
None sui profili CFD - None dichiara di accettare tutto."
```

---

> **CANCELLO.** Da qui in poi il piano presuppone che 0b abbia prodotto un GO, o un GO CONDIZIONATO con le condizioni soddisfatte. Se il verdetto è NO-GO, i Task 6-9 **restano validi come distillazione** — archivio, ricerca esterna e sostituzioni non dipendono dal canale prop-firm — ma la loro motivazione cambia, e il paragrafo «Perché» di ciascuno va riscritto prima di partire. Non eseguirli con la vecchia motivazione: una distillazione fatta per liberare spazio per un traguardo che non esiste è una scusa, non un piano.

---

## Task 6: l'archivio con tag

**Perché:** `genetics/` (41 file, 7.553 LOC) è congelato da ROADMAP §14 finché la factory non produce almeno un edge APPROVED; i 35 moduli off-path di `analytics/strategy/` (9.850 LOC) non sono raggiungibili da nessun percorso di produzione; `experiments/` (13 file, 1.325 LOC) è il registro sperimentale di un motore congelato. Insieme: **89 file e 18.728 LOC** che escono dal repository. **Un tag git è l'archivio:** ogni riga resta recuperabile, e il recupero è una riga di comando.

### Una correzione al criterio di uscita della spec §4

La spec §4 fissa per la Fase 3 il criterio *«LOC dentro il confine in discesa»*, con evidenza `.scratch/boundary2.py`. **Quel criterio, come scritto, non è raggiungibile archiviando questo codice**, e vale la pena dirlo prima di eseguire invece di scoprirlo dopo.

Il motivo è nella definizione stessa del confine (§1.4): «tutto salvo un elenco esplicito di esclusione». `genetics/` e `experiments/` sono già in `outside_dirs`; i 35 moduli off-path di `analytics/strategy/` sono già classificati fuori dalla regola generata (P2 Task 2). Sono cioè **già fuori dal confine**: archiviarli riduce il repository, non il confine. Misurato dopo l'archivio: IN resta **328 moduli / 48.207 LOC**, OUT scende da 454/97.195 a 365/78.467.

Il criterio giusto per questo task è quindi **repository più piccolo e CI più corta**, ed è quello che il task verifica. La riduzione *dentro* il confine è una decisione diversa, e va presa sapendo questo:

| | moduli | LOC |
|---|---:|---:|
| Confine dichiarato oggi (§1.4) | 328 | 48.207 |
| Percorso di produzione reale — chiusura dei 6 root di Lane B | **39** | **9.441** |
| Rapporto | 8,4× | 5,1× |

La chiusura dei sei root di produzione misura **39 moduli / 9.441 LOC** (`scripts/measure/boundary.py` con `PRODUCTION_ROOTS` come unica radice). Il confine al 76% è cinque volte il percorso che serve a Lane B — coerente con la §1.4, che lo dice: *«a questa ampiezza il confine non distilla, certifica»*. Restringere il confine a quella chiusura significherebbe però escludere `alerting/`, `core.oms*`, `policy.prop_firm.*` — cioè il risk kernel e il percorso ordini, che produzione **sono** anche se Lane B non li tocca oggi. **Non è una decisione di misura, è una decisione di rischio**, e appartiene all'utente con il numero davanti. Step 8 la consegna.

**Files:**
- Create: `docs/archive/DISTILLAZIONE-2026-09-17.md` (il registro dell'archivio)
- Delete (`git rm`): `genetics/`, `experiments/`, i moduli off-path di `analytics/strategy/`, `tests/genetics/`
- Modify: `pyproject.toml`, `Makefile`, `config/boundary.yaml`, `scripts/README.md`, `tests/unit/test_scripts_admission.py`
- Modify: `config/boundary.snapshot.json` (rigenerato)

**Interfaces:**
- Consumes: `scripts/measure/boundary.py`, `config/boundary.yaml` (P2); il verdetto di Task 5.
- Produces: il tag `archive/pre-distillation-2026-09-17`; il confine ridotto.

- [ ] **Step 1: Pre-flight — misurare cosa dipende da ciò che sparisce**

```bash
uv run python scripts/measure/boundary.py
uv run python scripts/measure/dirloc.py . genetics experiments analytics/strategy
```

Poi, per ciascuno dei tre insiemi, l'inventario dei consumatori **dentro il confine**:

```bash
grep -rn "^from genetics\|^import genetics\|from genetics\." --include='*.py' core market execution policy analytics agents apps alerting application
grep -rn "^from experiments\|^import experiments" --include='*.py' core market execution policy analytics agents apps alerting application
```

Expected: **nessun risultato.** Se ne compare uno, quel modulo non è archiviabile: fermarsi e annotare qual è e perché. Non risolvere l'import per poter archiviare: significa che la dipendenza è reale, cioè che l'insieme non è morto.

- [ ] **Step 2: Generate the removal list from the rule, not from a hand list**

```bash
uv run python .scratch/write_archive_list.py
```

Se `write_archive_list.py` non esiste, scriverlo in `.scratch/` (gitignored): legge `config/boundary.yaml`, chiama `off_path_strategy()`, e scrive un file con un modulo per riga in notazione path (`analytics/strategy/lorentzian.py`). **Non trascrivere i 35 nomi a mano:** la lista esiste già come output della regola, e una seconda lista scritta a mano è la deriva che P2 è stato costruito per impedire.

Verificare che il conteggio sia quello atteso:

```bash
wc -l .scratch/archive-list.txt
```

Expected: 35.

- [ ] **Step 3: Tag before removing**

```bash
git tag -a archive/pre-distillation-2026-09-17 -m "Stato prima della distillazione: genetics, experiments e i 35 moduli off-path di analytics/strategy. Recupero: git checkout archive/pre-distillation-2026-09-17 -- <path>"
git tag -l 'archive/*'
```

**Il tag precede la rimozione.** Un tag creato dopo è un tag che non contiene ciò che è stato rimosso.

- [ ] **Step 4: Create the archive branch and remove**

```bash
git switch -c distillazione/archivio-2026-09-17
git rm -r genetics experiments
git rm -r $(cat .scratch/archive-list.txt)
git rm -r tests/genetics
```

Il tag cita `tests/genetics/` perché è l'evidenza del motore archiviato: resta recuperabile, e non ha senso tenere in CI 224 file di test per un motore congelato.

**Prima di committare**: `git status` per rivedere l'elenco, e verificare che nessun path fuori dai tre insiemi sia finito nella rimozione.

- [ ] **Step 5: Fix the registrations**

Ogni posto che nomina i package rimossi va potato, altrimenti il fallimento arriva più tardi e più confuso:

- `pyproject.toml`: rimuovere `genetics` da `[tool.importlinter] root_packages`, dal contratto "core is a leaf" e dagli altri `forbidden_modules`, e da `forbidden_modules` del Contratto A; rimuovere `"genetics*"` da `[tool.setuptools.packages.find] include`; rimuovere il gruppo `[dependency-groups] genetics = ["deap>=1.4.4"]`. **`deap` resta in `[project] dependencies`**: è dichiarato lì (riga ~35) oltre che nel gruppo, e toglierlo da `dependencies` cambia `uv.lock` — una modifica che va decisa guardando se qualcos'altro usa `deap`, non come effetto collaterale di un archivio. Se nessuno lo usa, aprire un backlog item: una dipendenza usata da zero moduli è un problema separato, con la sua verifica;
- `config/boundary.yaml`: rimuovere `genetics` da `outside_dirs` (non esiste più) e ogni riferimento;
- `Makefile`: `typecheck` perde `genetics/`;
- `tests/unit/test_architecture_boundaries.py`: rimuovere `"genetics"` da `FIRST_PARTY`, da `ALLOWED` e dalle liste di `forbidden`;
- `scripts/README.md` e `tests/unit/test_scripts_admission.py`: verificare che nessuno script ammesso importi i moduli rimossi — la verifica di Task 1 Step 1 lo ha già stabilito, ma il test lo riasserisce;
- `config/boundary.snapshot.json`: rigenerato.

- [ ] **Step 6: Regenerate and verify**

```bash
uv run python scripts/measure/boundary.py --snapshot
uv run python scripts/measure/boundary.py --check
uv run lint-imports
uv run ruff check .
uv run mypy core/ market/ analytics/ execution/ agents/ policy/ application/ alerting/ apps/ scripts/measure/
uv run pytest tests/ -q
```

Expected:
- `confine invariato`, `ARCHI DENTRO -> FUORI: 0`;
- **IN invariato a 328 moduli / 48.207 LOC** e **OUT sceso a 365 moduli / 78.467 LOC** — i tre insiemi erano già fuori dal confine (vedi la correzione in testa al task): quello che cambia è il repository, non la partizione;
- `du -sh .` misurato prima e dopo, riportato nel registro;
- tutti i controlli verdi, test inclusi.

**Se un test cade**, leggerne il nome prima di toccarlo: un test che fallisce perché importava codice archiviato è rumore e sparisce con il codice; un test che fallisce per un'altra ragione è una regressione, e l'archivio va ridotto finché non sparisce.

**Se IN non è 328**: qualcosa che era classificato fuori è finito dentro, o viceversa. Fermarsi e leggere il diff dello snapshot — non è un dettaglio, è la partizione che si è mossa.

- [ ] **Step 7: Write the register and commit**

Creare `docs/archive/DISTILLAZIONE-2026-09-17.md`:

```markdown
# Distillazione 2026-09-17 — cosa è stato archiviato

> Tag: `archive/pre-distillation-2026-09-17`
> Recupero: `git checkout archive/pre-distillation-2026-09-17 -- <path>`
> Spec: §3 Fase 3 · Motivo: nessun percorso di produzione li raggiunge

| Insieme | File | LOC | Perché è fuori |
|---|---:|---:|---|
| `genetics/` | 41 | 7.553 | Congelato da ROADMAP §14: il motore di ricerca è la factory ancorata alle fonti, non il catalogo al buio |
| moduli off-path `analytics/strategy/` | 35 | 9.850 | Non raggiungibili dai `production_roots` di `config/boundary.yaml`; la lista è generata, non scritta |
| `experiments/` | 13 | 1.325 | Registro sperimentale del motore congelato |
| `tests/genetics/` | — | — | L'evidenza del motore archiviato |

**Cosa riportarli indietro.** Il tag è un punto di ripristino completo. Se la
factory produce un edge APPROVED e G10-G14 si scongelano, il recupero è:

    git checkout archive/pre-distillation-2026-09-17 -- genetics tests/genetics

**Cosa non è stato archiviato, e perché.** `analytics/strategy/signals` e gli
altri moduli on-path restano: `analytics/qualification/walkforward.py` li usa,
e la qualifica è produzione.

**Cosa questo archivio NON ha ridotto.** I tre insiemi erano già fuori dal
confine dichiarato (`config/boundary.yaml`): questa è una riduzione del
**repository** (89 file, 18.728 LOC), non del confine. Il confine resta
328 moduli / 48.207 LOC, contro una chiusura di produzione reale di
39 moduli / 9.441 LOC. Restringerlo a quella chiusura escluderebbe il risk
kernel e il percorso ordini: è una decisione di rischio, non di misura —
vedi «La decisione che questo archivio lascia aperta», in coda.
```

```bash
git add -A
git commit -m "refactor(P3): archivio con tag - genetics, experiments, off-path strategy

89 file e 18.728 LOC fuori dal repository: genetics/ (7553 LOC, congelato da
ROADMAP §14), experiments/ (1325 LOC, registro del motore congelato) e i 35
moduli off-path di analytics/strategy/ (9850 LOC, non raggiungibili dai
production_roots).

Tag archive/pre-distillation-2026-09-17 PRIMA della rimozione: ogni riga e'
recuperabile con un git checkout. La lista dei 35 moduli e' generata dalla
regola, non trascritta.

I tre insiemi erano GIA' fuori dal confine dichiarato: il confine resta
328 moduli/48207 LOC. Questa e' una riduzione del repository, non della
partizione - il criterio 'LOC dentro il confine in discesa' di spec §4 non
e' raggiungibile archiviando codice gia' escluso."
```

- [ ] **Step 8: Hand back the two decisions**

Creare in coda al registro `docs/archive/DISTILLAZIONE-2026-09-17.md`:

```markdown
## La decisione che questo archivio lascia aperta

Il confine dichiarato tiene **328 moduli / 48.207 LOC**. La chiusura dei sei
root del percorso di produzione (Lane B → paper → qualifica) è **39 moduli /
9.441 LOC**: un fattore 5.

Restringere il confine a quella chiusura è **possibile e misurabile**, ma non
è una decisione di misura: escluderebbe `alerting/`, `core.oms*`,
`core.ledger*`, `policy.prop_firm.*` — cioè il risk kernel e il percorso
ordini. Sono produzione anche se Lane B non li tocca oggi, e il giorno in cui
Lane B va in paper (P1 Fase 0d) li tocca.

| opzione | dentro | cosa esclude |
|---|---:|---|
| Confine attuale (§1.4) | 328 moduli, 48.207 LOC | niente di ciò che è produzione |
| Chiusura di Lane B | 39 moduli, 9.441 LOC | risk kernel, percorso ordini, alerting |
| Via di mezzo: chiusura di Lane B ∪ percorso ordini (Contratto B) | <N> moduli, <L> LOC | il resto di analytics e agents |

La terza riga si misura: è la chiusura dell'unione dei root di produzione e
dei moduli del Contratto B (`tests/unit/test_order_path_contract.py`,
`ORDER_PATH_GLOBS`). Misurarla è il primo passo, e non è fatto da questo
piano — appartiene a chi decide, con il numero davanti.

**Non decidere qui.** La decisione si prende con l'utente presente, come il
merge del branch di archivio e la sorte di `deep-task-a`.
```

## Il merge

Il branch `distillazione/archivio-2026-09-17` resta. **Non si mergia**: il merge su `main` è fuori dal run autonomo (§5), e la decisione sui 63 commit non mergiati (spec §6 R5) si prende con l'utente presente — insieme a quella della sezione precedente.

---

## Task 7: la ricerca esterna sui quattro assi

**Perché:** la spec §3 Fase 3 chiede quattro assi, e ognuno ha una ragione concreta: sostituire codice custom con OSS (meno codice da mantenere è l'unico modo di far scendere la superficie), infrastruttura free/self-hosted ($0 è un vincolo duro), tool di systematic trading esistenti (non ricostruire ciò che è maturo altrove), fonti dati per allargare l'universo di Lane B (l'universo è la strategia).

**Files:**
- Create: `docs/research/2026-09-17-ricerca-esterna.md`

**Interfaces:**
- Consumes: niente di codice.
- Produces: un documento con, per ogni asse, candidati valutati con criteri identici e una raccomandazione con il suo costo.

- [ ] **Step 1: Define the criteria once, before searching**

Scriverli in testa al documento, e applicarli a tutti i candidati di tutti gli assi. I criteri non si aggiungono dopo aver visto un candidato che piace.

```markdown
| criterio | perché |
|---|---|
| Costo | $0/mese, senza carta (ADR-020). Un servizio che richiede una carta è escluso anche se il piano gratuito basta |
| Self-hosted o OSS | il sistema deve poter girare sulla macchina dell'operatore |
| Licenza | compatibile con l'uso del repo; nessuna licenza che vieti l'uso commerciale |
| Attività | commit negli ultimi 12 mesi, o release stabile con manutentore noto |
| Costo di adozione | LOC rimosse vs LOC di integrazione: un sostituto che costa più di quello che rimpiazza non è un sostituto |
| Rischio di lock-in | quanto costa uscirne |
```

- [ ] **Step 2: Search the four axes**

Per ciascun asse, cercare con i server MCP di ricerca (Tavily primario, SearXNG secondario) e **citare la fonte** di ogni affermazione. `awesome-systematic-trading`: il BOM è già stato aggiornato in agosto, quindi la ricerca è un **aggiornamento differenziale**, non un rifacimento — leggere cosa c'era e cercare solo il nuovo.

1. **Sostituzione di codice custom con OSS.** Candidati già noti dal repo: la dashboard (Task 8), `alerting/` (Task 9), e i moduli di reportistica. Per ognuno: esiste un OSS maturo? È già installato (nautilus, vectorbt, polars, quantstats, pyfolio, purgedcv, defused-sharpe)?
2. **Infrastruttura free/self-hosted.** Il repo ha già docker, systemd, Postgres, QuestDB (deferred), Qdrant (deferred). Cercare solo ciò che risolve un problema **attuale**: non aggiungere servizi senza un ADR che dimostri il bisogno (PROJECT.md riga 140).
3. **Tool di systematic trading esistenti.** Aggiornamento del BOM `awesome-systematic-trading`. Cercare ciò che è cambiato da agosto, non l'universo intero.
4. **Fonti dati per allargare l'universo di Lane B.** L'universo è la strategia: 120 ticker SimFin PIT. Fonti free verificate (memoria `free-financial-data-verified`, ADR-020), con gap dichiarati. La domanda è: quale fonte free aggiunge **small/mid cap USA con date PIT**? Senza il PIT non si aggiunge niente, perché il fattore value senza PIT è lookahead.

- [ ] **Step 3: Write the document**

Per ogni asse: i candidati, la tabella dei criteri, la raccomandazione, e — per i candidati scartati — **la ragione dello scarto in una riga**. Un candidato scartato senza ragione scritta viene riproposto la prossima volta.

La sezione finale è quella che conta:

```markdown
## Cosa vale la pena fare, in ordine

| # | Azione | LOC rimosse | Costo | Rischio | Prerequisito |
|---|---|---:|---|---|---|
| 1 | <...> | ~<N> | $0 | <basso/medio/alto> | <...> |

## Cosa NON vale la pena fare, e perché

| Candidato | Perché no |
|---|---|
| <...> | <una riga> |

## Cosa non è stato possibile verificare

<...>
```

- [ ] **Step 4: Commit**

```bash
git add docs/research/2026-09-17-ricerca-esterna.md
git commit -m "docs(P3): ricerca esterna sui quattro assi

OSS in sostituzione del custom, infrastruttura free/self-hosted, tool di
systematic trading (aggiornamento differenziale del BOM, non rifacimento),
fonti dati per allargare l'universo di Lane B. Criteri definiti prima della
ricerca e applicati a tutti i candidati: costo, self-hosted, licenza,
attivita', costo di adozione, lock-in.

Per ogni asse, anche la sezione 'cosa NON vale la pena fare': un candidato
scartato senza ragione scritta viene riproposto la prossima volta."
```

---

## Task 8: sostituzione — la dashboard

**Perché:** `apps/dashboard/` è 181 MB su disco, 43 file fra `.tsx` e `.ts`, React + Vite + nginx, un job di CI dedicato (`npm ci`, `npm run build`, `npm run test`, `npm audit`), per **un operatore singolo che guarda i grafici**. È la prima candidata della spec §3 Fase 3.

**Files:**
- Create: `docs/reports/distillation/2026-09-17-dashboard.md`
- Modify (solo se il verdetto è GO): `apps/dashboard/`, `pyproject.toml` (`[project.optional-dependencies] dashboard`)

**Interfaces:**
- Consumes: l'asse 1 e l'asse 2 della ricerca (Task 7).
- Produces: un verdetto scritto — **SOSTITUIRE** o **NON SOSTITUIRE** — con i numeri che lo sostengono.

- [ ] **Step 1: Measure what it actually is**

```bash
du -sh apps/dashboard apps/dashboard/node_modules
find apps/dashboard/src -name '*.tsx' -o -name '*.ts' | wc -l
wc -l $(find apps/dashboard/src -name '*.tsx' -o -name '*.ts')
```

Misurato durante la stesura: **181 MB** per `apps/dashboard/`, **43 file** fra `.tsx` e `.ts`. Riportare i numeri reali al momento dell'esecuzione, non questi.

Poi l'inventario delle funzioni: quali pagine esistono (`src/routes/`), quali dati consumano (`src/hooks/`, `src/components/charts/`), e **quali di quelle funzioni l'operatore usa davvero**. Una dashboard che espone dieci viste di cui se ne guardano due è un candidato alla sostituzione con due viste; una dashboard con l'export CSV usato quotidianamente non lo è.

- [ ] **Step 2: Establish the requirement, not the feature list**

Scrivere la lista delle funzioni **necessarie** e la loro frequenza d'uso dichiarata dall'operatore. Se l'operatore non è disponibile, mettere la domanda nel report come bloccante — non dedurre la risposta dal codice, che dice cosa la dashboard fa, non cosa serve.

- [ ] **Step 3: Evaluate the candidates against the Task 7 criteria**

I candidati plausibili per un operatore singolo: un servizio self-hosted di dashboarding (Grafana è già nello stack? se sì, è il candidato ovvio), una pagina statica generata dal report Python (`quantstats` produce HTML tearsheet ed è già una dipendenza), o il terminale.

Per ognuno: LOC rimosse, LOC di integrazione, costo, e cosa **non** copre.

- [ ] **Step 4: Write the verdict**

```markdown
# Distillazione — la dashboard custom

> Data: 2026-09-17 · Verdetto: <SOSTITUIRE / NON SOSTITUIRE>

## Cos'è oggi

| | |
|---|---|
| Disco | <N> MB |
| File `.tsx`/`.ts` | <N> |
| LOC | <N> |
| Dipendenze npm | <N> |
| Job di CI | `frontend` in `.github/workflows/ci.yml` |

## Cosa serve davvero

<Le funzioni necessarie e la loro frequenza. Fonte: dichiarazione
dell'operatore, o "non dichiarata" — e in quel caso il verdetto e' in attesa.>

## I candidati

| Candidato | Copre | Non copre | LOC rimosse | LOC di integrazione | Costo |
|---|---|---|---|---|---|

## Il verdetto

<...>

## Se il verdetto e' SOSTITUIRE: cosa resta da fare

1. Rimuovere `apps/dashboard/`.
2. **Il job `frontend` di `.github/workflows/ci.yml` (righe 91-110) si rompe.**
   `.github/` e' fuori dalla giurisdizione di questo piano (CLAUDE.md,
   `do-not-touch`): il job va rimosso o riscritto **dall'utente**, e questo
   report e' la richiesta. Senza quella modifica la CI resta rossa.
3. `pyproject.toml`: rimuovere il gruppo `[project.optional-dependencies]
   dashboard` se nessuno lo usa piu'.
4. `docs/INDEX.md`: aggiornare se nomina la dashboard.
```

**Il punto 2 è la ragione per cui questo task può finire in NO-GO operativo:** sostituire la dashboard senza poter toccare `.github/` lascia la CI rossa. Se l'utente non è disponibile a modificare il job, il verdetto corretto è **NON SOSTITUIRE ADESSO**, con il report che spiega cosa sbloccherebbe.

- [ ] **Step 5: Commit**

```bash
git add docs/reports/distillation/2026-09-17-dashboard.md
git commit -m "docs(P3): valutazione della dashboard custom

181 MB su disco e 43 file TSX per un operatore singolo che guarda i
grafici. Valutata contro i criteri della ricerca esterna, con la lista
delle funzioni davvero necessarie.

Se il verdetto e' SOSTITUIRE, il job frontend di ci.yml si rompe e .github/
e' do-not-touch: il report e' la richiesta di modifica, non la modifica."
```

---

## Task 9: sostituzione — `alerting/`

**Perché:** `alerting/` è 1.049 LOC su 4 file (`channels.py`, `events.py`, `types.py`, `__init__.py`) per notificare l'operatore. È la seconda candidata della spec §3 Fase 3. Rispetto alla dashboard ha un vantaggio e uno svantaggio: è piccola e ben isolata dietro un Protocol (`execution/runner.py:75-79`, BL-734), quindi sostituirla è un lavoro contenuto; ma è sulla catena di produzione, quindi un errore si scopre quando un alert non arriva.

**Files:**
- Create: `docs/reports/distillation/2026-09-17-alerting.md`
- Modify (solo se il verdetto è GO): `alerting/`, `execution/runner.py`

**Interfaces:**
- Consumes: l'asse 1 e l'asse 2 della ricerca (Task 7); il Protocol di `execution/runner.py:75`.
- Produces: un verdetto scritto, e — se GO — un adattatore che implementa lo stesso Protocol.

- [ ] **Step 1: Map the surface**

```bash
wc -l alerting/*.py
grep -n 'Alerter\|Protocol' execution/runner.py
```

L'inventario: quali canali esistono (webhook? Telegram? file?), quale Protocol devono soddisfare, e quali test li coprono (`tests/unit/test_alerting_channels.py`, `tests/unit/test_alerting_events.py` — la periferia di ruff in `pyproject.toml` li nomina).

- [ ] **Step 2: Evaluate against the Task 7 criteria**

Candidati plausibili self-hosted e a $0: `ntfy`, `Apprise`, `Grafana Alerting` (se Grafana è già nello stack), `Uptime Kuma`. Per ognuno: copre i canali usati? regge il volume? cosa serve per ospitarlo (un container è un servizio nuovo, e PROJECT.md riga 140 chiede un ADR che dimostri il bisogno)?

**Il confronto è LOC-contro-LOC.** `alerting/` sono 1.049 LOC; un servizio self-hosted più un adattatore sono N LOC di adattatore più un container da mantenere. Se l'adattatore è 300 LOC e il container richiede un ADR, il sostituto costa **più** di quello che rimpiazza, e il verdetto è NON SOSTITUIRE — che è un risultato.

- [ ] **Step 3: Write the verdict and, if GO, the adapter**

```markdown
# Distillazione — `alerting/`

> Data: 2026-09-17 · Verdetto: <SOSTITUIRE / NON SOSTITUIRE>

## Com'è oggi

| | |
|---|---|
| LOC | <N> su <K> file |
| Canali | <...> |
| Protocol | `execution/runner.py:<riga>` |
| Test | `tests/unit/test_alerting_*.py` |

## I candidati

| Candidato | Copre i canali | LOC adattatore | Servizio da ospitare | ADR necessario | Costo totale |
|---|---|---|---|---|---|

## Il verdetto

<Il confronto e' LOC-contro-LOC: se l'adattatore piu' il servizio costano piu'
delle 1049 LOC che rimpiazzano, e il servizio richiede un ADR che dimostri il
bisogno (PROJECT.md), il verdetto e' NON SOSTITUIRE.>

## Se il verdetto e' SOSTITUIRE

<L'adattatore implementa lo stesso Protocol di execution/runner.py: nessuna
modifica al runner. I test esistenti di alerting/ restano come specifica:
se non passano contro l'adattatore, l'adattatore non e' un sostituto.>
```

**Il test di sostituibilità è già scritto:** `tests/unit/test_alerting_channels.py` e `test_alerting_events.py` descrivono il comportamento atteso. Un adattatore che li fa passare è un sostituto; uno che richiede di cambiarli è un comportamento nuovo, e va detto.

- [ ] **Step 4: Commit**

```bash
git add docs/reports/distillation/2026-09-17-alerting.md
git commit -m "docs(P3): valutazione di alerting/ contro un servizio self-hosted

1049 LOC su 4 file, ben isolate dietro un Protocol (BL-734): sostituirle e'
un lavoro contenuto, ma sono sulla catena di produzione, quindi un errore si
scopre quando un alert non arriva.

Il confronto e' LOC-contro-LOC: adattatore piu' servizio contro le 1049 LOC
rimosse. Se il sostituto costa piu' di quello che rimpiazza, il verdetto e'
NON SOSTITUIRE."
```

---

## Self-Review

**1. Copertura della spec**

| Requisito spec | Task |
|---|---|
| §1.3 — G7 su firm CFD con single-stock CFD | 2, 5 |
| §1.3 (i) — copertura simboli, passo bloccante | 1, 2 |
| §1.3 (ii) — costo dello swap su hold trimestrale | 3 |
| §1.3 (iii) — esprimibilità del book *(ricostruita, dichiarata)* | 4 |
| §3 Fase 0b — ricerca web con fonte primaria citata, doc in `docs/firm_sources/` | 2, 3, 4 |
| §3 Fase 0b — popolamento di `allowed_products` per i profili CFD | 5 |
| PROJECT.md riga 137 — ADR prima di toccare i fixtures | 5 Step 2-4 |
| §3 Fase 3 — archivio con tag di `genetics/`, `experiments/`, off-path `analytics/strategy/` | 6 |
| §3 Fase 3 — elenco off-path generato, non scritto a mano | 6 Step 2 |
| §3 Fase 3 — ricerca esterna sui quattro assi | 7 |
| §3 Fase 3 — prima candidata: la dashboard custom | 8 |
| §3 Fase 3 — seconda candidata: `alerting/` | 9 |
| §4 — verifica di 0b: tre domande risposte con fonte primaria citata | 2, 3, 4, 5 |
| §4 — verifica di Fase 3: LOC dentro il confine in discesa, CI verde | 6 Step 6 — **criterio corretto**: vedi la nota in testa a Task 6. I tre insiemi sono già fuori dal confine, quindi archiviarli riduce il repository (89 file, 18.728 LOC), non la partizione. Il criterio corretto per questo task è repository più piccolo + CI verde, ed è quello che Step 6 verifica |
| §5 — niente push, merge, `branch -D`, `worktree remove` | Global Constraints, 6 Step 8 |
| §7 — $0/mese, nessun dato a pagamento | Task 7 Step 1 (criterio «Costo») |

**Non coperto da P3:** tutto ciò che è P1 (prereg v2, IC screen, runtime EOD) e P2 (igiene, contratti, split CLI). Il rimando è nella §3.1 della spec.

**2. Placeholder scan**

Nessun `TBD`/`TODO`. I punti che sembrano segnaposto:

- le tabelle dei report di Task 2-4 hanno celle `<...>`: sono **celle da compilare con numeri letti da una fonte citata**, ed è la forma giusta per un report di verifica — il piano non può sapere in anticipo quanti ticker FTMO copre. Ogni cella ha accanto la colonna o la riga «Fonte», e la regola è scritta: nessun numero senza fonte;
- i Task 8 e 9 hanno verdetti a due esiti possibili **per costruzione**: entrambi sono risultati, e il piano dice cosa significa ciascuno. Un piano di sostituzione con un solo esito possibile non è una valutazione;
- `docs/firm_sources/*.symbols` è un passaggio di trascrizione umana, dichiarato come tale in Task 2 Step 3, con l'istruzione di non derivarlo da HTML con una regex.

**3. Coerenza dei tipi**

- `LaneBBacktestResult.rebalance_holdings: list[list[str]]` — Task 1 Step 3; consumato da `selected_universe` in Task 1 Step 6 e asserito in `test_holdings_are_index_aligned_with_dates`. Coerente.
- `selected_universe(result) -> dict[str, int]` — Task 1; usato da `check_coverage` (che riceve `Mapping[str, int]`) e dal flusso `--universe` di Task 2 Step 4. Coerente.
- `check_coverage(universe, tradable) -> CoverageReport` — Task 1 Step 6; il test di Step 5 lo chiama con `tradable` come keyword, e `main()` lo chiama posizionalmente. Entrambe le forme valgono perché il secondo parametro è posizionale-or-keyword. Coerente.
- `CoverageReport.covered` / `.missing` sono `tuple[str, ...]` ordinati; i test li confrontano con tuple. `missing_selections`, `total_selections` sono `int`; `coverage_by_selection` è una property `float`. Coerente fra Task 1 Step 5 e Step 6.
- `swap_annual_cost` / `net_annual_return` / `breakeven_swap_pct` — Task 3 Step 3; i test di Step 1 li usano con argomenti keyword, con gli stessi nomi dei parametri. Coerente.
- `parse_symbol_list(path) -> set[str]` — Task 1 Step 6, usata in Task 2 Step 2 sul formato descritto in Task 2 Step 3 (un simbolo per riga, `#` commento). Coerente.
- Il tag `archive/pre-distillation-2026-09-17` — creato in Task 6 Step 3, citato nel registro di Step 7 e nel comando di recupero di Step 7. Stesso nome in entrambi i posti.

**4. Dipendenze fra task**

```
P1 Task 5 ──> Task 1 (rebalance_holdings atteso)
P2 (boundary.py, boundary.yaml) ──> Task 6
Task 1 ──> Task 2 ──> Task 3 ──> Task 4 ──> Task 5
                                    │
                              ┌─────┴───── CANCELLO ─────┐
                              │                          │
Task 6 (archivio)  Task 7 (ricerca)  Task 8 (dashboard)  Task 9 (alerting)
```

Task 1 richiede P1 Task 5 perché `rebalance_holdings` si popola nello stesso punto del loop in cui P1 popola `rebalance_composite_scores`; farli in due passaggi sullo stesso codice significa toccarlo due volte. Task 6 richiede P2 per la regola generata. Task 7 precede 8 e 9 perché entrambi consumano i suoi criteri e i suoi candidati.

**5. Cosa questo piano NON fa**

Non promuove Lane B. Non costruisce niente attorno a G7-CFD: il Task 5 produce una decisione, e i Task 6-9 producono una riduzione che vale **anche se il verdetto è NO-GO**, perché archivio, ricerca e sostituzioni non dipendono dal canale. È la ragione per cui 0b è in Fase 0: si scopre prima di costruirci sopra.

Non riduce il confine. Questo piano riduce il **repository** di 89 file e 18.728 LOC, e corregge il criterio di spec §4: il confine dichiarato è "tutto salvo un elenco di esclusione", quindi archiviare codice già escluso non lo restringe. La riduzione dentro il confine è una decisione di rischio — escluderebbe il risk kernel e il percorso ordini — e Step 8 di Task 6 la consegna con i tre numeri davanti, senza deciderla.

Non decide il merge. Il branch dell'archivio resta, e la decisione sui 63 commit non mergiati (spec §6 R5) si prende con l'utente presente.

Non tocca `.github/`. Il Task 8 arriva a un punto in cui la conclusione giusta richiederebbe di rimuovere il job `frontend` da `ci.yml`, e consegna la richiesta invece di eseguirla: `.github/` è `do-not-touch` (CLAUDE.md). Il Task 6 non ha questo problema — il job `architecture` legge `root_packages` da `pyproject.toml`, che il piano aggiorna.