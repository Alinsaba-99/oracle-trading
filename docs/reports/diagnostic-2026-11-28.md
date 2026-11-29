# Diagnostica completa — 2026-11-28

**AGGIORNAMENTO POST-FIX (stessa giornata)**: regressione test risolta, Ruff/Format portati a verde, verifica completa rerunata sull'albero finale. Esiti aggiornati in §1-bis; il resto del documento descrive lo stato pre-fix.

## 1-bis. Remediation applicata e verifica finale

**Fix applicati (smallest scoped change)**
1. `tests/execution/test_paper_sessions_reale.py` — il test patchava `random.uniform/random` a livello modulo, ma il nuovo `PaperBroker` disegna da istanze `random.Random(seed)`. Sostituito il mock con stub `_DeterministicRandom` iniettato via `patch("execution.brokers.paper.random.Random", ...)` (uniform→0.0: slippage/latenza nulle; random→1.0: no partial fill), preservando l'intento originale: osservare solo la contabilità commissioni. 5 passed.
2. `scripts/run_paper_sessions_reale.py` — annotazione `new_entry: Decimal | None` prima del primo ramo (errore mypy pre-esistente fuori dal perimetro baseline, esposto dall'import del test).
3. Ruff: F401 (`genetics/fitness/interfaces.py`) e 3×I001 auto-fix; 4×ARG001 nei mock-guard di `tests/unit/test_run_paper.py` con `# noqa: ARG001` (convenzione repo per stub con firma reale); B007 risolto rinominando la variabile closure `_expected_start`; 3×ARG002 nello stub introdotto dal fix (noqa interface-parity).
4. `ruff format` applicato: 10 file riformattati (6 pre-esistenti + perimetro toccato).

**Verifica finale sull'albero post-fix**

| Check | Esito |
|---|---|
| `uv run --frozen pytest tests/ -q` | ✅ **3768 passed, 14 skipped, 48 warnings** (263.80 s) — 0 failed |
| `uv run --frozen ruff check .` | ✅ **All checks passed** (0 finding) |
| `uv run --frozen ruff format --check .` | ✅ **1035 files already formatted** |
| `uv run --frozen mypy --strict` perimetro baseline | ✅ **382 file, 0 errori** |
| `uv run --frozen mypy` apps/ + scripts toccati | ✅ **28 file, 0 errori** |
| `uv run --frozen lint-imports` | ✅ **4 contratti kept, 0 broken** |

Nota mypy (non bloccante): la sezione `warn_unused_configs` segnala override ora inutili (moduli non più in errore, es. `analytics.backtest.pybroker_integration`); pulizia config rimandata a review dedicata. Gli skip restano 14 vs 9 della baseline: dominati dai test legacy PostgreSQL skip-gated (`tests/integration/test_postgres_ledger_oms.py`, DSN hardcoded `localhost:5432` — azione 3 ancora aperta).

---

## 1. Diagnostica tecnica (pre-fix)

**Scope**: checkout `feat/p1-metrics-truth` @ `f3d5edd`, working tree dirty (80 path: 47 tracked modificati + 33 untracked). Nessun segreto letto; nessun DB reale toccato; nessuna modalità operativa abilitata.

**Contesto**: verifica dopo la sessione 2026-11-27 (baseline + roadmap production). Report collegati: `baseline-2026-11-27.md`, `production-roadmap-progress-2026-11-27.md`.

---

## 1. Diagnostica tecnica

| Check | Esito | Dettaglio |
|---|---|---|
| Suite completa `pytest tests/ -q` | ⚠️ **1 failed, 3767 passed, 14 skipped** (249 s) | Fallimento: `tests/execution/test_paper_sessions_reale.py::test_flatten_commission_is_included_in_net_pnl`. La baseline 11-27 era 3716 passed / 9 skipped e 0 failed → **regressione dell'albero corrente** (vedi sotto). Skipped saliti da 9 a 14. |
| Mypy strict (perimetro baseline: `core/ market/ analytics/ execution/ genetics/ research/ agents/ audit/ policy/ orchestration/`) | ✅ **PASSED** — 382 file, 0 errori | I 2 errori segnalati nella baseline 11-27 (`execution/brokers/paper.py:429` return `None` vs `BrokerFill`; `execution/runner.py:67` import/export `OrderIntent`) risultano **risolti** nell'albero attuale. `mypy` su `analytics core apps execution application`: 285 file, 0 errori. Nota: warn "unused section(s)" su override mypy per moduli non più in errore — pulizia config opzionale. |
| Import-linter | ✅ **4/4 contratti KEPT, 0 broken** | core leaf; contracts; market→core; execution→core+contracts. |
| Ruff check | ❌ **9 finding** (4 auto-fixabili) | `genetics/fitness/interfaces.py` F401; I001 × 3 (`scripts/run_bl726_prereg_qualification.py`, `tests/execution/test_paper_broker.py`, `tests/unit/test_run_paper.py`); B007 (`tests/integration/test_paper_execution_postgres.py:234`); ARG001 × 4 (`tests/unit/test_run_paper.py`, stub mock). |
| Ruff format | ❌ **10 file da riformattare** (era 14 in baseline; comunque fail) | Migliorato ma ancora bloccante release. |
| `uv lock --check` | ✅ | 278 pacchetti. |
| `git diff --check` (whitespace) | ✅ | |

### 1.1 Analisi della regressione test paper sessions

- **Sintomo**: `gross_realized_pnl` atteso 99.5, osservato **99.0** (commissione 1.7 corretta, flatten OK).
- **Causa**: il test patcha `execution.brokers.paper.random.uniform` / `random.random` **a livello di modulo**, ma l'albero corrente ha modificato `PaperBroker` per usare un RNG a istanza con seed (`self._rng = random.Random(seed)`; usato per slippage/partial-fill/latency). Il patch non intercetta più nulla: entra lo slippage reale del seed 42 e il P&L cambia.
- **Natura**: test con strategia di mock obsoleta rispetto alla nuova determinismo-by-seed del broker. Non è un bug finanziario dell'implementazione; è il test che non riflette più il contratto.
- **Fix proposto (minimo)**: nel test, passare al broker config con `paper_slippage_bps=0` e `paper_partial_fill_prob=0` (o iniettare/patchare `PaperBroker._rng`), rimuovendo il patch module-level; oppure costruire `PaperBroker(config, seed=<fisso>)` e aggiornare l'atteso. Da decidere con review — tocca anche `scripts/run_paper_sessions_reale.py` (costruttore `PaperBroker(config)` senza seed esplicito).
- **Delta skipped (9→14)**: coerente con gli skip module-level dei test legacy PostgreSQL (`tests/integration/test_postgres_ledger_oms.py` punta a `localhost:5432/oracle` con credenziali hardcoded nel sorgente — punto 3 next-move confermato ancora aperto). Nota sicurezza minore: DSN con user/pass nel codice dei test legacy.

### 1.2 Percorso paper (stato tecnico)

- `PaperBroker` ora supporta: RNG iniettabile/seedato, `snapshot()` con `rng_state`, `restore()`, `state_fingerprint()` (replay parity), fill engine opzionale `RealisticPaperFillEngine` con partial fill e reject.
- `_fill()` può restituire `None` (order non filled) — tipizzato `BrokerFill | None`; coperto da mypy strict.
- Migrazione canonica: `db/migrations/002_paper_execution_state.sql`. Config paper: `config/paper.yaml` (SQLite = proiezione diagnostica; stato finanziario PAPER = PostgreSQL).
- Env paper definito in `.env.example`: `ORACLE_PAPER_API_KEY`, `ORACLE_PAPER_POSTGRES_DSN`, `ORACLE_PAPER_READ_DSN`, `ORACLE_PAPER_ACCOUNT_ID` (separazione principi read/write confermata a livello config).
- Un servizio PostgreSQL locale è in ascolto su `127.0.0.1:5432` (nessun accesso effettuato in questa diagnostica; i test integration legacy che lo referenziano sono skip-gATED).

---

## 2. Diagnostica finanziaria

### 2.1 Stato gate (tabella autoritativa, non modificata)

| Gate | Stato | Evidenza |
|---|---|---|
| G5 research truth | ❌ **REJECTED** | ADR-016 Fase 5: median Sharpe **-0.251** < 0.5, worst DD 3.98%, 0 hard breach, luck p=1.0 → nessun edge statistico. Rerun canonico `m31-rerun-final` (ensemble v2, N onesto): median Sharpe **-2.51**. 0/9 multi-asset vs buy&hold; 8/8 candidati sweep REJECTED. |
| G6 paper | ❌ **REJECTED** | BL-024 2026-08-21: 100 sessioni EdgeEnsembleV2, 390 trade reali, P&L +$16.273, reconcile 100% — ma **pass rate 0.35** (< 0.90) e **mean max DD 5.53%** (> 3%). Fallimento "0 trade" chiuso per sempre; l'infrastruttura funziona, manca l'edge. |
| G7 prop-firm | ⚪ NOT_STARTED | Dipende da G5+G6+certificazione poli. |
| G8 funded | ⚪ NOT_STARTED | Bloccato. |
| G9 continuous ops | ⚪ NOT_STARTED | Bloccato. |
| Lane B composite (BL-726/727) | ❌ **REJECTED_TREE_INTEGRITY** | Report 2026-09-03: tree integrity FAIL (anche a HEAD uguale al pin → problema di integrità albero, non drift), IC screen pre-registrato fallito (IC mean -0.0322, ICIR -0.2205). Tutti gli altri gate quantitativi passavano (DSR/PSR 0.9991, CPCV median 1.46, bear 2022 Sharpe 1.21) ma il gate IC = condizione necessaria fallita → nessuna promozione. `LaneBSignalAdapter` NON è qualifica. |
| BL-740 FX carry basket (EF-004@02-macro) | ❌ **NO_GO** | 7 coppie G10, carry PIT con lag 2 mesi; walk-forward > 2022-12-31 fallito tail-check separato. |
| BL-741 cross-pillar conditioning | ❌ **EF-004@13-meta-synthesis REJECTED** | VIX-z NEUTRAL; pista conditioning chiusa (verdetto confermato a review round 1). |

### 2.2 Lettura finanziaria aggregata

1. **Nessuna strategia promuovibile oggi** — coerente su ~10 test indipendenti (M31, sweep 5c, walk-forward multi-asset, BL-024, BL-727, BL-740, BL-741, EF-002 in bozza): le famiglie trend/breakout su futures daily sono REJECTED ovunque misurate onestamente; P&L aggregato positivo con pass rate basso = varianza, non edge.
2. **Il blocco è l'edge, non l'infrastruttura**: la catena paper (signal → risk → broker → ledger → reconcile) è operativa al 100% (BL-024: 390 trade, reconcile pulito). L'implementazione PostgreSQL della slice cash aggiunge durable state, idempotency e recovery — pronta per quando ci sarà un candidato qualificato.
3. **BL-727 anomalità tecnica**: IC screen registrato 0.0000 con soglia "= 1.0000" e `tree_integrity_ok=false` a commit coincidenti — il report è internamente coerente col verdetto REJECT ma la diagnostica del manifest (perché l'integrity check è fallito a tree identico) resta aperta e non va bypassata.
4. **EF-002@10-seasonal (turn-of-month SPY)**: solo bozza per review — dati non pinned (cache Yahoo non pinnata, aperture raw non pinne, corporate action PIT da fissare), costi proposti (10 bps/lato + $0.50), benchmark comparabile buy&hold frazionato da calendario di sviluppo. Decisone richiesta: procedere con preregistrazione formale SOLO dopo review umana (nessun accesso holdout prima).
5. **Rischio / exposure attuale**: zero — nessuna modalità live/shadow/evaluation/funded abilitata; paper account isolato; API read separata con ruolo SELECT-only.

### 2.3 Prossime azioni consigliate (priorità)

**Tecnico (bloccanti release candidate) — stato post-fix**
1. ~~Fixare il test~~ ✅ **FATTO** (stub RNG deterministico, 5 passed).
2. ~~Ruff/Format~~ ✅ **FATTO** (0 finding, 1035 file formattati).
3. Isolare esplicitamente i test legacy PostgreSQL `localhost:5432` (marker + skip ragionato) e rimuovere credenziali hardcoded dai DSN di test. **Ancora aperto.**
4. Commit a albero pulito come release candidate con evidenze fresh. **Ancora aperto — l'albero è ora verificato e pronto per il commit.**

**Finanziario (decisioni)**
5. Diagnosi formale del manifest BL-726/727 (tree integrity) senza bypass.
6. Review umana bozza EF-002: go/no-go sulla preregistrazione (con pin dei dati prima di qualsiasi run).
7. G5/G6 restano chiusi; qualsiasi nuovo candidato passa da preregistrazione fresca con soglie invariate.

**Vincoli invariati**: live/funded bloccati; niente `--allow-head-mismatch` per qualifiche; niente promozione Lane B/EF-002 nel paper runner senza qualifica; niente migrazioni sul PostgreSQL utente esistente.
