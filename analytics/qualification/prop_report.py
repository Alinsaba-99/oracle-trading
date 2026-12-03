"""Evidence rendering for G5-PROP-GUARD-V1 (not an approval or certification)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from analytics.qualification.prop_evaluator import (
    LadderSummary,
    MonteCarloSummary,
    PhaseSummary,
    QDayMode,
    ReplaySummary,
)
from analytics.qualification.prop_profiles import PropProfile

CostStress = Literal[1, 2]


@dataclass(frozen=True, slots=True)
class Impact:
    book: str
    cost_mult: CostStress
    net_sharpe: float | None
    cagr: float | None
    annual_vol: float | None
    max_drawdown: float | None
    sharpe_by_year: dict[str, float | None]
    max_single_weight: float
    max_marked_weight: float
    max_gross: float
    max_marked_gross: float
    max_abs_net: float
    luna_net_model: float | None
    luna_net_observed_subtotal: float | None
    luna_unobserved_4h_bars: int
    luna_portfolio_net: float
    worst_4h_daily_dd: float
    worst_1h_intrabar_dd: float
    worst_1h_complete_dd: float | None
    total_days: int
    complete_days: int
    days_le_3pct: int
    days_le_5pct: int
    daily_limit_breach_dates: tuple[str, ...]
    soft_stop_dates: tuple[str, ...]
    complete_days_le_3pct: int
    complete_days_le_5pct: int
    soft_stops: int
    strict_qualifying_days: int
    relaxed_qualifying_days: int
    strict_qualifying_closures: int
    missing_trade_closures: int
    execution_cap_exceptions: int
    risk_floor_overrides: int
    emergency_cost_usd: float
    pending_stop_at_end: bool
    pending_risk_exit_symbols: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FrozenBaseline:
    cost_mult: CostStress
    net_sharpe: float | None
    cagr: float | None
    annual_vol: float | None
    max_drawdown: float | None
    sharpe_by_year: dict[str, float | None]
    max_single_weight: float
    bars_with_net: int


@dataclass(frozen=True, slots=True)
class Tier:
    account_size_usd: float
    cost_mult: CostStress
    orders_requested: int
    orders_truncated: int
    order_fraction: float
    entries_requested: int
    entries_truncated: int
    entry_fraction: float
    notional_requested_usd: float
    notional_truncated_usd: float
    notional_fraction: float
    net_sharpe: float | None
    no_floor_sharpe: float | None
    delta_sharpe: float | None
    cap_exceptions: int
    risk_floor_overrides: int


@dataclass(frozen=True, slots=True)
class ReplayCell:
    cost_mult: CostStress
    mode: QDayMode
    result: ReplaySummary


@dataclass(frozen=True, slots=True)
class MonteCarloCell:
    account_size_usd: float
    cost_mult: CostStress
    mode: QDayMode
    next_account_size_usd: float | None
    result: MonteCarloSummary


@dataclass(frozen=True, slots=True)
class PropEvidence:
    contract: str
    report_date_utc: str
    branch: str
    head: str
    source_sha256: dict[str, str]
    manifest_sha256: str
    registry_sha256_before: str
    registry_sha256_after: str
    registry_alpha_before: int
    registry_alpha_after: int
    dataset: str
    discovery_digest: str
    dataset_pin_sha256: str
    discovery_files: int
    discovery_klines: int
    discovery_funding: int
    first_kline_utc: str
    last_kline_utc: str
    holdout_start_utc: str
    holdout_files_opened: int
    holdout_rows_read: int
    first_economic_day: str
    last_economic_day: str
    economic_days: int
    bootstrap_indices_sha256: str
    bootstrap_n_paths: int
    bootstrap_horizon_days: int
    bootstrap_mean_block_days: float
    bootstrap_seed: int
    python_version: str
    numpy_version: str
    polars_version: str


@dataclass(frozen=True, slots=True)
class PropReport:
    evidence: PropEvidence
    profiles: tuple[PropProfile, ...]
    frozen_raw: tuple[FrozenBaseline, ...]
    impact: tuple[Impact, ...]
    rolling: tuple[ReplayCell, ...]
    monte_carlo: tuple[MonteCarloCell, ...]
    tiers: tuple[Tier, ...]


def _fmt(x: float | None, spec: str = ".3f") -> str:
    return "—" if x is None else format(x, spec)


def _usd(x: float | None) -> str:
    if x is None:
        return "—"
    return f"{'−' if x < 0 else ''}${abs(x):,.2f}"


def _pct(x: float | None) -> str:
    return _fmt(x, ".3%")


def _table(headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    return [
        "| " + " | ".join(headers) + " |",
        "|" + "|".join("---" for _ in headers) + "|",
        *("| " + " | ".join(r) + " |" for r in rows),
        "",
    ]


def _yearly(by_year: dict[str, float | None]) -> str:
    return " / ".join(
        _fmt(by_year.get(y)) for y in ("2020", "2021", "2022", "2023", "2024", "2025-H1")
    )


def _impact_tables(report: PropReport) -> list[str]:
    rows: list[tuple[str, ...]] = []
    for a in report.impact:
        rows.append(
            (
                a.book,
                f"{a.cost_mult}×",
                _fmt(a.net_sharpe),
                _pct(a.cagr),
                _pct(a.annual_vol),
                _pct(a.max_drawdown),
                _pct(a.max_single_weight),
                _pct(a.max_marked_weight),
                f"{_pct(a.max_gross)} / {_pct(a.max_abs_net)}",
                f"{_pct(a.luna_net_model)} / {_pct(a.luna_portfolio_net)}",
                _pct(a.worst_4h_daily_dd),
                _pct(a.worst_1h_intrabar_dd),
                f"{a.days_le_3pct}/{a.days_le_5pct}",
                f"{a.complete_days}/{a.total_days}",
                str(a.soft_stops),
                f"{a.strict_qualifying_days}/{a.relaxed_qualifying_days}",
                _yearly(a.sharpe_by_year),
            )
        )
    lines = _table(
        (
            "Libro",
            "Costi",
            "Net Sharpe",
            "CAGR",
            "Vol ann.",
            "MaxDD",
            "Max peso (sizing)",
            "Max peso (mark 1h)",
            "Max gross / abs net (sizing)",
            "LUNA / portafoglio (8–15 mag)",
            "Worst DD 4h",
            "Worst DD 1h",
            "Giorni ≤−3%/≤−5% (1h)",
            "Giorni 1h completi",
            "Soft stop",
            "QDay strict/senza 5%",
            "Sharpe 2020/21/22/23/24/25-H1",
        ),
        rows,
    )
    lines.extend(
        _table(
            (
                "Controllo frozen ufficiale",
                "Net Sharpe",
                "CAGR",
                "Vol ann.",
                "MaxDD",
                "Max peso",
                "Barre nette",
                "Sharpe 2020/21/22/23/24/25-H1",
            ),
            [
                (
                    f"Raw {a.cost_mult}×, `simulate_crypto`",
                    _fmt(a.net_sharpe),
                    _pct(a.cagr),
                    _pct(a.annual_vol),
                    _pct(a.max_drawdown),
                    _pct(a.max_single_weight),
                    str(a.bars_with_net),
                    _yearly(a.sharpe_by_year),
                )
                for a in report.frozen_raw
            ],
        )
    )
    for a in report.impact:
        lines.append(
            f"- {a.book} {a.cost_mult}×: solo giorni completi, peggior 1h "
            f"{_pct(a.worst_1h_complete_dd)}, ≤−3%/≤−5% "
            f"{a.complete_days_le_3pct}/{a.complete_days_le_5pct}; "
            f"date ≤−5%: {', '.join(a.daily_limit_breach_dates) or 'nessuna'}; "
            f"eccezioni alla proiezione dei cap {a.execution_cap_exceptions}; "
            f"uscite di rischio in attesa al cutoff: "
            f"{', '.join(a.pending_risk_exit_symbols) or 'nessuna'}; "
            f"barre LUNA 4h con esposizione non completamente osservata "
            f"{a.luna_unobserved_4h_bars} (subtotale osservato "
            f"{_pct(a.luna_net_observed_subtotal)})."
        )
    return [*lines, ""]


def _causes(p: PhaseSummary) -> str:
    f = p.failures
    return f"{f.daily_dd}/{f.max_dd}/{f.daily_and_max_dd}/{f.timeout}"


def _blocks(p: PhaseSummary) -> str:
    b = p.target_blocked
    return f"{b.qday_only}/{b.consistency_only}/{b.both}"


def _replay_table(report: PropReport) -> list[str]:
    rows: list[tuple[str, ...]] = []
    for c in report.rolling:
        r = c.result
        p, q = r.phase1, r.phase2
        assert q is not None  # This runner's reference is deliberately a 2-Step.
        rows.append(
            (
                f"{c.cost_mult}×",
                f"`{c.mode}`",
                str(r.n_starts),
                f"{p.passed}/{p.entered} ({_pct(p.p_pass_conditional)})",
                f"{q.passed}/{q.entered} ({_pct(q.p_pass_conditional)})",
                _pct(r.p_funded),
                f"{_fmt(p.median_days_to_pass, '.1f')}/{_fmt(q.median_days_to_pass, '.1f')}/"
                f"{_fmt(r.median_days_to_funded, '.1f')}",
                _causes(p),
                _causes(q),
                f"{p.censored}/{q.censored}",
                _blocks(p),
                _blocks(q),
                str(r.incomplete_paths),
            )
        )
    return _table(
        (
            "Costi",
            "Modalità",
            "Start",
            "Pass P1",
            "Pass P2 cond.",
            "Pass totale",
            "Mediana gg P1/P2/tot.",
            "Fallimenti P1",
            "Fallimenti P2",
            "Censure P1/P2",
            "Blocchi P1 a target",
            "Blocchi P2 a target",
            "Start con telemetria incompleta",
        ),
        rows,
    )


def _mc_table(report: PropReport, reference: float) -> list[str]:
    rows: list[tuple[str, ...]] = []
    for c in report.monte_carlo:
        if c.account_size_usd != reference:
            continue
        r = c.result
        rows.append(
            (
                f"{c.cost_mult}×",
                _fmt(r.haircut, ".0%"),
                f"`{c.mode}`",
                _pct(r.phase1.p_pass_conditional),
                _pct(r.phase2.p_pass_conditional if r.phase2 else None),
                _pct(r.p_funded),
                _pct(r.p_payout),
                _fmt(r.median_days_to_first_payout, ".1f"),
                _fmt(r.expected_payout_count_given_funded),
                _usd(r.expected_net_payout_usd_given_funded),
                _usd(r.expected_refund_usd_given_funded),
                _usd(r.ev_usd),
                _usd(r.ev_mc_standard_error_usd),
                _pct(r.roi),
                _pct(r.p_three_fail),
                _usd(r.p95_fees_until_funded_usd),
                str(r.incomplete_paths),
            )
        )
    return _table(
        (
            "Costi",
            "Haircut",
            "Modalità",
            "P(P1)",
            "P(P2│P1)",
            "P(funded)",
            "P(≥1 payout)",
            "Gg al 1° payout",
            "E[n payout│funded]",
            "E[payout netti│funded]",
            "E[refund│funded]",
            "EV",
            "SE Monte Carlo EV",
            "ROI fee",
            "P(3 fail)",
            "p95 fee→funded",
            "Path con telemetria incompleta",
        ),
        rows,
    )


def _ladder_cell(summary: LadderSummary) -> str:
    theoretical = _fmt(summary.theoretical_min_payout_count, "d")
    median = _fmt(summary.median_payout_count_to_budget, ".1f")
    return f"{theoretical} / {median} / {_pct(summary.p_reach)}"


def _tier_table(report: PropReport) -> list[str]:
    economics = {
        (m.account_size_usd, m.cost_mult, m.mode): m
        for m in report.monte_carlo
        if m.result.haircut == 0.30
    }
    rows: list[tuple[str, ...]] = []
    for t in report.tiers:
        c = economics.get((t.account_size_usd, t.cost_mult, "strict_hyro"))
        r = c.result if c else None
        relaxed = economics.get((t.account_size_usd, t.cost_mult, "no_qday_constraint"))
        ladder = r.ladder if r else ()
        next_account = c.next_account_size_usd if c else None
        rows.append(
            (
                f"${t.account_size_usd:,.0f}",
                f"{t.cost_mult}×",
                _pct(t.order_fraction),
                _pct(t.entry_fraction),
                _pct(t.notional_fraction),
                _fmt(t.net_sharpe),
                _fmt(t.delta_sharpe, "+.3f"),
                _usd(r.ev_usd if r else None),
                _pct(r.roi if r else None),
                _usd(relaxed.result.ev_usd if relaxed else None),
                "—" if next_account is None else f"${next_account:,.0f}",
                _ladder_cell(ladder[0]) if ladder else "—",
                _ladder_cell(ladder[1]) if ladder else "—",
            )
        )
    return _table(
        (
            "Tier",
            "Costi",
            "Ordini saltati",
            "Entrate saltate",
            "Notional saltato",
            "Sharpe",
            "Δ Sharpe vs no floor",
            "EV strict",
            "ROI strict",
            "EV senza 5%",
            "Tier successivo",
            "Payout verso 2 tentativi",
            "Payout verso 3 tentativi",
        ),
        rows,
    )


def _verdict(report: PropReport, reference: float) -> list[str]:
    lines: list[str] = []
    guarded = [a for a in report.impact if a.book == "S5-B5 + Prop Guard"]
    lines.append(
        "- **−5%:** "
        + "; ".join(
            f"{a.cost_mult}×: {a.days_le_5pct} giorni con breach nel proxy "
            f"({a.complete_days_le_5pct} su {a.complete_days} completi), "
            f"peggiore {_pct(a.worst_1h_intrabar_dd)}, Sharpe {_fmt(a.net_sharpe)}"
            for a in guarded
        )
        + ". Un giorno incompleto senza breach misurata non è un giorno certificato."
    )
    stress = [
        m
        for m in report.monte_carlo
        if m.account_size_usd == reference and m.cost_mult == 2 and m.result.haircut == 0.30
    ]
    strict, relaxed = (
        next(m.result for m in stress if m.mode == name)
        for name in ("strict_hyro", "no_qday_constraint")
    )
    lines.append(
        f"- **Stress congiunto ($100k, 2× e haircut 30%):** EV strict **{_usd(strict.ev_usd)}** "
        f"(ROI {_pct(strict.roi)}): {'positivo' if strict.ev_usd > 0 else 'non positivo'}; "
        f"senza la sola soglia del 5% EV **{_usd(relaxed.ev_usd)}** "
        f"(ROI {_pct(relaxed.roi)}, SE Monte Carlo {_usd(relaxed.ev_mc_standard_error_usd)})."
    )
    lines.append(
        f"- **Quattro giorni qualificanti:** con soglia, P(funded) {_pct(strict.p_funded)}; "
        f"senza soglia {_pct(relaxed.p_funded)} (Δ "
        f"{_fmt(100 * (relaxed.p_funded - strict.p_funded), '+.2f')} pp). "
        "Il confronto mantiene i quattro giorni e il filtro PnL; non attribuisce al 5% "
        "eventuali blocchi separati di DD, tempo o consistenza."
    )
    clean = sorted(
        {t.account_size_usd for t in report.tiers if t.orders_truncated == 0}
        - {t.account_size_usd for t in report.tiers if t.orders_truncated > 0}
    )
    largest = next(t for t in report.tiers if t.account_size_usd == reference and t.cost_mult == 2)
    if clean:
        minimum = f"primo tier senza ordini troncati: ${clean[0]:,.0f}"
    else:
        minimum = (
            f"nessun tier privo di distorsione; a ${reference:,.0f} e 2× è saltato "
            f"il {_pct(largest.order_fraction)} degli ordini ma il "
            f"{_pct(largest.notional_fraction)} del notional richiesto"
        )
    lines.append(f"- **Taglia minima:** {minimum}. Nessuna soglia di materialità ottimizzata.")
    ladder = [
        m
        for m in report.monte_carlo
        if m.cost_mult == 2
        and m.result.haircut == 0.30
        and m.mode == "strict_hyro"
        and m.next_account_size_usd is not None
    ]
    if ladder:
        first = min(ladder, key=lambda m: m.account_size_usd)
        two = first.result.ladder[0]
        lines.append(
            f"- **Scaling:** primo scalino ${first.account_size_usd:,.0f} → "
            f"${first.next_account_size_usd or 0:,.0f}, stress congiunto: "
            f"{two.reached_paths}/{first.result.n_paths} path finanziano due tentativi "
            f"entro l'orizzonte. I tassi per scalino non sono una stima del successo "
            "dell'intera sequenza."
        )
    return lines


def render_markdown(report: PropReport) -> str:
    e = report.evidence
    reference = report.profiles[-1].account_size_usd
    micro = report.profiles[0]
    micro_cap = micro.account_size_usd * micro.funded.payout_cap_pct * micro.payout_split
    micro_minimum = (
        f"Sul template ${micro.account_size_usd:,.0f} il cap netto è {_usd(micro_cap)}, "
        f"il minimo è {_usd(micro.min_payout_usd)}: "
        + (
            "nessun payout è ammissibile con questi termini."
            if micro_cap < micro.min_payout_usd
            else "il cap può soddisfare il minimo."
        )
    )
    lines = [
        "# G5-PROP-GUARD-V1 — S5-B5 (solo DISCOVERY)",
        "",
        "> Simulazione di ricerca, non termini verificati né autorizzazione a operare. "
        "Il verdetto alpha Sprint 5 `REJECTED_PBO` resta invariato.",
        "",
        "## Provenienza e perimetro",
        "",
        f"- Branch `{e.branch}`, base `{e.head}`; data UTC `{e.report_date_utc}`. "
        "Si vedano gli hash del codice e dei profili nel JSON.",
        f"- `{e.dataset}` / `{e.discovery_digest}`: {e.discovery_files} parquet DISCOVERY "
        f"verificati prima del decode; {e.discovery_klines:,} klines 1h e "
        f"{e.discovery_funding:,} settlement; `{e.first_kline_utc}` → `{e.last_kline_utc}`.",
        f"- `HOLDOUT_START={e.holdout_start_utc}` esclusivo: "
        f"{e.holdout_files_opened} file Holdout aperti, {e.holdout_rows_read} righe lette. "
        "La barra aperta alle 23:00 del 30/06 può chiudere al confine; non usa klines successive.",
        f"- Registro SQLite `mode=ro&immutable=1`: {e.registry_alpha_before} → "
        f"{e.registry_alpha_after} trial alpha; SHA-256 prima `{e.registry_sha256_before}`, "
        f"dopo `{e.registry_sha256_after}`. Nessun grid search, nuovo trial o servizio live.",
        "",
        "## 1. Impatto dei guardrail",
        "",
        "Raw e Guard principali usano gli stessi target frozen e lo stesso ledger 1h; Raw "
        "non usa il filtro nozionali né l'overlay. Il confronto isola l'overlay usando $100k "
        "senza floor in entrambi i casi. Il controllo `simulate_crypto` usa la convenzione "
        "Sprint 5 (ritorni ponderati e fee su Δpesi), non i fill e gli importi del ledger: "
        "non va confuso con il Raw intraday comparabile.",
        "",
        *_impact_tables(report),
        "- Sharpe e volatilità: rendimenti netti 4h e 2.190 barre/anno. CAGR sul tempo "
        "calendario; MaxDD su equity di chiusura 4h. DD 4h/1h relativo al NAV di reset 00:00 UTC. "
        "LUNA è somma di contributi netti per barra sul NAV pre-bar; portafoglio geometrico, "
        "UTC 8–15 maggio 2022 inclusi. Il totale modello include last mark dove manca evidenza.",
        "- Caps a ogni sizing 4h con informazioni chiuse, inclusa vol 30d (almeno 60 "
        "return 4h) riscalata a 1d; redistribuzione proporzionale a parità di segno. Il peso "
        "può derivare tra sizing; assenza di prezzo lascia lotti non eseguibili e può rendere "
        "il cap non eseguibile. Gli ingressi zombie e i crash trailing 24h si bloccano "
        "per 42 barre. Solo il rebalance giornaliero congelato può aggiungere posizioni; "
        "i controlli a 4h tra i rebalance possono solo ridurle. Se non c'è una quotazione "
        "per un'uscita forzata, la posizione resta esposta fino al prossimo close quotabile.",
        "- Stop: al close 1h ≤−2,5% si richiede il flat; si esce al prossimo close "
        "quotabile di ciascuna posizione, con fee+slippage pari a 16 bps (2× il base, anche "
        "nel caso stress), senza rientri fino al nuovo giorno UTC. I low dei long e gli "
        "high degli short possono non essere simultanei: sono uno stress, non un fill né "
        "un limite garantito. Dati mancanti: ultimo mark, settlement noti, flag incompleto; "
        "i giorni parziali entrano nella serie modellata ma non certificano assenza di breach.",
        "",
        "## 2. Historical rolling-start — $100k con floor",
        "",
        f"{e.economic_days} start giornalieri da `{e.first_economic_day}` (prima esposizione "
        f"frozen disponibile dopo il warm-up) a `{e.last_economic_day}`. Le fasi ripartono "
        "da nominale il giorno dopo il pass; deadline per fase da profilo. Censura a fine "
        "campione, non fallimento osservato. Breakdown esclusivo: daily / max / simultanei "
        "/ timeout. Blocchi a target (solo non-passati): QDay / consistenza / entrambi, "
        "anche in giorni diversi. P2 è condizionato all'ingresso nella fase.",
        "",
        *_replay_table(report),
        "**QDay**: almeno un frammento FIFO chiuso nello stesso giorno, con |PnL netto| ≥1% "
        "del nozionale d'ingresso e ≥5% del NAV d'ingresso sullo stesso frammento. Sono incluse "
        "le perdite (come da specifica); non è una verifica delle regole commerciali. "
        "`no_qday_constraint` rimuove soltanto il 5%, non i quattro giorni o il PnL. "
        "La consistenza EOD è miglior giorno positivo / profitto netto della fase; "
        "frammenti precedenti alla fase esclusi per età di calendario.",
        "",
        "## 3. Block-bootstrap Monte Carlo — $100k con floor",
        "",
        f"{e.bootstrap_n_paths:,} path comuni, blocchi stazionari circolari con media "
        f"{e.bootstrap_mean_block_days:g} giorni, seed {e.bootstrap_seed}, al più "
        f"{e.bootstrap_horizon_days} giorni dall'avvio di P1 (non 365 aggiuntivi dopo il pass). "
        "Haircut toglie una quota della media netta giornaliera positiva a rendimento e "
        "worst case lasciando invariata la volatilità giornaliera e i QDay osservati. "
        "Non è una validazione live e non ricostruisce i trade ai confini dei blocchi. "
        "La SE misura solo il rumore Monte Carlo condizionato alla serie campionata, "
        "non incertezza di modello o dei termini della firma.",
        "",
        *_mc_table(report, reference),
        "- Payout e rimborso sono separati e condizionati al funded (zero se funded "
        "senza payout); P(≥1 payout) è per tentativo. La mediana al primo payout è condizionata "
        "al pagamento e parte dall'avvio di P1. EV = P(funded) × (payout split netti + refund "
        "atteso − activation) − challenge fee. ROI = EV / challenge fee. Le fee di attivazione "
        "si pagano solo al funded. p95 fee include una activation, senza refund; P(3 fail) e p95 "
        "assumono tentativi IID e considerano failure economico anche il mancato pass entro 365g.",
        "- Funded: throttling applicato dal giorno successivo a DD EOD ≥4% dal picco del ciclo, "
        "scala 50%, rilascio a ≤2%; cap nozionale e margine nominale espliciti. Auto-harvest "
        "a +4,85% EOD, cap lordo 5%, split e minimo sul netto; il ciclo torna a nominale. "
        "Il replay usa rendimenti normalizzati: floor misurato sul book storico di ciascun tier, "
        "non riordinato separatamente per ogni fase/path dopo reset, throttle o payout. "
        "QDay e margine sono proxy, non un ledger venue.",
        "",
        "## 4. Micro-account e scaling ladder — haircut 30%",
        "",
        *_tier_table(report),
        "Il $2.500 è una sola diagnosi di esecuzione; non ha un profilo di fee o payout inventato. "
        "La ladder usa i cinque profili JSON: fee, split, rimborso, payout minimo e leva "
        "sono modificabili e non attestati. " + micro_minimum + " Un contratto micro con "
        "termini diversi richiede un nuovo replay economico.",
        "",
        "La soglia $10 agisce sul delta nozionale all'equity corrente, non sulla posizione "
        "residua. Il notional troncato è la parte non eseguita nella direzione dell'ordine "
        "ideale; sono inclusi gli ulteriori tagli indotti dal ripristino dei cap. Le "
        "riduzioni obbligate possono passare sotto soglia (assunzione reduce-only). "
        "Δ Sharpe è contro lo stesso ledger senza floor (Sharpe storico, non tagliato). "
        "Ogni cella payout è "
        "**minimo teorico / mediana sui path che raggiungono il budget / probabilità per "
        "tentativo**. Cash dopo costo/activation del tier corrente, con il suo refund; serve "
        "coprire 2 o 3 fee del prossimo tier più una activation. Non somma tempi o risparmi "
        "tra path indipendenti; la probabilità condizionata al funded è nel JSON.",
        "",
        "## 5. Verdetto ingegneristico",
        "",
        *_verdict(report, reference),
        "",
    ]
    return "\n".join(lines)


def write_prop_report(report: PropReport, *, out: Path) -> tuple[Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    stem = f"sprint5-prop-guard-eval-{report.evidence.report_date_utc}"
    markdown, payload = out / f"{stem}.md", out / f"{stem}.json"
    document = asdict(report)
    document["profiles"] = [profile.model_dump(mode="json") for profile in report.profiles]
    json_text = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    md_text = render_markdown(report)
    payload.write_text(json_text, encoding="utf-8")
    markdown.write_text(md_text, encoding="utf-8")
    return payload, markdown
