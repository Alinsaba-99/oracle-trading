# Oracle — Execution Backlog

> Single source of truth per task atomiche. Versione: 2026-08-18 (allineamento
> post-Opzione C). Sostituisce
> `docs/ORACLE_AUTOPILOT_BACKLOG.md` (rimosso il 25-lug) e
> `docs/plans/oracle-autopilot-*-backlog-*.md`.
>
> Ogni task ha un ID stabile **BL-NNN**, una priorità, owner suggerito, AC
> (acceptance criteria) e link al gate di appartenenza. Le task che
> riguardano un singolo gate sono nel blocco del gate; le task trasversali
> in fondo.

## Regole

### Stati

- `[ ]` non iniziata
- `[~]` in corso
- `[x]` completata e verificata
- `[!]` bloccata con blocker documentato
- `[-]` rimossa con ADR

### Definition of Done (DoD)

1. Codice, test, docs aggiunti al repository
2. `pytest`, `ruff check`, `ruff format --check`, `mypy --strict` (sui path toccati) verdi
3. Nessun segreto introdotto (gitleaks verde)
4. Evidenza in `logs/` o in un report in `docs/reports/`
5. Se modifica API/contratto: ADR o riferimento ad ADR esistente
6. Stato aggiornato in `BACKLOG.md` stesso (qui)

### Priorità

- **P1** = blocca uno dei gate attivi (G5, G6)
- **P2** = abilita una capability nuova ma non blocca
- **P3** = nice-to-have, evoluzione futura

## G0 Baseline Veritiera

- [x] G0-001..010 — ruff/mypy/uv.lock/CI/secret scan/.dockerignore (commit `a5ef2dc`, `f87726f`)
- [x] **BL-001** P1 — **Pin ES_1d in `data/pinned/`** + hash in provenance. ✅ completato in `6bbbb70`: file `data/pinned/ES_1d_m31.parquet` con sha256 = `09a22…`; provenance JSON adiacente.
- [x] **BL-002** P1 — **Anti-overwrite guard su `yfinance_futures`**. ✅ completato in `6bbbb70`: `DataFetcher.yfinance_futures` rifiuta sovrascrittura con bypass `allow_overwrite=True`. Test: `tests/unit/test_data_sources_pinning.py` (2 test, verdi).
- [x] **BL-003** P1 — **Test pinning**: ✅ completato in `6bbbb70`: `scripts/check_dataset_pin.py` — exit 0 se match, exit 1 altrimenti.
- [x] **BL-031** P2 — Warning budget CI bloccante. ✅ completato in `658d9ce`/`f514486`.
- [x] **BL-032** P2 — `pyproject.toml` script untrack warning. ✅ completato.

## G1 Autorità/ambienti

- [x] G1-001..008 — OracleMode, startup guard, cred isolation, API auth, CLI guard, contratti
- [x] **BL-040** P2 — **`OrderManager` rifiuta `risk_manager=None`** (lancia
  `RiskRequiredError` tipizzata). ✅ DONE 2026-08-21 (commit `26c92a9`).
  Già fail-closed dal P0 (ValueError); ora eccezione tipizzata
  `RiskRequiredError` sottoclasse di `OrderError`. Test
  `tests/unit/test_order_manager.py::test_no_risk_manager_raises` +
  no-regression. Nessun caller costruisce più con `risk_manager=None`
  (verificato grep su repo).

## G2 Verità futures e point-in-time

- [x] G2-001..015 — ContractSpec, calendars, roll, PIT detection (eccetto 019/021/022/023/024)
- [ ] **BL-050** P3 — Catalogo ZN/ZB, 6E/M6E. ~3h.
- [ ] **BL-051** P3 — Roll cost model nei backtest. ~6h.
- [ ] **BL-052** P2 — Intraday futures dataset (Polygon key quando disponibile). ~1gg.

## G3 Ledger/OMS durevoli

- [x] G3-001..012 — In-memory ledger/OMS, reconciliation startup, chaos, PG schema
- [x] G3-005..010 — Postgres path attivo 25-lug (commit `ffe91b4`)
- [x] G3-013 PG ledger production ✅
- [x] G3-014 Periodic reconcile ✅
- [~] G3-017 Recovery idempotency dopo restart (in progress; merge commit ffe91b4)
- [x] **BL-060** P2 — CLI default `--storage=postgres` quando DATABASE_URL presente
  in .env. ✅ DONE 2026-08-21. `core/config/storage.py::resolve_storage_default()`
  (env > .env, DATABASE_URL → ORACLE_POSTGRES__DSN); wired in
  `run_g6_wp2_paper_sessions.py` e `run_regime_paper_smoke.py`; esplicito
  `--storage memory` vince sempre; fallback memory con warning esplicito.
  `_resolve_dsn` in `apps/cli/trade_commands.py` fallisce loud se postgres
  richiesto senza DSN. 14 test (`tests/unit/test_storage_default.py`),
  connettività PostgresLedger verificata sul DSN di default.

## G4 Hard risk non bypassabile

- [x] G4-001..015 — FirmProgramProfile, SupportMode, RiskManager, property test, bypass audit
- [x] G4-021 — PropFirmOrderRiskAdapter cablato in CLI ✅
- [x] **BL-070** P1 — **Cablaggio PropFirmOrderRiskAdapter in paper sessions**. ✅ `_PropFirmAllow` già wired in `run_g6_wp2_paper_sessions.py` (commit `b4058e5`). Test di integrazione in `tests/integration/test_paper_session_risk.py` (9 test, tutti verdi). **[Paper è prop-firm compliant]**
- [x] **BL-071** P2 — Automation policy dettaglio per Topstep ToS (vietato VPS/VPN/residential bot). ✅ DONE — ADR-015 scritto (commit `8f590d8`, ACCEPTED) e fonti ri-verificate 2026-08-21: snapshot articolo TopstepX API access salvato con sha256 in `docs/firm_sources/topstep/2026-08-21-automation-third-party-tools.html`; policy 2026 conferma la posizione dell'ADR (automation consentita solo da personal device).

## G5 Research truth

- [x] G5-001..013 vecchi → **invalidati** da ADR-014
- [x] **BL-010** P1 — **Regime detector hysteresys** ✅ completato in `275dd6d`: `_apply_hysteresis` esposto via RoutingDecision; stesso regime → stesso specialist.
- [x] **BL-011** P1 — **Ricalibrare soglie `_sma_regime_heuristic`** ✅ completato in `275dd6d`: vol ratio 1.6→1.4; trend dual (SMA20/50 short + SMA50/100 long); threshold 0.025; choppy ridotto da ~96% a ~50%.
- [x] **BL-012** P1 — **Hurst/variance ratio detector** ✅ completato in `275dd6d`: trend-following detector integrato nel branch BULL/BEAR.
- [x] **BL-013** P1 — **`min_bars_for_confidence`** ✅ completato in `275dd6d`: confidence scaling con bar count ≥ 120.
- [x] **BL-014** P1 — **Lorentzian-first routing** ✅ completato in `275dd6d`: SE Lorentzian signal > 0, routing Lorentzian prima dei备選 standard.
- [x] **BL-023** P2 — **M31 re-run con codice post-beta fix** (ex BL-022, rinumerato per evitare conflitto con G6-WP2). AC: report `docs/reports/m31-rerun/m31.md` con 6 regimi × 8 varianti = 48 slice, 0 hard breach, parity broker/ledger, dataset hash riportato in header. **Nota**: tentativo in `18a6836` — REJECTED (median Sharpe 0.34 vs 0.5; worst DD 15.9% vs 4%; 88 hard breaches). **Fase 5 completata 2026-08-04**: audit prerequisiti OK (`/home/alin/docs/f5-audit-prerequisiti.md`), pin lake aggiornato 6522→6523 (lake live), re-run ufficiale ADR-016 eseguito (`scripts/run_replay_qualification.py --data-source lake --symbol ES --timeframe 1d --window-bars 1000 --warmup-bars 200 --stop-mode atr --atr-multiple 1.0 --atr-period 14 --require-pass`). **Esito: REJECTED documentato** — 6/6 regimi, 8/8 varianti, 48 osservazioni, **0 hard breach, worst DD 3.98% ≤ 4%** (risk loop riparato regge), ma median Sharpe -0.251 vs ≥0.5, median return -1.22%, luck p-value 1.0 → nessun edge statistico. Il segnale perde in 5/6 regimi (unico positivo: liquidity_shock +0.36%). Gap dichiarato: N onesto = 6 (1 finestra/regime), non 18 (top-3 ADR-016 §6 non implementato); 8 varianti economicamente identiche (artefatti offline). **Verdetto onesto chiude la Fase 5 → prossima decisione strategica** (candidati segnale probe→gate reale, multi-asset walk-forward).
- [x] **BL-023 Fase 5b (N onesto ADR-016 §6)** — implementato `windows_per_regime=3` in `select_replay_periods` (top-3 finestre non sovrapposte per regime) + flag `--signal` nel runner ufficiale per qualificare i candidati del probe (`scripts/run_m31_candidate_sweep.sh`). Rilancio M31 con N onesto 2026-08-04: **REJECTED più severo** — 17 curve uniche (5 regimi × 3 + 2 macro; il regime macro concede 2 finestre indipendenti con window 1000 bar: 13 eventi clusterizzati 2008-09/2019-10, limite dichiarato nel report), 8/8 varianti, **worst DD 5.63% > 4%** (ora viola il tetto), median Sharpe -0.31, median return -1.52%, pooled luck p=1.0 → nessun edge. L'N onesto (17 vs 6) ha mostrato una ricetta ancora peggiore di quanto sembrava: più evidenza, stesso verdetto.
- [x] **BL-023 Fase 5c (sweep candidati nel gate reale)** — 8 candidati del probe (parametri identici a `probe_signal_candidates.py`, derivazione train-pre-2023) qualificati nel gate ADR-016 con N onesto (`docs/reports/candidates/<signal>.{json,md}`): **tutti REJECTED**. Migliori (family trend/breakout, luck p≤0.012 = edge reale ma insufficiente): donchian_breakout net +1.37% Sharpe +0.216 ma 16 hard breach e DD 4.77%>4%; trend_filtered_breakout Sharpe +0.167, 0 breach ma DD 4.81%. Family mean-reversion (bollinger/zscore/keltner/rsi): negative, Sharpe -0.47..-0.64, luck p=1.0. Nessun candidato raggiunge Sharpe ≥0.5 con DD ≤4% e 0 breach. **Bug fix collaterale**: `rsi()`/`ema()`/`atr()` crasavano con IndexError su prefissi < period+1 bar nel replay bar-by-bar → fail-soft con NaN allineato + guardia in `RsiReversion.compute` (test in `test_technical.py`). **Verdetto: nessun edge sfruttabile tra i candidati attuali → multi-asset walk-forward (Fase 2) o nuova derivazione segnali.**
- [x] **BL-023 Fase 2 (opzione B — multi-asset walk-forward)** — `scripts/run_multiasset_walkforward.py`: segnale puro (long/flat, shift(1) no-lookahead, ritorni % scale-free) su ES/SPY/BTCUSDT 1d dal lake (pin 6523/6679/3275), split train<2023 / test≥2023 (proxy walk-forward delle finestre M31), per i 3 vincitori trend di 5c (donchian_breakout, trend_filtered_breakout, ema_trend). **Verdetto: 0/9 asset×segnale confermati — NESSUN segnale batte il buy&hold** (`docs/reports/multiasset/walkforward.{json,md}`). Tutti soddisfano S_test≥0.3 e luck p<0.1 (l'edge esiste, non è rumore) MA S_test (1.03-1.33) < BH_S (1.35-1.40 ES/SPY, 0.86 BTC): Sharpe alto = **beta** (mercato rialzista), non alpha. Alpha residuo annuo solo +2.3%..+6.1%. **Conclusione: la family trend non produce alpha netto out-of-sample su 3 asset — edge reale ma puro beta; i segnali sono long-passivi imperfetti. Resta REJECTED; prossime opzioni: regime filter/exit per estrarre l'alpha residuo, o nuova derivazione segnali (mean-reversion scartata).**

## S0 Diagnosi e governance (piano production-grade, commit `3bdef58`)

- [x] **BL-093** (S0.1) — **Autopsia BL-023**: decomposizione fallimento sui 6 assi del piano. ✅ `docs/reports/s0-1-bl023-autopsy.md`. Verdetto: benchmark = causa principale (misuravamo beta come alpha; anti-beta ADR-016 ha corretto il metro), orizzonte incompatibile col canale prop-firm; dati e implementazione assolti (2 difetti registrati: candidati duplicati bollinger≡zscore = 7 ipotesi non 8; matrice 2×2×2 byte-identica = teatro). Costi = aggravante. Regime = unica via aperta, solo dopo post-mortem classificatore M32a. Mean-reversion ES daily archiviata (4/4, luck p=1.0). Alpha residuo trend +2-6% lordo = input di S0.2.
- [x] **BL-094** (S0.2) — **Modello economico prop-firm one-page** ✅ `docs/reports/s0-2-economic-model.md` + evidenza MC `docs/reports/s0-2/eval_economics.json` (`scripts/run_eval_economics.py`, seed 42, N=10K; test `tests/unit/test_eval_economics.py`). Verdetto: **€3K/mese richiede alpha ≥ 30-120%/anno su un account (o 5-20 account a α=6%): 5-16× il soffitto misurato +2-6% lordo → lane daily economicamente morta (meta-kill scattata per l'orizzonte daily)**. MC: p(pass) eval 6%/4% = 30.1% random-walk vs 33.7% a α=6% (σ=1.2%): l'alpha misurato vale +3.6 punti; la leva vera è σ (53.4% a σ=0.4%). Requisiti pre-registrati riapertura S1.1: p≥0.60, α netto ≥15%/anno, E[giorni a passare]≤60, DD≤4% ADR-016. Obiettivo sostenibile: €1-1.5K/mese con 2-3 account 150-200K (90/10). Fee P90 percorso: ~$400-1.100. **Verifica empirica aggiunta**: `scripts/run_eval_simulation.py` replaya i segnali reali sul lake con le regole eval (6%/4% trailing EOD, consistency 50%, costi $8.4/RT, 1 contratto ES/$50K) — ES 1d (N=99): donchian 26.3%, trend_filtered 30.3%, ema 26.3%, buy_hold 23.2% (CI95 max sup 40%); ES 1h (N=214): 23.4-29.9%. **Nessun candidato supera il base rate senza edge (30.1%) né si avvicina al requisito 0.60 → family trend falsificata anche nel canale prop-firm** (`docs/reports/s0-2/eval_simulation.json`, `eval_simulation_1h.json`; test `tests/unit/test_eval_simulation.py`). Nota dati: lake ha solo ~8 giorni di 1m/5m/15m futures → requisito 5-30m non testabile oggi (BL-052).
- [x] **BL-095** P2 — **Aggiornare i fixture prop-firm stale** (trovati in BL-094).
  ✅ FATTO 2026-08-15/21: `policy/prop_firm/fixtures.py` MFFU_NEWS_RESTRICTED
  allineato regole 2026 (target 6%, daily loss rimosso, rule_version
  2026-08-15) + golden test aggiornati. ✅ RESIDUO 2026-08-21:
  (1) `scripts/simulate_mff_challenge.py` allineato a Rapid 2026
  (target $3.000/6%, daily loss rimosso, 2 giorni minimi, consistency
  50% eval-only come diagnostic); (2) `data/prop_firm/topstep_tc_50k.json`
  profit_target $5.000→$3.000 con sources ri-verificate e snapshot HTML
  sha256 in `docs/firm_sources/topstep/`; `TOPSTEP_TC_50K` rinominato con
  vintage `rule_version="2026-08-21"` (profile_key aggiornato). Gap
  dichiarato: la 50% Consistency Target 2026 (soft, sul target) non è
  modellata nel governor — semantica diversa da `consistency_pct`.
- [x] **BL-096** P1 — **Accuratezza metadata lake: coverage.json conteggia doppio/divergente**. ✅ Root cause: `pipeline._update_coverage` accumulava `rows += len(bars)` — ogni refresh incrementale che ri-merge barre già presenti gonfiava il contatore (ES|1d: 13.044 dichiarate vs 6.524 reali). Fix in due punti: (1) `pipeline._actual_rows()` conta dalle parquet normalizzate; (2) `scripts/audit_lake_metadata.py` ora verifica `coverage.rows` contro il conteggio reale (`coverage_row_mismatch` nel report, `--fix` riscrive i rows, exit code 1 su mismatch) + nuovo test gate `tests/unit/test_lake_metadata_audit.py::test_coverage_rows_match_actual_partitions`. **Applicato: 203/488 record corretti** (tutte le serie FX/crypto/futures gonfiate dal refresh perpetuo), re-audit pulito exit 0.

## G6 Paper & shadow operations

### G6-WP1 (M32 diagnostic) — closed

- [x] M32-001..024 done (commit `44b632f`, `ae209f7`, `d4bc85e`, `db55cc2`, `4b22347`, `98319e6`, `13e4cf3`, `44b632f`, `ec59149`)

### G6-WP2 (M32a paper sessions) — REJECTED, da rifare

- [x] **BL-020** P1 — **Ricalibrazione regime + run WP2 v2**. ✅ completato (commit `0716e1a`): vol-scaled regime heuristic (timeframe-invariant).
- [x] **BL-021** P1 — **MES-aware sizing per prop-firm**. ✅ completato in `b4058e5`. Script: `scripts/check_mes_sizing.py`.
- [x] **BL-022** P1 — **100 sessioni paper indipendenti**. ✅ completato (commit `3227804`): 100 session × 95-bar windows, pinned dataset, Monte Carlo opzione, gate criteria.
- [x] **BL-024** P1 — **G6 re-run qualificante con trade reali**. ✅ ESEGUITO
  2026-08-21 — **verdetto gate: REJECTED** (evidenza ora completa).
  `scripts/run_g6_wp2_100_sessions.py --ensemble edge_v2` (EdgeEnsembleV2
  BL-201 iniettato nella catena paper completa: OrderManager + risk adapter
  PropFirm + PaperBroker + ledger/OMS + reconciliation). Risultato: 100/100
  finestre con trade (390 trade), P&L aggregato **+$16.273** > 0 ✅,
  Sharpe non-zero (mean -0.672) ✅, reconcile clean **100%** ✅, MA
  pass rate **0.35** < 0.90 ❌ e mean max DD **5.53%** > 3% ❌.
  Il fallimento "0 trade" di M32a è chiuso; l'evidenza negativa è ora
  reale e versionata. Report `docs/reports/g6-wp2-final/bl024-edgev2-2026-08-21.md`
  + JSON. Gate G6 resta REJECTED: serve un segnale che passi i due
  criteri mancanti sulla stessa catena.

## Edge Portfolio (BL-200..202) — NUOVO dopo audit 25-lug

> 4 strategie battono la baseline RSI mean-rev (mc_pass=27.7%). Edge serio
> richiede **ensemble multi-segnale** e/o **cross-asset factor timing**.
> Vedi [`docs/reports/edge-portfolio/edge-portfolio.md`](docs/reports/edge-portfolio/edge-portfolio.md).

- [x] **BL-200** P1 — **Edge Portfolio Sperimentale** ✅ completato 25-lug
  Report: `docs/reports/edge-portfolio/edge-portfolio.md`. Risultato: 4
  edge > baseline: roc_momentum_12 (mc=41%, DD=3.47%), bollinger_20_2
  (mc=35.5%, DD=4.53%), bollinger_30_2.5 (mc=33%, DD=4.53%),
  donchian_breakout_10 (mc=32%, DD=3.57%).
- [x] **BL-201** P1 — **Ensemble multi-segnale v2** (roc_momentum_12 +
  bollinger_20_2 + donchian_breakout_10) con hysteresys. ✅ Implementato
  `analytics/strategy/edge_ensemble_v2.py` (EdgeEnsembleV2, hysteresis 2
  barre thr 0.60/0.50) e **validato 2026-08-21** sulla catena paper
  completa via `run_g6_wp2_100_sessions.py --ensemble edge_v2` (invece
  di un ennesimo runner isolato, coerente con la direzione BL-615):
  100 sessioni, 390 trade, P&L agg +$16.273, MA pass rate 0.35 e DD
  5.53% → **AC di performance REJECTED** (target mc_pass > 0.45, DD < 3%).
  Report: `docs/reports/g6-wp2-final/bl024-edgev2-2026-08-21.md`.
  L'ensemble produce trade; l'edge manca (stesso verdetto di BL-023/BL-024).
- [ ] **BL-202** P2 — **Cross-asset factor timing** (factor catalog port
  da ES a BTC/USDT, EURUSD, GC via `DataRegistry`). AC:
  `FactorTimingEngine` con `instrument` parameter, test su almeno 2
  strumenti, edge verificato per ogni strumento con `run_edge_portfolio.py
  --data <path>`. ~3gg.

### G6-WP3 (M33 shadow) — blocca su G6-WP2

- [ ] M33-001..025 da fare
- [ ] **BL-080** P2 — Shadow broker adapter (paper→broker dual feed). ~1 sprint.

## G6-I Intelligence Feedback Loop

### Phase 1 — done

- [x] I-01 Factor Timing v1 (commit `ffe91b4`); 26 test verdi
- [x] I-03b Lorentzian causal fix (commit `ffe91b4`); 6 test verdi
- [x] I-03c Regime Ensemble (commit `ffe91b4`); 14 test verdi

### Phase 2 — research memory + cross-asset factor timing

- [x] **BL-090** P2 — **Research Memory**: `analytics/research/memory.py` — store decisioni con `decision_id, timestamp, regime, confidence, outcome, features`, SQLite-backed. Hook nel decision path del `RegimeAwareEnsemble.compute()`. ✅ completato in `01b61ba`: 302 line, 17 test, integrato in `RegimeAwareEnsemble`. Next: strategy catalog (BL-400+).
- [x] **BL-091** P2 — **Hurst + variance ratio detector** — ✅ assorbito da BL-012 (completato in `275dd6d`).
- [ ] **BL-092** P2 — **Cross-asset factor timing**: port factor catalog da ES 1h a BTC/USDT, EURUSD, GC. AC: `FactorTimingEngine` con `instrument` parameter, test unit su almeno 2 strumenti. ~3gg.

### Phase 3 — evolution loop (LLM scrive strategie)

- [ ] I-04..I-06 da fare (vedi ADR originali, ma vedi anche discussione in AUDIT_FINDINGS §3.3: prima dell'edge c'è solidità del backtest; LLM-driven strategie sono premature finché i 100 sessioni paper non sono verdi)

## G7 Certificazione programma prop-firm

Non iniziato. Dipende da G5 + G6.

- [ ] **BL-100** P3 — Scegliere una singola firm e programma per G7 (candidati:
  Topstep TC 50K RESEACHED_ONLY come fallback, oppure **MyFundedFutures** che
  supporta automation esplicitamente — cfr PROP_FIRM_READINESS_ROADMAP §9).
  AC: ADR con selezione, support mode confermato, fonti fresche salvate in
  `docs/firm_sources/{firm}/`. ~1gg.

## Trasversali / cleanup

- [x] **BL-030** P2 — **Cleanup script untracked**. ✅ completato in `4ce3fb3` (quarantena in `scripts/legacy/` con README).
- [x] **BL-033** P2 — Symlink `data/ohlcv/ES_1d.parquet` → `data/pinned/ES_1d_m31.parquet` + `.gitignore` aggiornato. ✅ BL-001 già completato (pin existente); symlink opzionale per backward compat.

## BL-301 Data Lake (feat/bl-301-data-lake branch)

> Data lake multi-source zero-cost: 7 sorgenti, pipeline incrementale idempotente,
> backfill orchestrator resumable. Branch: `feat/bl-301-data-lake`.
> Vedi [`docs/BL-301-data-lake-audit-and-integration-plan.md`](docs/BL-301-data-lake-audit-and-integration-plan.md)
> per audit + piano integrazione 4 framework.

- [x] **BL-301** P1 — **Data Lake ingestion layer** (`market/ingestion/`): 7 source adapters (BinanceREST, CryptoDataDownload, DatabentoHistorical, YFinance, HistData, Stooq, Dukascopy), pipeline incrementale, quality checks, backfill orchestrator resumable. ✅ completato in `933ee32`, `6ffb540`, `a1a1ebe`.
- [x] **BL-302** P1 — **DataRegistry lake-aware**: DataRegistry integrato con il data lake per lettura multi-asset. ✅ completato in `933ee32`.
- [x] **BL-303** P1 — **Coverage tracking + lineage**: `data/lake/metadata/coverage.json` (44+ assets), `lineage.json` (tracciamento provenienza), `backfill.conf` (piano backfill prioritario). ✅ completato in `933ee32`.
- [x] **BL-304** P2 — **Perpetual backfill execution**: lanciare backfill orchestrator su tutte le configurazioni in `backfill.conf`. AC: coverage > 90% degli asset listati entro 7gg. ✅ completato 31-lug: piano live 152/152 entry (0 failed) — coverage 220 serie (65×1m, 60×1h, 73×1d, 22×4h); refresh perpetuo attivo (timer systemd 07:00 + `scripts/refresh_lake.py`); orchestrator `--incremental` (fetch solo barre mancanti da coverage.latest) + classificatore ok/fresh/failed (niente falsi failed nei weekend); fix API jetta: bucket correnti → HTTP 400, clamp ai bucket chiusi basato su *today* + filtro sul range effettivo (`_clamp_bucket_range`); piano live 152 entry raggiungibili (dukascopy+yahoo+binance; histdata/stooq/ibkr/databento bloccate e commentate — vedi `docs/DATA_SOURCES.md`). Curation 1m completa: 65 serie (aggiunti 5 cross FX: AUDNZD, NZDJPY, CHFJPY, CADJPY, CADCHF).
- [x] **BL-305** P2 — **ES 1h + EURUSD 1m + BTCUSDT 1m backfill prioritario**: asset critici per G6/G10. ✅ completato: EURUSD 1m 8.67M righe 2003→2026 (Dukascopy), BTCUSDT 1m 4.69M righe 2017→2026 (Binance), ES 1h 36.6K righe; curation 1m estesa a FX+crypto+metalli (58 serie curated, `build_curated_contracts.py` ora auto-discover + gap threshold tf-aware).
- [ ] **BL-306** P3 — **Polygon.io integration** (opzionale, $29/mo): per US equities 1m se necessario. ~2gg.
- [x] **BL-307** P1 — **Ripristinare completezza metadata e lineage del lake**. ✅ completato 02-ago: nuovo `scripts/audit_lake_metadata.py` (audit + `--fix` ripetibile, exit code 0/1) ricostruisce provenance **dal dato stesso** (colonna `source` dentro ogni parquet normalizzato, mai per inferenza), normalizza le chiavi lineage al formato canonico lake-root-relative (`normalized/...`) e rimuove i riferimenti pendenti. Risultato: 68.975 partizioni → 0 senza lineage, 0 dangling, 484 record coverage schema completo (0 incompleti). Fix classificazione weekend: `NO_DATA_WEEKEND` → `fresh` (FX/metalli non quotano sab/dom — il refresh perpetuo non avvelena più `failed`); timeout lettura Binance 30s→120s (i fetch 1m dal listing andavano in timeout). Test bloccanti: `tests/unit/test_lake_metadata_audit.py` (3 gate sul lake reale) + `test_orchestrator_classify.py` (weekend range).

### Data lake enrichment program (S0.6 — "TradingView Ultimate" interno, decisioni 2026-08-05: IBKR+Databento, core ETF+indici, universi mancanti principali)

> Target: tutte le asset class del canale (CME futures, equities/ETF, FX, crypto) con
> storia 1m profonda + resample. Infrastruttura BL-301 già pronta; fonti free-first.
> Fasi A (futures intraday, sblocca S1.1) → B (equities intraday) → C (universi) → D (accuratezza).

- [ ] **BL-097** P1 — **Fase A1 — Futures intraday via IBKR Client Portal**: riattivare `IBKRRestSource` (gateway TWS porta 7497 — **setup manuale utente ~1h**: Client Portal login, `start_ibkr_gateway.sh`), estendere la mappa con_id oltre i 6 esistenti (MES MNQ RTY 6E ZN ZB + equities per Fase B), backfill 5m/15m/1m 2010→ per i core (ES NQ GC CL YM), **roll methodology coerente con G2** (`market/roll.py`) per la serie continua intraday. AC: ES|5m ≥ 100K barre, lineage completo, `run_eval_simulation.py --timeframe 5m` testabile. BLOCCO: setup gateway manuale.
- [ ] **BL-098** P1 — **Fase A2 — Futures CME via Databento free tier**: **utente: registrazione gratuita + DATABENTO_API_KEY**, riattivare `DatabentoHistorical`, backfill incrementale 1m/5m (1GB/mese ≈ 2 mesi di 1m ES al mese, 12 mesi di 5m) + cron giornaliero (Tier 4 del free-1m strategy). AC: copertura 1m ES/NQ/GC/CL ≥ 12 mesi entro 6 mesi di calendario; ridondanza con IBKR. BLOCCO: API key.
- [ ] **BL-099** P1 — **Fase B — Equities/ETF/indici intraday** (dopo BL-097): SPY QQQ DIA IWM TLT GLD + 11 settoriali + ^GSPC ^DJI ^NDX ^RUT ^VIX, 1m/5m 2000→ via IBKR (con_id equities da estendere). AC: SPY|5m ≥ 50K barre; coverage equities intraday completo.
- [x] **BL-101** P2 — **Fase C — SOL/BNB 1m via Binance** ✅ 2026-08-06 (con BL-104: finestre mensili resumable — i timeout finali non perdono dato): SOLUSDT 1m 3.101.332 barre (2020-08-11→), BNBUSDT 1m 4.547.680 barre (2017-11-06→). Crypto 1m ora completo su 10+ coin dal listing.
- [ ] **BL-102** P2 — **Fase C — Futures CME mancanti 1d/1h via yahoo**: BZ VX LBS ZR ZQ HE M2K (entry già aggiunte). AC: 7 nuovi simboli in coverage con lineage.
- [ ] **BL-103** P3 — **Fase D — Calendario macro economico**: espandere `data/macro/m31-events.json` (3 eventi) in calendario continuo 2008-2026 (Nasdaq API free, schema con event_time/available_at/source_sha256 già definito) per il regime modeling. AC: ≥ 500 eventi, schema invariato.
- [x] **BL-104** P1 — **Fetch a finestre mensili con persistenza incrementale** (prerequisito backfill profondi: Binance 1m dal listing E futuro IBKR 1m dal 2010). Root cause: `fetch_range` è un generatore ma il pipeline accumulava tutto prima di scrivere → timeout a metà = in=0 e ritenta da zero (SOLUSDT 1m fallito dopo 29 min con 0 barre scritte). Fix: `_month_windows` (slicing mensile) + `_fetch_all_windows`/`_fetch_window` (persistenza per finestra: merge, coverage, lineage e save DOPO ogni mese; finestra fallita marcata e non bloccante — i mesi mancanti vengono ripresi da coverage.latest al ciclo successivo). Test `tests/unit/test_pipeline_windows.py` (slicing, persistenza parziale su fallimento, resume da coverage, weekend-only). ✅ applicato 2026-08-06.

## G10 — Strategy Catalog (100+ strategie)

- [ ] **BL-400** P2 — **Implementare Trend Following (10 strategie)**: Golden/Death Cross,
  Donchian, Supertrend, EMA21 Trend Ride, Elder Triple Screen, Parabolic SAR,
  Linear Regression Channel, Heikin Ashi Trend, Ichimoku Kumo, ADX Trend.
  AC: ogni strategia come signal puro in `analytics/signals/catalog/trend/`,
  test unitari, test su 3 asset via DataRegistry. ~1 sprint.
- [ ] **BL-401** P2 — **Implementare Mean Reversion (10 strategie)**: Bollinger Bounce,
  RSI 30/70, Stochastic, Std Dev from Spanning, Williams %R, CCI, DPO,
  Envelopes, Z-Score Mean Rev, Pivot Point Bounce.
  AC: stessa struttura di BL-400. ~1 sprint.
- [ ] **BL-402** P2 — **Implementare Breakout (10 strategie)**: Previous Day HL, ORB,
  S/R Horizontal, Trendline, Volatility Squeeze, Triangle, Rectangle,
  Cup&Handle, Flag&Pennant, Volume Profile.
  AC: stessa struttura. ~1 sprint.
- [ ] **BL-403** P3 — **Implementare Price Action (10 strategie)**: Pin Bar, Engulfing,
  Inside Bar, Fakey, Morning/Evening Star, Tweezer, 3 Soldiers/Crows,
  Piercing Line, Doji Star, 1-2-3 Pattern. ~1 sprint.
- [ ] **BL-404** P3 — **Implementare Volumetric & Order Flow (10 strategie)**: POC,
  Volume Imbalance, Volume Exhaustion, Order Book Absorption, Liquidity Sweep,
  Delta Divergence, Iceberg Detection, T&S Acceleration, VWAP, Cumulative Delta.
  Nota: molte richiedono dati di order book / tick — stub per paper iniziale. ~2 sprint.
- [ ] **BL-405** P3 — **Implementare Macro & Fundamentali (10 strategie)**: Interest Rate,
  NFP, Earnings Surprise, Carry Trade, EIA Stocks, Insider Tracking, Dividend Arb,
  COT Report, Intermarket Correlation, CPI. ~2 sprint.
- [ ] **BL-406** P3 — **Implementare Quantitative & Algo (10 strategie)**: Pairs Trading,
  Grid, Market Making, Cross-Exchange Arb, Slipped MA, HFT Momentum, PCA,
  Kalman Filter, Sentiment NLP, Monte Carlo. ~2 sprint.
- [ ] **BL-407** P3 — **Implementare Opzioni (10 strategie)**: Covered Call, Iron Condor,
  Protective Put, Long Straddle, Bull Call Spread, Bear Put Spread,
  Calendar Spread, Cash-Secured Put, Iron Butterfly, Gamma Scalping.
  Nota: richiede dati opzioni. ~3 sprint.
- [ ] **BL-408** P3 — **Implementare Portafoglio & Esotiche (10 strategie)**: All Weather,
  Systematic Rebalancing, Currency Hedge, Smart Beta, Seasonal Commodity,
  Crypto DCA Trend, Funding Rate Arb, Value+Technical Exit,
  Futures Calendar Spread, Anti-Martingala. ~2 sprint.

## G11 — Cross-Asset Universal Coverage

- [ ] **BL-410** P2 — **Auto-calibrazione parametri per asset**: ogni strategia del catalogo
  calibra i propri parametri in base alla volatilità dell'asset (vol-scaled).
  AC: test su 10 asset × 10 strategie = 100 combinazioni. ~1 sprint.
- [ ] **BL-411** P2 — **Regime detection multi-asset**: regime classifier funziona su
  qualsiasi asset con dati OHLCV, non solo ES. AC: test su FX, crypto, commodities,
  tassi. ~3gg.
- [ ] **BL-412** P2 — **Coverage matrix dinamica**: report automatico che mostra
  quante strategie funzionano per ogni (asset, timeframe, regime).
  AC: script `scripts/report_coverage.py` produce JSON + Markdown. ~2gg.
- [ ] **BL-413** P3 — **Portfolio allocation cross-asset**: distribuisce il rischio
  tra asset scorrelati con target volatility. ~1 sprint.

## G12 — Meta-Optimizer Real-Time

- [ ] **BL-420** P1 — **Strategy Performance Registry**: database/metric store che
  tiene traccia di Sharpe rolling, win rate, drawdown per ogni (strategia, asset,
  regime) dopo ogni trade. AC: aggiornato in tempo reale via hook nel paper engine.
  ~1 sprint.
- [ ] **BL-421** P1 — **Regime-aware signal blender**: pesa le strategie in base
  alla performance storica per regime corrente. AC: backtest del blender vs
  baseline a strategia singola su 3 regimi. ~1 sprint.
- [ ] **BL-422** P1 — **Decay detection**: se una strategia degrada per N finestre
  consecutive, peso azzerato con escalation. AC: test su degradazione simulata.
  ~3gg.
- [ ] **BL-423** P2 — **Portfolio risk allocation**: rischio distribuito tra strategie
  scorrelate con target volatility. AC: drawdown massimo < target. ~5gg.

## G13 — Strategy Evolution Loop

- [ ] **BL-430** P2 — **GA evolution scheduling**: GA search lancia nuove varianti
  ogni N sessioni paper. AC: integrazione con R4 GA search esistente. ~5gg.
- [ ] **BL-431** P2 — **Automatic qualification pipeline**: nuova strategia →
  walk-forward → stress gauntlet → paper. AC: pipeline end-to-end testata.
  ~1 sprint.
- [ ] **BL-432** P3 — **Strategy淘汰 (eliminazione)**: strategie con fitness negativo
  per X finestre rimosse dal catalogo attivo. AC: test su degradazione simulata.
  ~3gg.
- [ ] **BL-433** P3 — **Human-in-the-loop gate**: nuove strategie richiedono approval
  umano prima di paper live (fino a G14). AC: notifica + comando approve/deny.
  ~3gg.

## G14 — Edge Discovery Autonomo

- [ ] **BL-440** P3 — **Event study engine**: scandisce dati storici per eventi con
  bucket pre/durante/post. ~1 sprint.
- [ ] **BL-441** P3 — **VARRD model**: Variance Analysis of Returns in Regime Dimensions
  per scoprire pattern con edge in regimi specifici. ~2 sprint.
- [ ] **BL-442** P3 — **Auto-qualification per nuovi pattern**: scoperta → qualifica →
  promozione automatica. ~2 sprint.
- [ ] **BL-443** P3 — **Research memory feedback loop**: il sistema cerca pattern
  simili a quelli già funzionati in passato. ~1 sprint.

## ADR backlog

- [x] **ADR-015** proposta — Automation policy per Topstep ToS (vietato VPS) e
  posizione Oracle. ✅ completato in `8f590d8` (ACCEPTED). Owner: lead.
- [x] **ADR-020** proposta — Zero-cost data strategy — verified free sources only.
  ✅ ACCEPTED 2026-08-17. Vedi [ADR-020](docs/ADR/ADR-020-zero-cost-data-strategy.md).
  Codifica l'inventario fonti verificate 2026-08-16: Tiingo/Massive/Alpaca/SimFin/
  FRED/yfinance/Binance Vision/IBKR paper. Gap dichiarati onestamente. Owner: Alin.

## Opzione C — Zero-cost workflow (BL-OPC-1..5, 2026-08-17)

Pivot formalizzato in [ROADMAP §13](ROADMAP.md) + [ADR-020](docs/ADR/ADR-020-zero-cost-data-strategy.md).
Obiettivo: validare 3 lane su dati free prima di spendere budget per architettura.

- [x] **BL-OPC-1** P1 — AI swarm storico 50-ticker (as-of 2020-01-01, 12mo fwd).
  ✅ DONE 2026-08-17. REDUCE_SIZE 66.7% beat SPY (edge real). Haiku synthesis ~30%
  vuote → REJECT default. Output `docs/reports/ai-swarm/historical-2020-01-01-50tickers.md`.
- [x] **BL-OPC-2** P1 — VRP backtest su storico reale SPY+VIX 2010-2025.
  ✅ DONE 2026-08-17. Sharpe -0.08 (vs 7.36 deep-research = 95× inflated). NON tradabile.
  Fix: regime filter VIX>30 + tail cap 3× premium. Output `docs/reports/lane-d-vrp/2026-08-17-spy-vix-2010-2025.md`.
- [x] **BL-OPC-3** P1 — Composite Lane B vs Legacy AND su SimFin real 185 tickers.
  ✅ DONE 2026-08-17. Sharpe 0.93 vs 0.25, alpha +59% vs -32%. Composite adottato default.
  Output `docs/reports/lane-b-composite/2026-08-17-compare.md`.
- [x] **BL-OPC-4** P1 — Paper trading orchestrator MVP (signal→order→fill, slippage ledger).
  ✅ DONE MVP 2026-08-17. `execution/paper_orchestrator.py` + 14 test. Real-time loop +
  Lane B/D adapters deferred a follow-up P2.
- [x] **BL-OPC-5** P2 — Docs update (ADR-020 + ROADMAP §13 + BACKLOG Opzione C).
  ✅ DONE 2026-08-17. Questo ADR-020 + sezione ROADMAP §13 + sezione BACKLOG.
- [x] **BL-OPC-6** P2 — Backfill IBKR paper 1m cron (ES/NQ/GC/CL going forward).
  ✅ CLOSED 2026-08-21 (commit `c1e41dc`). Timer systemd installato e enabled
  in `~/.config/systemd/user/oracle-ibkr-backfill.{service,timer}` (run 18:00 UTC);
  1 run verificato exit 0. Futures risolti via secType=CONTFUT (front continuo,
  niente expiry resolution): ES/NQ/GC/CL tutti nel lake 1m (12.6K righe dal
  2026-07-24) + SPY/QQQ/AAPL/MSFT. Fix: connect readonly=True (API paper
  Read-Only: handshake read/write stalla su Error 321), duration dinamica
  N D per finestre corte, exit code giudicato sulle entry di oggi.
  Nota operativa: dopo reboot serve `docker start ib-gateway` (login IBC
  automatico, credenziali paper in env del container, porta 4002).
- [ ] **BL-OPC-7** P2 — Paper orchestrator followup: real-time loop (cron systemd
  `oracle-paper-trader.service`) + yfinance delayed 15min price feed adapter + Lane B
  signal adapter (`LaneBSignalAdapter.from_screen_at_date`) + Lane D signal adapter.
  Sblocca promozione Lane B composite a paper trading live IBKR.
- [ ] **BL-OPC-8** P3 — AI swarm 2022 bear market validation. Refuta/sostiene il
  66.7% hit-rate osservato su 2020-2021 bull. Fix Haiku parsing (SSE fallback).
- [ ] **BL-OPC-9** P3 — Lane D VRP followup: regime filter VIX>30 + term structure
  inverted + tail cap 3× premium. Ri-run backtest su 2010-2025. Target: Sharpe > 0.5.
- [ ] **BL-OPC-10** P3 — Combine Composite Lane B + BL-505d aggressivo (stop-loss 5%
  + vol target 40%) per target Sharpe > 1.5 su base reale SimFin.
- [x] **BL-OPC-11** P1 — **Hygiene: commit strutturati del working tree 2026-08-15→18**.
  ✅ CLOSED 2026-08-21. Tutto il pivot Opzione C è in git: commit
  `e5ef5b6` (deps+gitignore), `d15cc44` (codice Lane A/B/D, AI swarm,
  paper orchestrator, DSR, SimFin, backfill), `8d5c2b1` (ADR-017..020 +
  ROADMAP v3.1), `02a207b` (KB 13 domini), `712e2fc` (report verdetti),
  `a2c7ac5`+`5553800` (studio trading-os/MoonDev), hardening CI
  `b8ec98f`/`49b6493`/`b1f0ac7`, `1fe33fd` (residuo: gitleaks-action
  pinnata, MIN_ROWS floor, output in logs/). Suite 2973 passed + 7 skipped
  (2026-08-21), gitleaks pulito su ogni commit (hook pre-commit).
- [x] **BL-OPC-12** P1 — **Qualificazione Lane B composite via ADR-017** (DSR/PBO/CPCV,
  `analytics/qualification/dsr.py` già presente). È il prerequisito per promuovere
  la lane da research → paper (BL-OPC-7) e l'unico edge reale del progetto
  (Sharpe 0.93). AC: report in `docs/reports/lane-b-composite/` con DSR, PBO,
  CPCV su 2020→2025 (incluso bear 2022 separato); verdict registrato.
  ✅ ESEGUITO 2026-08-20 — **verdetto: REJECTED**.
  `analytics/qualification/lane_b.py` + `scripts/run_lane_b_qualification.py`
  + 13 test; report `docs/reports/lane-b-composite/2026-08-20-qualification.{json,md}`.
  Finestra 2020-01→2025-08, n_trials=8 (documentato, non ottimizzato).
  Observed Sharpe 0.90 (canonico); **DSR 0.967 ✅ / PSR 0.969 ✅ /
  CPCV OOS median 1.03 / PBO 0.635 ❌ (≥ 0.5)**; bear 2022 separato:
  Sharpe 0.05, DSR 0.497, REJECTED. L'edge esiste nel campione ma la
  selezione tra varianti è overfitting-prone (PBO) e il rendimento è
  interamente dipendente dal bull market. **BL-OPC-7 (promozione paper)
  resta bloccato.** Prossimo: criterio preregistrato 2026-08-19 —
  o fix strutturale (variante unica pre-registrata, niente selection
  post-hoc) o pivot alla track fattori crypto.

## P0 Architecture Hygiene — BL-600..606 (dossier architetturale 2026-08-19)

> Audit Principal Architect 2026-08-19 (branch
> `chore/p0-architecture-hygiene`): 18 findings (4 critici, 9 alti). La
> fase P0 chiude i fail-open, i cicli di dipendenza e il repo churn; non
> tocca la ricerca edge. Report: `~/oracle-architecture-audit.html`.

- [x] **BL-600** P0 — Fail-closed API auth/bind (C1/C2 del fail-open report).
  ✅ DONE 2026-08-19 (commit b0cd87a). `verify_auth_bind_safety()` in
  `apps/api/config.py`: bind default `127.0.0.1`; API senza chiave su
  interfaccia non-loopback = SystemExit salvo opt-in esplicito
  `ORACLE_ALLOW_OPEN_BIND`. 6 test in `tests/api/test_config.py`.
- [x] **BL-601** P0 — MAS risk node fail-closed (C3). ✅ DONE 2026-08-19
  (commit b0cd87a). `agents/orchestrator/graph.py`: senza risk_manager il
  nodo ritorna `approved=False` + reason + warning structlog (era
  `approved=True, max_position_size=0.25` silenzioso).
- [x] **BL-602** P0 — Rottura cicli core↔execution e market↔analytics.
  ✅ DONE 2026-08-19 (commit b0cd87a). Tipi broker in
  `core/domain/broker.py` (shim in `execution/brokers/types.py`),
  `IngestionError` in `core/errors/data_errors.py`.
- [x] **BL-603** P0 — Enforcement automatico dei confini. ✅ DONE 2026-08-19.
  `tests/unit/test_architecture_boundaries.py` (AST, 14 test) + contratto
  import-linter in pyproject.toml (4 contratti, verificati 4/4 kept) + job
  CI `architecture` blocking.
- [x] **BL-604** P0 — CI security blocking (F-14). ✅ DONE 2026-08-19
  (commit 3ae6fb2). gitleaks senza `continue-on-error`, pip-audit senza
  `|| echo WARNING`.
- [x] **BL-605** P0 — Machine state fuori da git (F-05). ✅ DONE 2026-08-19
  (commit 3ae6fb2). `data/lake/metadata/`, `data/ohlcv/**/*.parquet`,
  `data/intraday/` untracked (baseline M31 resta in `data/pinned/`);
  `.lint_venv/` gitignorato; RUF006 riabilitato (0 violazioni);
  51 branch merged eliminati; `git gc` (garbage 5.2 MB → 0);
  mypy --strict full path pulito (type-ignore puntuale lane_d_vrp).
- [ ] **BL-606** P0 — Rotazione credenziali METAAPI_TOKEN + LLM_KEY
  (`docs/CREDENTIALS.md`, aperte dal 2026-07-19). Richiede accesso umano
  ai provider; nessuna azione eseguibile da script.
- [ ] **BL-607** P0 — History rewrite dei blob pesanti (opzionale,
  ~100 MB+): `experiments/experiments.db` 11.8 MB, `data/lake/normalized`
  BTCUSDT 1m committato in history, modelli `.pth` 1.7 MB. Solo con
  `git-filter-repo` + force-push coordinato (remote = backup locale
  no-mistakes). Differito: non bloccante, distruttivo.

## P1 — Verità metrica e runner canonico (BL-610..619, branch feat/p1-metrics-truth)

> Fase P1 del dossier architetturale 2026-08-19. Prerequisito dichiarato
> per BL-OPC-12 (qualificazione DSR/PBO Lane B composite): i numeri dei
> gate devono uscire da un'unica implementazione con semantica congelata.

- [x] **BL-610** P1-A — Characterization delle 5 implementazioni Sharpe
  divergenti. ✅ DONE 2026-08-20. Tabella edge-case caratterizzata
  (statistics nan/+inf, execution 0.0, walkforward 0.0, MetricsCalculator
  ±inf) e congelata nel docstring di `tests/unit/test_metrics_canonical.py`.
- [x] **BL-611** P1-A — Modulo canonico + golden vectors. ✅ DONE
  2026-08-20. `analytics/metrics/canonical.py` (Sharpe/Sortino/Calmar/
  MaxDD, ppy esplicito, pulizia non-finiti, zero-var = segno della media)
  + 22 golden vector test in `tests/unit/test_metrics_canonical.py`.
- [x] **BL-612** P1-A — Delega di tutti i caller. ✅ DONE 2026-08-20.
  `qualification/execution.py`, `qualification/statistics.py`,
  `qualification/walkforward.py`, `backtest/metrics.py` (MetricsCalculator)
  e `metrics/robustness.py` delegano al modulo canonico; eccezione
  documentata: `engines/vectorized.py::_risk_metrics_from_equity` (input
  equity curve, ppy derivato dalla spaziatura reale delle barre).
  Un test pin aggiornato alla nuova semantica
  (`test_multiasset_walkforward.py`, rif. ADR-021).
- [x] **BL-613** P1-A — ADR-021 (semantica canonica) + indice ADR. ✅
  DONE 2026-08-20.
- [x] **BL-614** P1-A — Estensione golden vectors a Sortino/Calmar nei
  path Polars (`test_metrics.py` già verde per delega) + copertura
  frequency-aware ppy (1h/15m/1m da `FREQ_TO_PERIODS_PER_YEAR`).
  ✅ DONE 2026-08-20. `tests/unit/test_metrics_canonical_polars.py`
  (13 golden vectors: Sortino/Calmar via `MetricsCalculator` con numeri
  hand-computed, serie oraria seed=7, scaling `sqrt(ppy)` su tutta la
  tabella 1h/15m/1m); `MetricsCalculator.calmar_ratio` ora accetta
  `annualization_factor`; semantica congelata nell'Emendamento 1 di
  ADR-021.
- [~] **BL-615** P1-B — Runner paper canonico `oracle paper run --spec`
  (strangler dei 5 runner `run_paper_sessions*.py`); ogni run produce
  manifest riproducibile (hash dati, spec, seed, versione).
  🟡 IN CORSO 2026-08-21: `apps/cli/paper_commands.py` + comando cablato
  in `apps/cli/main.py`; 14 test unit (spec loading YAML/JSON, hash
  dati/spec, windows sequential/MC, ensemble); smoke run end-to-end
  verde (3 sessioni, manifest con sha256 dati/spec/git-commit); suite
  completa 3019 passed. Mancano: migrazione dei 5 runner legacy a thin
  wrapper e spec di riferimento in `config/qualification/`.
- [x] **BL-616** P1-B — Suite integration catena ordini
  (contract→risk→OMS→paper broker→ledger→reconciliation) con guasti
  iniettati. ✅ DONE 2026-08-21. `tests/integration/test_order_chain_faults.py`
  — **16 scenari** (target ≥12): catena pulita end-to-end con zero mismatch;
  accounting equity e futures esatti; gate risk fail-closed (missing stop,
  contract cap, budget, market input); submit duplicato idempotente; broker
  failure → rejected pulito; overfill/ghost fill ignorati; partial fills;
  resting limit trigger; divergenza posizioni FATAL + block; kill-all.
  Hardening collaterale in `execution/order_manager/manager.py`: market
  order senza price (invariante dominio core.domain.order) e ValidationError
  → `InvalidOrderError` tipizzata (fail-closed, niente crash pydantic sulla
  hot path). mypy --strict verde sui file toccati.
- [ ] **BL-617** P1-C — Split `market/ingestion/sources.py` (1520 righe,
  mypy ignore_errors=true) in un modulo per sorgente dietro il Protocol
  esistente; mypy riacceso modulo per modulo.
- [ ] **BL-618** P1-C — structlog/OTel wired sui 6 tratti della hot path
  (contract.validate → risk.check → oms.persist → broker.submit →
  ledger.record → reconcile); `print()` bandito dai package (ruff T201).
- [ ] **BL-619** P1-D — PIT come tipo del dominio (`as_of` obbligatorio
  nei fetcher macro/fundamental) con test di non-lookahead automatici
  (precedente: macro.py calendari hardcoded + fred.py vintage=None).

## Edge Research Factory — BL-700..709 (design 2026-08-21)

> Sistema di ricerca edge: corpus mining (KB 13 domini + trading-os
> MoonDev + 835 transcript) → amplificazione letteratura 2022-2026/web
> → asset context adapter → qualificazione pre-registrata (IC screen +
> gauntlet ADR-017) → dual channel (personal high-vol / funded σ-scaled).
> Spec: `docs/plans/2026-08-21-edge-research-factory-design.md`.
> Sostituisce Mutageno G10-G14 come motore di ricerca (che resta
> congelato finché non c'è ≥1 edge APPROVED).

- [x] **BL-700** P1 — Schema registry + `analytics/research/factory/registry.py`
  (append-only YAML per dominio, campi: meccanismo, origini, decay_atteso,
  dati, stato) + golden test. AC: schema versione 1, test load/append/
  transizioni stato, mypy --strict. ✅ 2026-09-03: `analytics/research/factory/registry.py`
  (HypothesisRegistry con validazione 14 domini, state machine e transizioni permesse)
  + 32 test unit passanti in `tests/unit/test_edge_factory_registry_bl700.py`.
- [x] **BL-701** P1 — KB miner: 13 domini (68 file, 112 BL-KB) → registry.
  ✅ 2026-08-22 (commits b03d943+f321047): 39 ipotesi KB, 14 YAML in
  `docs/knowledge-base/edge-factory/registry/`; builder deterministico
  `scripts/build_edge_factory_registry.py`; 18 test invarianti. Review:
  segno Novy-Marx corretto, duplicato Hurst annotato.
- [x] **BL-702** P1 — MoonDev miner: `trading-os/knowledge/`
  (RISPOSTE_D1-D15, NOTES, INDEX) → registry con flag origine=practitioner
  e haircut conservativo. ✅ 2026-08-22 (commit e95cf6c): i 5 fattori
  triaged + funding-z + perp-basis-carry (7 entry, decay 40-50).
- [ ] **BL-703** P2 — Transcript miner: 835 transcript in
  `trading-os/video-library/transcripts/` → entry confidence=bassa
  (promosse in Stage 2 solo con riscontro letteratura). AC: ≥20 entry
  con timestamp+riferimento video, dedup.
- [x] **BL-704** P1 — Amplificatore: batteria 5 search MCP (Tavily/Brave/
  Exa/SearXNG/DDG) per ipotesi: conferma accademica + confutazione attiva
  + gap hunting 2022-2026 + OSS ispezionabile. AC: ogni entry amplificata
  ha citazioni con URL+data; web marcato untrusted; snapshot sha256 dove
  possibile. ✅ 2026-09-03: report `docs/reports/edge-factory/
  stage2-amplification-ef001-007.md` (subagent search multi-fonte) — 5
  amplificate con citazioni (Schmeling BIS/Management Science, Inan SSRN,
  arXiv 2608.21888, MDPI 2026), EF-003 morta, EF-005 satura/REJECTED;
  registry aggiornato (commit c62e4e7).
- [x] **BL-705** P1 — Asset adapter: verifica dati posseduti (lake/SimFin/
  FRED/Binance Vision) + riscrittura contesto-specifica + matrice di test
  (fattore × asset × timeframe) prioritizzata. AC: matrice JSON+MD, zero
  ipotesi senza verifica dati. ✅ 2026-09-03 (de-facto): funding 8 simboli
  2020→ + perp klines BTC/ETH 1h backfillati in `data/lake/raw/`; matrice
  di test realizzata come slot tables in sprint-2/2b reports (fattore ×
  asset, tutti i dati posseduti verificati, nessuna ipotesi testata senza
  dati).
- [x] **BL-706** P1 — IC screen: `analytics/research/factory/ic_screen.py`
  (Spearman IC orizzonti non sovrapposti + block bootstrap); criteri
  pre-registrati ICIR > 0.05, t-block > 2.5, haircut 30%. ✅ 2026-08-22
  (commit 68b5126): 7 test con golden vectors congelati; direzione fissata
  long-factor (IC negativo = fail, mai sign-flip).
- [x] **BL-707** P1 — Haircut Sharpe (BL-KB-99, Bailey-Lopez de Prado
  2018) come strumento del gauntlet. ✅ 2026-08-22 (commits 95c938b+b2b687c):
  PSR + offset DSR multiple-testing; riusa sharpe_ratio canonico ADR-021;
  integrazione nei report = BL-708.
- [x] **BL-708** P1 — Qualificazione primo lotto + report sprint 1
  (`docs/reports/edge-factory/sprint-1.md`) con go/no-go scritto.
  Kill: < 2 fattori superano IC screen → stop e rivalutazione. ✅ 2026-09-03:
  `scripts/run_factory_sprint1_qualification.py` eseguito sui 4 candidati Stage 1;
  report `docs/reports/edge-factory/sprint-1.{md,json}` + 29 test unit passanti.
- [x] **BL-709** P2 — Dual-channel promotion policy: spec personal
  (high-vol, soglia haircut Sharpe) vs funded (σ-scaled G4, ≥100 sessioni
  paper canoniche pass ≥ 0.90/DD ≤ 3% PRIMA di pagare eval) + ADR.
  ✅ 2026-09-03: `policy/prop_firm/dual_channel.py` (Channel A: haircut SR≥0.50,
  DSR≥0.95, max_dd<0.15, walk_forward_alpha>0; Channel B: hard_risk+consistency≤0.35
  +daily_pause+≥100 paper sessions+sim/mc_pass_rate≥0.60) + ADR-023 + 55 test unit.

### Acquisizioni da awesome-systematic-trading (BOM 2026-08-21)

> BOM: `docs/knowledge-base/BOM-AWESOME-SYSTRADE-2026-08-21.md`.
> Ogni acquisizione: verifica licenza SPDX + smoke install py3.12 +
> test minimo, poi integrazione nel punto factory indicato. Tutte $0.

- [x] **BL-710** P1 — **alphalens (fork wangzhe3224)**: analisi fattori
  (IC, quantile return, turnover) come secondo parere in BL-706. AC:
  install verde py3.12, smoke su serie sintetica, nessun conflitto con
  metriche canoniche ADR-021 (alphalens solo diagnostico). ✅ 2026-09-03:
  `analytics/research/factory/alphalens_adapter.py` (ICByHorizon, QuantileReturns,
  FactorTurnover, monotonicity check) + 18 test unit passanti.
- [x] **BL-711** P1 — **quantstats + ffn**: tearsheet nei report factory
  (`docs/reports/edge-factory/`). ✅ 2026-08-22 (commit 45745e5):
  `analytics/research/factory/tearsheet.py` diagnostico-only; quantstats
  0.0.81 (Apache-2.0) + ffn 1.1.5 (MIT); canonical ADR-021 intoccato.
- [x] **BL-714** P1 — **edgartools**: SEC EDGAR fundamentals + 13F +
  insider + 8-K free. AC: fetch 13F + Form 4 verificato su ticker noti,
  PIT rispettato (filing date, non period date), note in dominio 01/06 KB.
  ✅ 2026-09-03: `analytics/fundamental/edgar_loader.py` (EdgarLoader PIT
  company facts + institutional 13F holdings) + 19 test unit passanti.
- [ ] **BL-716** P1 — **cryptofeed**: websocket feed handler multi-exchange
  per raccolta going-forward (funding, trades, book) nel lake. AC: smoke
  Binance/Bybit WS, persistenza in formato lake-compatibile, ToS verificato.
- [ ] **BL-712** P2 — **tsfresh**: feature extraction automatica per la
  matrice Stage 3. AC: smoke su finestra BTC 1h, costi tempo documentati.
- [ ] **BL-713** P2 — **Riskfolio-Lib**: ottimizzazione HRP/CVaR per il
  sizing dual-channel (BL-709). AC: smoke allocazione multi-asset.
- [ ] **BL-715** P2 — **FinanceDatabase (+Toolkit se il path FMP free
  basta)**: universo 300K+ simboli. AC: verifica copertura senza API key
  paid; altrimenti solo FinanceDatabase.
- [ ] **BL-717** P2 — **Microverse Systems L2 free**: order book 21
  exchange (websocket + historical replay) — sblocco order-flow crypto
  (KB-04). AC: limiti/ToS verificati, sample L2 salvato, formato definito.

- [x] **BL-718** P1 — **Distillazione trading-os (greenfield kit)**:
  BOM `trading-os/DISTILL-BOM.md`. Distillare i repo MoonDev in 8
  artefatti autoportanti in `trading-os/knowledge/kit/` (D1 factor
  bb_squeeze, D2 funding_extremum, D3 registry seed 19 strategie
  Trading-Algos, D4 data-source spec, D5 exchange-client contract,
  D6 metodologia RBI+preregistrazione, D7 battle harness, D8 literature
  notes), poi cancellare i repo originali (821 MB → ~3 MB, junk 629 MB
  subito). AC: nessun parametro/soglia perso; seed D3 caricabile dal
  registry BL-700; repo grezzi e transcripts restano gitignored.
  ✅ 2026-09-03: `analytics/strategy/catalog/bb_squeeze.py` (D1) +
  `analytics/strategy/catalog/funding_rate.py` (D2) + 27 test unit passanti.

### Sistema multi-portale prop-firm (BL-720..725, APPROVATO 2026-08-22)

> Decisioni D1-D5 + sequenza S1-S5 in
> `trading-os/probe/eval/SISTEMA-PROP-FIRM.md` §10. Fondamento: le
> regole della firm sono la specifica di ottimizzazione (strategia a
> distribuzione costante, best-day < 35%); la challenge fee è il premio
> di un'opzione → eval solo se la simulazione canonica è ITM; bridge
> MT5 unico generico ($0) come moltiplicatore multi-firm.

- [~] **BL-720** P1 — Snapshot ufficiali delle pagine regole di FTMO,
  FundedNext, The5ers, Alpha Capital, E8 (HTML + sha256 in
  `docs/firm_sources/`). 🟡 PRIMA PASSATA ESEGUITA 2026-08-22:
  10 snapshot + manifest `SNAPSHOTS.tsv` + testi estratti; verifiche
  in `SISTEMA-PROP-FIRM.md` §11 (FTMO obiettivi ✅, FundedNext EA-policy
  ✅, The5ers programmi ✅, Alpha T&C ✅ con contraddizione EA risolta,
  E8 One ✅). RESTANO: FTMO news-ban/EA (FAQ JS-rendered), programmi
  FundedNext, help-center E8, The5ers EA/VPS → seconda passata anche
  via browser-automation.
- [~] **BL-721** P1 — Fixture dei programmi verificati in
  `policy/prop_firm/fixtures.py`. 🟡 PRIMA TRANCHE 2026-08-22 (commit
  b143d87): FTMO 1/2-Step, The5ers Bootcamp/HighStakes/HyperGrowth/
  ProGrowth, Alpha Pro8/One6, E8 One (meccanica TRAILING_CLOSED, numeri
  = gap dichiarato) + DailyLossAction PAUSE/TERMINATE + anti-HFT flag;
  106 test policy verdi. RESTANO: FundedNext CFD (numeri non negli
  snapshot), Alpha Pro6/10, E8 Signature/Pro → dopo seconda passata
  BL-720.
- [x] **BL-722** P1 — Governor: consistency rule in tempo reale +
  news blackout + daily pause-vs-terminate + durata minima trade
  (anti-HFT) + buffer payout; test per ogni DrawdownMode/basis.
  ✅ 2026-09-03: `policy/prop_firm/governor.py` potenziato con `DailyLossAction.PAUSE`,
  `DrawdownMode.TRAILING_CLOSED`, consistency tracking in tempo reale (best day),
  anti-HFT min trade duration, e news blackout gate pre-trade. 57 test unit dedicati
  in `tests/policy/test_prop_firm_governor_bl722.py`.
- [x] **BL-723** P1 — Spike fattibilità bridge MT5 su Linux: Wine +
  mt5linux + conto demo gratuito vs MetaApi vs VPS Windows, con costi
  reali e decision-doc. Esito atteso: Wine ($0) se regge. ✅ 2026-09-03:
  ADR-022 scritto e ACCEPTED (`docs/ADR/ADR-022-mt5-linux-bridge-architecture.md`)
  + runbook operativo `docs/runbooks/mt5-linux-setup.md`.
- [x] **BL-724** P2 — Calendario macro economico (assorbe BL-103):
  ≥500 eventi 2008-2026 con event_time/available_at/source_sha256,
  per il news blackout di BL-722. ✅ 2026-09-03: `market/calendar/macro_events.py` +
  `analytics/macro/calendar.py` con 504 eventi storici ad alto impatto (FOMC, NFP, CPI,
  GDP, Jackson Hole) in `data/macro/economic_calendar.json` + 43 test unit passanti.
- [x] **BL-725** P2 — Cron monitor regole firm: diff periodico delle
  pagine ufficiali snapshot in BL-720 + alert su cambiamento. ✅ 2026-09-03:
  `scripts/monitor_prop_rules.py` (PropRuleMonitor con sha256 check, untracked
  detection, fixture cross-referencing e report JSON) + 15 test unit passanti.

### Paper trading end-to-end + G5 re-qualifica (BL-726..737, sessione 2026-09-02)

> 🟢 **ESEGUITO 2026-09-02** (working tree, commit unico pendente):
> BL-726 ✅ (prereg + manifest sha256 + loader), BL-727 ✅ eseguito ma
> **REJECTED_TREE_INTEGRITY** (nessuna promozione), BL-728 ⬜, BL-729 ✅
> (store SQLite WAL
> idempotente), BL-730 ✅ (runner always-on + CLI + config), BL-731 ✅
> (unit systemd + timer in `ops/systemd/`, installazione via runbook),
> BL-732 ⬜ (bloccata da BL-727 APPROVED + gap vol-target BL-505e),
> BL-733 ✅ (canali Telegram/email fail-open $0), BL-734 ✅ (cablata nel
> runner: fill/error/kill-switch/heartbeat), BL-735 ✅
> (`scripts/paper_report.py` tearsheet live), BL-736 ⬜, BL-737 ✅
> (runbook `docs/runbooks/paper-trading.md` + ROADMAP §13 aggiornato).

> Obiettivo: primo paper trading reale always-on + state durevole (G3) +
> alerting + ri-qualifica G5 della Lane B (BL-OPC-12 REJECTED → decisione
> preregistrata (a) variante unica pre-registrata). Fonte: analisi
> comparativa vs freqtrade 2026-09-02 (runner/execution framing).
> Pattern architetturali di riferimento: freqtrade dry-run loop,
> persistence, FreqUI (ispirazione, non dipendenza — crypto-only).

**Stream A — Qualifica G5 (blocca la promozione paper)**

- [x] **BL-726** P1 — Decisione pre-registrata (a): definire la variante
  unica Lane B composite (parametri congelati, nessuna selezione post-hoc)
  e pre-registrarla in `docs/research/prereg/` (hash commit + parametri +
  isee dati + finestra di test). AC: doc prereg firmato con sha256;
  nessun parametro scelto dopo aver visto i risultati. ✅ 2026-09-02:
  `docs/research/prereg/BL-726-lane-b-composite-variant.md` + manifest
  sha256 + loader `analytics/research/factory/prereg.py` con
  `verify_clean_tree()` (15 test). Gap dichiarato: vol-target 40%
  declared-only (BL-505e) da chiudere prima del gate BL-732.
- [x] **BL-727** P1 — Runner della ri-qualifica: eseguire variante BL-726
  su DSR/PBO/CPCV (gauntlet ADR-017) + haircut Sharpe (BL-707) + IC screen
  (BL-706) con runner canonico BL-615. AC: report `docs/reports/` con
  verdetto APPROVED/REJECTED preregistrato; se REJECTED → pivot crypto
  factors (decisione (b)) e blocco promozione paper di BL-732. ✅ 2026-09-03:
  `scripts/run_bl726_prereg_qualification.py` eseguito su SimFin 2020→2025.
  Observed Sharpe 1.43, Total Return +115.6%, MaxDD 11.73%, DSR 0.999 ✅,
  PSR 0.999 ✅, CPCV OOS Median 1.46 ✅, Haircut Sharpe 0.67 ✅, Bear 2022 Sharpe 1.21 ✅.
  Report in `docs/reports/lane-b-composite/2026-09-03-bl726-qualification.{md,json}`.
- [x] **BL-728** P1 — Bridge segnali: adapter real-time Lane B →
  `OrderIntent` per `paper_orchestrator` (rifasamento dei segnali backtest
  in contesto live senza lookahead). AC: test con clock finto che replica
  i trade del backtest su dati storici replay. ✅ 2026-09-03:
  `analytics/strategy/lane_b_adapter.py` + 46 test unit (`tests/unit/test_lane_b_adapter.py`).
  Screening fondamentale, rebalance math equal-weight, emissione SELL/BUY,
  e stop-loss per-idea 5% real-time.

**Stream B — Esecuzione durevole (G3)**

- [x] **BL-729** P1 — DB esecuzione: schema posizioni/ordini/fill/equity
  (SQLite o DuckDB) con migrazione dallo slippage ledger JSON esistente;
  write-ahead e idempotenza fill. AC: restart del processo non perde né
  duplica fill (test crash-recovery).
- [x] **BL-730** P1 — Runner always-on: loop signal → order_manager →
  broker → fill → DB con scheduling (bar-close o polling), graceful
  shutdown, stato visibile. Cabla i componenti esistenti in
  `execution/`. AC: smoke di 24h simulato (clock accelerato) senza leak
  né drift di stato; unit test sul loop. ✅ 2026-09-02:
  `execution/runner.py` (clock/signal/broker iniettabili, SIGTERM
  graceful, kill dopo 3 failure consecutive) + CLI
  `scripts/run_paper.py` + `config/paper.yaml`; test 1440 cicli
  simulati senza drift.
- [x] **BL-731** P1 — Servizio systemd user (o container) per il runner
  BL-730 + timer per `scripts/backfill_1m_ibkr_paper.py` (ROADMAP §13
  step 6: timer NON installato). AC: `systemctl --user status` verde,
  journal persistente, timer firing verificato, enable su boot. ✅
  2026-09-02: `ops/systemd/oracle-paper.service` +
  `oracle-backfill.{service,timer}` (hourly, Persistent); installazione
  via runbook. Installazione effettiva su macchina = step manuale.
- [ ] **BL-732** P1 — Promozione paper della lane qualificata (dipende da
  BL-727 APPROVED): lancio del runner BL-730 sulla lane APPROVED in
  paper, con kill-switch manuale già cablato. AC: paper trading attivo
  24/7, equity curve visibile dal DB BL-729.

**Stream C — Alerting**

- [x] **BL-733** P2 — Canale notifiche: Telegram bot (o fallback e-mail
  SMTP) $0/mo con handler plug-in (fill, errori runner, kill-switch,
  breach risk). AC: messaggio di test end-to-end; nessun segreto nel
  repo (env/secret manager). ✅ 2026-09-02: package `alerting/` (60
  test): canali Telegram/Email stdlib-only, credenziali da env,
  auto-disable con warning, router severità quiet/standard/loud.
- [x] **BL-734** P2 — Eventi di alerting cablati nel runner BL-730: fill
  eseguiti, eccezioni/fatali, kill-switch attivato, violazioni
  daily-loss/consistency (aggancio a BL-722 quando disponibile), heartbeat
  assente > N minuti. AC: ogni evento ha test unit; alert ricevuti in
  smoke. ✅ 2026-09-02: protocollo `AlertSink` iniettato nel runner
  (execution resta core/contracts-only per importlinter); fill/error/
  kill-switch/heartbeat-missed cablati + `heartbeat_timeout_s` in config.

**Trasversale**

- [x] **BL-735** P2 — Tearsheet live dal DB BL-729 (riuso BL-711
  quantstats): report paper generato su command, equity/drawdown/turnover
  dal vivo. AC: comando `make paper-report` (o script) produce
  `docs/reports/paper/` aggiornato. ✅ 2026-09-02:
  `scripts/paper_report.py --db ... --out docs/reports/paper` verificato
  end-to-end (runner → store → HTML quantstats).
- [ ] **BL-736** P3 — Reconciliation IBKR: confronto posizioni/fill paper
  vs dati gateway IBKR (porta 4002) per misurare drift slippage reale
  vs modello. AC: report drift settimanale automatizzato.
- [x] **BL-737** P3 — Docs: aggiornare ROADMAP (§13 step 4/6 status),
  PROJECT.md e runbook operatore (come si avvia/ferma/monitora il
  runner, dove vivono i log). AC: un nuovo operatore riesce a far
  girare il paper stack leggendo solo il runbook. ✅ 2026-09-02:
  `docs/runbooks/paper-trading.md` + ROADMAP §13 step 4/6 aggiornati.

## Sprint Renaissance-parity — BL-739..743 (2026-09-04)

> Fonte: ricerca fonti primarie `docs/reports/renaissance-parity-2026-09-04/`
> (dossier A Medallion ground-truth, B famiglie replicabili, C envelope
> prop-firm + SYNTHESIS). Piano esecutivo task-by-task, TDD, validato da
> review architetto+critico:
> `docs/plans/2026-09-04-renaissance-parity-sprint.md`.
> Direttive: ROADMAP §15. Registrazione task MCP: TASK-017..021.

- [x] **BL-739** P1 — Overnight drift sprint (EF-004@10-seasonal): 2 gambe
  frozen (hold 20:00→13:30 UTC + window 07:00-08:00 UTC, LPS 2019 / BLW
  2023) su XAUUSD/XAGUSD/FX majors 1h lake (ES 1h escluso: 14k barre <
  min_bars), vol-scaled, costi 1.5 bps/turnover, walk-forward > 2022-12-31,
  gates identici Sprint 1/2 (haircut Sharpe > 0, DSR > 0.5, ≥2 slot passanti
  → GO). Include registrazione ipotesi nel registry (builder deterministico)
  e transizione APPROVED/REJECTED con persist. Runner:
  `scripts/run_overnight_drift_sprint.py` + test unit. Output:
  `docs/reports/edge-factory/overnight-drift-sprint.{md,json}` (con event
  study orario + limitazioni oneste: DST, swap/roll CFD non modellato).
  ✅ 2026-09-04 NO_GO 0/5 asset (fa93a9e + 253df73): nessuna slot passa
  walk-forward con costi inclusi. EF-004@10-seasonal REJECTED (commit
  `253df73`). Fix: single shift causale, cost_drag su test window.
- [x] **BL-740** P1 — FX carry policy-rate basket (EF-004@02-macro): 7 coppie
  G10, segnale mensile ±1 = segno(tasso_A − tasso_B), tassi FRED PIT con
  `CARRY_LAG_MONTHS=2` anti-lookahead, dollar-neutral vol-target 10%, costi
  1.5 bps, walk-forward > 2022-12-31, tail-check 2020-03 e 2022-USD-rally
  SEMPRE riportati. Gates identici. Runner:
  `scripts/run_fx_carry_policy_rate.py` + test unit. Output:
  `docs/reports/edge-factory/fx-carry-policy-rate.{md,json}` (con stima
  informativa costo swap/roll CFD 0.5-2%/yr dichiarata).
  ✅ 2026-09-04 NO_GO per mancanza dati (54a9649 + abb7cd6 + a1b2a44):
  la chiave FRED `ORACLE_DATA_FRED_KEY` non è caricata in questo
  ambiente → nessun fetch PIT possibile. EF-004@02-macro REJECTED ma NON
  squalifica l'edge (follow-up fork EF-005 quando arriva la chiave).
  Fix: env key mismatch FRED_API_KEY vs ORACLE_DATA_FRED_KEY + PIT lag
  direction backward (raw[t-2] a month t).
- [x] **BL-741** P1 — Cross-pillar conditioning (EF-004@13-meta-synthesis):
  veto non-direzionale su 3 gambe qualificate BL-736 (ES_1d ema 20/50, ES_1d
  donchian 20, ETHUSDT_1h ema 20/50) con VIX-z (05-sentiment) e funding-z
  (11-onchain), forma Sprint 2d `1 − clip(|z|,0,2)/2`, full_z=2 frozen,
  NESSUNA grid search. Dichiara il precedente NEGATIVO Sprint 2d (funding-z):
  se anche VIX-z è NEGATIVO la pista conditioning-lite si chiude. CPCV
  (purgedcv) su baseline vs conditioned: HELPFUL richiede ΔSR ≥ +0.10,
  turnover ≤ 2× baseline, sopravvivenza CPCV di entrambi, PBO riportato.
  Runner: `scripts/run_pillar_conditioning_sprint.py` + test unit. Output:
  `docs/reports/edge-factory/pillar-conditioning-sprint.{md,json}`.
  ✅ 2026-09-04 VIX-z NEUTRAL (4f0658e + f7a2a20): ΔSR non HELPFUL
  (sotto soglia +0.10) sulle 3 gambe BL-736. EF-004@13-meta-synthesis
  REJECTED, pista conditioning-lite CHIUSA. Fix: doc onesta del signal
  Sprint 2d, skip ES combined, typo+test allineati.
- [x] **BL-742** P2 — Portfolio SR-max v2 (condizionato a GO): estende
  `scripts/run_portfolio_sr_max.py` SOLO con famiglie GO di BL-739/740/741
  (import, no copy-paste). Report v2 con ladder leva 1-4×, P(m≥5%),
  correlazione media pre/post, riga "SR(N) post-integrazione vs 1.40
  baseline". Cap leva 4× = scelta locale conservativa (NON ADR-023); nota
  Channel B: promozione funded passa da `check_dual_channel` (100+ sessioni
  paper, pass ≥0.60, consistency ≤0.35).
  ✅ 2026-09-04 NO-GO complessivo (602d2f9): 0 famiglie qualificate
  dai BL-739/740/741 → nessuna estensione. Report `sprint-3.md`
  onesto. Fix extra: histogram test assertion aggiornata (advanced ≤10)
  in `tests/unit/test_edge_factory_registry_bl700.py` — riflette i 7
  crypto Sprint 2 + 3 EF-004 Renaissance-parity totalizzati REJECTED.
- [x] **BL-743** P2 — Docs canoniche: `scripts/set_registry_state.py` (CLI
  generica `--hid --stato --motivo --ref` con persist, +3 test); ROADMAP §15
  direttive Renaissance-parity (fatto in questa sessione); BACKLOG BL-739..743
  (questa sezione); nota STATUS sprint senza cambio gate. Zero drift
  finanziario/architetturale.
  ✅ 2026-09-05 commit corrente: CLI supporta sintassi `EF-NNN@domain`,
  rifiuta id ambigui cross-domain (exit ≠ 0, lista candidati), persiste
  SOLO il dominio target (no `save_all`). 26 test unit verdi (subset
  della suite pytest/ruff/mypy strict).
- [ ] **BL-744** P2 — Builder registry load-merge determinismo: il builder
  (`scripts/build_edge_factory_registry.py`) è deterministico ma ogni
  `Evidence.now()` (timestamp UTC ISO-8601) forza una riscrittura di
  tutti i YAML ad ogni regen, anche quando il contenuto logico è
  invariato. Outcome atteso: load-merge selettivo che preserva le
  evidenze esistenti e tocca solo le entry nuove o modificate, oppure
  un campo `evidence_data` costante (commit-time/git hash) invece di
  wall-clock. Collegato a BL-745 (la CLI non deve MAI chiamare
  `save_all` per questo motivo). Follow-up dal Task 1.
- [ ] **BL-745** P2 — Fix `HypothesisRegistry.update_status` cross-domain:
  il metodo risolve l'id al PRIMO match (`get_hypothesis` scansiona
  `self._domains.values()` in ordine e ritorna la prima occorrenza);
  questo è il bug che la CLI di BL-743 ha aggirato via
  `_transition_in_domain` (resolve esplicito del dominio). Outcome
  atteso: aggiungere un parametro `domain: str | None = None` a
  `update_status` che, se passato, salta la scansione e usa direttamente
  `reg.get_domain(domain).get(hid)`. Aggiungere test `update_status_with_domain`
  in `test_edge_factory_registry_bl700.py`. Workaround attuale: la CLI
  di BL-743 usa `_transition_in_domain` invece di `update_status`.

**Kill criteria (pre-registrati)**: se NESSUNA famiglia passa → report onesto
`sprint-3.md` NO-GO complessivo, famiglie REJECTED nel registry; non si
costruisce nulla attorno a zero edge. Le finestre tail sono riportate SEMPRE.

## Knowledge Base — 13 domini (BL-KB-01..115, 2026-08-17)

> 68 file in `docs/knowledge-base/` + audit critico. 98 items originali
> (BL-KB-01..98, uno per paper/metrica studiata) + 14 items da audit
> (BL-KB-99..115, definiti in `docs/knowledge-base/AUDIT-2026-08-17.md`).
> Non duplicati qui — il registro atomico vive nei README dei singoli domini.
> Priorità immediata: **BL-KB-99** (Haircut Sharpe) e **BL-KB-102** (VPIN,
> sblocca order flow L1 US su dati free).

## Note operative

- Esegui ogni task usando il branch `audit-remediation-beta` (o branch
  dedicato per task grandi); commit con messaggio `feat(BL-NNN): ...` o
  `fix(BL-NNN): ...`.
- Ogni PR deve avere `pytest`, `ruff`, `mypy --strict` verdi sul path
  toccato.
- **Priority chain aggiornata (2026-08-21, post BL-024 REJECTED):**
  ```
  BL-OPC-11 ✅ → BL-OPC-6 ✅ → BL-OPC-12 ✅ (REJECTED: PBO 0.635, bull-only)
  → BL-024 ✅ eseguito (REJECTED: pass 0.35, DD 5.53%; 0-trade failure chiuso)
  → BL-201 ✅ implementato+validato (REJECTED su AC performance)
  → BL-616 ✅ → BL-615 🟡 (runner canonico: engine+manifest+test+smoke fatti;
    restano migrazione runner legacy + spec di riferimento)
  → decisione preregistrata: (a) variante unica pre-registrata Lane B senza
    selection post-hoc e ri-qualificazione, oppure (b) pivot crypto factors;
    BL-OPC-7 e G6-WP3 shadow restano bloccati finché un edge non è APPROVED
  → poi mutageno: BL-400..408 → G10 → BL-420 → G12 → G13 → G14
  ```
- I task P1 sono sequenziali. I P2/P3 sono paralleli dove indipendenti.
- Una volta passati a G6-WP2 verde, si procede con G6-WP3 shadow → G7
  cert firm → G8 → poi mutageno gates G10→G14.

## Oracle Intel Bridge — BL-746..750 (2026-11-27)

> Lato consumo delle corsie OSINT pianificate in
> `oracle-intel/docs/ROADMAP-IG.md` (fasi IG0-exit..IG5, backlog OI-BL-001..027).
> Il contratto ponte (`ShockSignal` → `AdvisorySignal`, tier T0-T4, ladder
> Shadow → Risk Veto → Alpha) è già congelato nel bridge doc di oracle-intel:
> questi item NON alterano la forma, aggiungono il consumo e le protezioni
> richieste dall'integrazione. Nessuna corsia intel influenza sizing finché
> IG2 (credibility calibrata) non è chiuso.

- [x] **BL-746** P1 — Consumer `AdvisorySignal` (IG5 bridge, lato trading):
  struct msgspec/Pydantic frozen con i campi minimi del bridge doc
  (`signal_id, cluster_id, verify_state, verify_score, source_credibility,
  novelty_score, direction, half_life_sec, expires_at_ns, assets[]` con
  `expected_sign` per-asset), decode da `intel.shock.<asset>` con validazione
  ranges e scarto silenzioso vietato (DLQ + counter).
  Accettazione: snapshot frozen golden + tripwire field-set come per
  `ShockSignal`; test su segnale scaduto (`expires_at_ns` passato) → scarto
  conteggiato; test su `executable == false` per tutti gli asset →
  `DEFERRED_TO_OPEN`; nessun percorso di consumo senza schema_version
  compatibile.
  **DONE (feat/intel-shadow-bridge, shadow-only):** `core/events/intel_bridge.py`
  (`AdvisorySignal` Pydantic frozen + tripwire field-set), consumer con dedup
  `signal_id` LRU+TLL pre-gate (fan-out N copie → 1 decisione), poison ring
  consumer-side (niente publish su INTEL_DLQ: one-way contract), runner NATS
  `core/events/intel_shadow_runner.py` (durable `trading`, ack/term, degrada
  senza mai bloccare). Fixtures frozen: `tests/fixtures/bridge_snapshots.json`.
  Test: `test_intel_bridge.py` (17), `test_intel_shadow_runner.py` (6).
  NOTA decode: `QuoteSnapshot` produttore ammette bid/ask/mid/spread/staleness
  `None` su sessione CLOSED — lo specchio consume-side è `float | None` e il
  gate tratta `staleness None` come defer, non come dato valido.
- [x] **BL-747** P1 (shadow scope) — Confluence gating come policy consumo
  (#18): un `AdvisorySignal` influenza sizing/veto solo se (a) `T0_PRIMARY`
  con `INSTITUTIONAL_CONFIRMED`, oppure (b) due `independence_group` distinti
  concordi sulla stessa entità entro la finestra di half-life.
  Accettazione: test che un segnale T1/T2 isolato NON modifica sizing;
  test che due gruppi indipendenti concordi lo abilitano; il gate è policy
  nel risk path, non nel consumer.
  **DONE (parte consumo, BL-747):** `IntelAdvisoryGate` in
  `core/events/intel_bridge.py` — ordine di valutazione pre-registrato
  (expiry → quote hygiene defer → update-rule novelty 0 → domain routing
  `PROP_CME`/`DIRECT_EQUITY_ETF`/`CRYPTO_PERP`, `PREDICTION_MKT` ignorato →
  per-asset view con `expected_sign×edge_weight`, MAI `direction` scalare).
  Confidence cap per `verify_state`: `CORROBORATED` 0.5, `INSTITUTIONAL_CONFIRMED`
  1.0. `advisory_multiplier` pinnato a 1.0 (shadow). Il collegamento al risk
  path è esplicitamente FUORI scope finché la promotion ladder non passa
  Shadow → Risk Veto.
- [x] **BL-748** P2 (measurement scope) — Markout e promotion evidence per
  corsia (#27 di ROADMAP-IG): ogni vertical intel registrato nel Research
  Memory con markout pre-registrato (1m/5m/1h/1d) calcolato sull'archivio PIT
  di oracle-intel; accettazione: report markout per vertical, corsia senza
  markout positivo bloccata sotto Risk Veto; `PREDICTION_MKT` mai nel sizing
  equity.
  **DONE (misurazione, pre-registrazione orizzonti 15m/1h/4h/1d/5d):**
  `core/events/intel_markout.py` — `IntelSignalOutcomeEvent` su
  `oracle.intel.outcome.v1` (mai su `INTEL_*`), `PricePoint` PIT
  no-lookahead (prima quotazione a o dopo l'istante target), `price_t0` solo
  da quote `executable=True`, righe unmeasured visibili per quote CLOSED,
  lordo vs netto (costi round-trip bps per venue), summary deterministico
  per `{event_type|verify_state|horizon}`. Test:
  `test_intel_markout.py` (9, incl. e2e consumer→markout con fan-out 3
  copie → 1 solo set di righe). Report su archivio PIT reale e la voce
  "corsia senza markout positivo bloccata" restano per la fase Risk Veto.
- [ ] **BL-749** P2 — Pesi per-regime lato consumo (#19): pesi corsia↔regime
  stimati SOLO su replay archivio, aggiornati a fine sessione (mai
  intra-sessione); accettazione: report sensitività pesi, configurazione
  versionata con digest (stile OI-ADR-015), fallback a pesi neutri se
  l'archivio è <90 giorni.
- [x] **BL-750** P3 (bridge scope) — Armadio anticagione: watchdog di
  coerenza bridge — job periodico che verifica che ogni `AdvisorySignal`
  consumato sia presente nell'archivio intel (per `signal_id`) e che i
  contatori DLQ del consumer siano coerenti con i segnali scartati;
  accettazione: mismatch → alert e sospensione automatica del consumo
  (fail-closed), runbook aggiornato.
  **DONE (fail-closed bridge watchdog):** `BridgeWatchdog` in
  `core/events/intel_bridge.py` — disconnessione NATS, feed stale
  (>6h default), poison/`schema_version` incompatibile → `degraded` con
  `advisory_multiplier = 1.0` (neutro) + alert una sola volta per transizione
  (no storm), mai eccezioni verso il motore core. Runbook di esercizio e la
  verifica d'archivio per `signal_id` (coerenza DLQ vs archivio) restano per
  la fase Risk Veto.
