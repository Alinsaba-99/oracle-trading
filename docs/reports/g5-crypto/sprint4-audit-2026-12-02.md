# G5 Crypto Sprint 4 - audit DISCOVERY

Branch: `research/g5-profit-engine-v1`  
Preregit commit: `82e4f5c51f6a3d1dcb4e7f21ca6a6d46fa7f185e`  
Parent Sprint 3: `ba9294938b80370a54f12c71c68a39633540324d`  
Verdetto: `REJECTED`; nessuna validazione Holdout autorizzata o eseguita.

## Dataset e confini

`crypto-perp-v3`, 60 contratti curati, da `2020-10-01T00:00:00Z` a `2025-06-30T23:00:00Z`: 2.135.623 barre 1h, 273.781 settlement e 120 partizioni parquet discovery. Digest: `ba88bc245d4ef1ae817200479f4180a15d0a57a4436b0128de79e81ef635ebb8`. `HOLDOUT_START=2025-07-01` esclusivo; 0 righe sigillate viste, nessun file holdout v3 e nessun commitment holdout v2 usato dal run. Il pin v2 e' stato letto solo nei suoi metadati locali per l'identita' del basket e il digest esterno; il suo Holdout non e' stato aperto.

Funding: 944 archivi mensili assenti sono elencati nel pin. `ICPUSDT` ha 49 archivi mensili kline ma solo 48 funding; funding e' assente `2021-10` e resta sconosciuto fino al primo settlement osservato in `2022-09`. Il mask richiede l'intera cadenza di settlement nota, blocca l'eleggibilita' del segnale nel gap e rende non osservato il P&L di una posizione che attraversa funding non osservato. I 23 settlement pre-bar non mappabili sono conteggiati, senza imputazione.

### Survivorship extra

Il probe post-cutoff ha interrogato esclusivamente chiavi/listing metadata del bucket Binance Vision, mai contenuti market data. La verifica indipendente degli avvisi ufficiali chiarisce i casi prima ambigui. `CVCUSDT` e' una nuova generazione dello stesso ticker, rilanciata il 16 maggio 2025 dopo il delisting della generazione precedente nel novembre 2022; era attiva al confine Holdout, ma resta fuori dai rendimenti valutati. `FLMUSDT` e' confermato attivo al cutoff da una notifica Binance sul funding del 25 aprile 2025, e fu delistato il 21 novembre 2025. `TOMOUSDT` fini' il 14 novembre 2023: `VICUSDT` e' un successore distinto, non un mapping automatico. Anche `LUNA2USDT` e `1000LUNCUSDT` sono distinti dall'originale `LUNAUSDT`. Le chiavi kline post-cutoff `SCUSDT`, `DGBUSDT` e `BLZUSDT` sono ghost/archive keys in conflitto con delisting ufficiali precedenti; non provano contratti attivi. Tutti i probe post-cutoff si limitano a chiavi metadata, mai contenuti di mercato. Nessuna informazione di survivorship post-cutoff entra in eleggibilita', segnali o rendimenti discovery. L'Holdout v2 e' immutato.

| Simbolo | Stato al cutoff | Evidenza/data UTC |
|---|---|---|
| LUNAUSDT | Delistato prima | Binance Futures 2022-05-12 15:30 |
| SRMUSDT | Delistato prima | Binance Futures 2022-11-15 04:30 |
| SCUSDT | Delistato prima; chiavi Vision successive non attestano listing | 2022-06-17 09:00 UTC, mirror contemporaneo BingX |
| TOMOUSDT | Delistato prima; VICUSDT e' il successore distinto | Settlement 2023-11-14 09:00 UTC |
| CVCUSDT | Nuova generazione rilanciata, attiva al confine Holdout | Delisting precedente 2022-11-29; rilancio 2025-05-16 08:30 UTC |
| BTSUSDT | Delistato prima | Binance Futures 2022-08-18 09:00 |
| HNTUSDT | Delistato prima | Binance Futures 2023-03-20 09:00 |
| DGBUSDT | Delistato prima | Binance Futures 2024-04-01 09:00 |
| FLMUSDT | Attivo al cutoff, delistato dopo | Contratto confermato Binance 2025-04-25; delisting 2025-11-21 09:00 UTC |
| BLZUSDT | Delistato prima; chiavi Vision successive non attestano listing | Futures 2024-12-23 09:00 UTC |

## Prereg, trial e gate

Spec committata prima del run. Le 6 varianti standalone hanno aggiunto i trial 30-35 al registro append-only: `prior_alpha_trials=29`, `n_trials_cumulative=35`. Soglie Sprint 3 invariate: IC block bootstrap 1.000 / seed 42, t > 2,5, Sharpe base >= 0,50, Sharpe 2x >= 0,25, MaxDD < 15%, 3 anni positivi, DSR >= 0,95, PBO < 0,50, CSCV minimo 4. Guardia zombie attiva; nessun trial GA. L'ensemble condizionale non e' stato eseguito perche' nessuna variante di entrambe le famiglie supera il gauntlet necessario.

`ic_windows=242` per ogni riga. Le colonne annuali sono Sharpe netto base; 2025 e' H1.

| Hypothesis | ic_windows | linear IC | linear t | rank IC | gross Sharpe | net 1x | net 2x | drag bps/anno | MaxDD | corr BTC | DSR | PBO | 2021 | 2022 | 2023 | 2024 | 2025 H1 | zombie LUNA / SRM | verdict |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| S4-M1 | 242 | 0.0375 | 2.348 | -0.0011 | 1.646 | 1.378 | 1.109 | 363.6 | -0.2003 | 0.0313 | - | - | 3.636 | -0.071 | 2.068 | 0.727 | -0.571 | 1 / 0 | REJECTED_IC |
| S4-M2 | 242 | 0.0366 | 2.487 | -0.0029 | 1.542 | 1.313 | 1.083 | 311.4 | -0.1952 | 0.0280 | - | - | 3.422 | -0.598 | 1.851 | 0.849 | 0.122 | 1 / 0 | REJECTED_IC |
| S4-M3 | 242 | 0.0377 | 2.450 | -0.0009 | 1.207 | 0.992 | 0.778 | 292.1 | -0.2308 | 0.0342 | - | - | 3.340 | -0.624 | 1.920 | 0.519 | 0.460 | 1 / 0 | REJECTED_IC |
| S4-B1 | 242 | 0.0402 | 3.299 | 0.0339 | 2.433 | 1.873 | 1.314 | 748.4 | -0.1680 | 0.0373 | 1.0000 | - | 3.967 | 1.316 | 0.775 | 1.164 | 2.417 | 1 / 0 | REJECTED_DRAWDOWN |
| S4-B2 | 242 | 0.0402 | 3.299 | 0.0339 | 2.367 | 1.838 | 1.309 | 709.3 | -0.1618 | 0.0489 | 1.0000 | - | 3.900 | 1.430 | 0.592 | 1.038 | 2.695 | 1 / 0 | REJECTED_DRAWDOWN |
| S4-B3 | 242 | 0.0401 | 2.981 | 0.0404 | 2.537 | 1.931 | 1.326 | 805.3 | -0.1729 | 0.0536 | 1.0000 | - | 4.376 | 1.440 | 0.648 | 0.876 | 2.872 | 1 / 0 | REJECTED_DRAWDOWN |

La variante piu' debole IC ha tre `linear_ic_tstat` sotto 2,5; nessuna delle tre momentum entra in Stage 2. I tre breakout superano Stage 1, ma il drawdown viola il limite 15%; nessuno arriva alla misura PBO. Perciò `standalone_stage2_count=3`, `PBO=null`, ensemble `SKIPPED_INSUFFICIENT_LEGS`, verdetto sprint `REJECTED`. La banda S4-B2/B3 comprime il turnover rispetto a B1, ma MaxDD resta non conforme.

### Zombie Guard

| Hypothesis | Simbolo | Barre protette | Liquidazioni maggio/novembre | Notional forzato | Costo base | Costo 2x |
|---|---|---:|---:|---:|---:|---:|
| S4-M1 | LUNAUSDT | 3 | 1 | 0.050008 | 8 bps/lato; NAV 0.00004001 | 16 bps/lato; NAV 0.00008001 |
| S4-M2 | LUNAUSDT | 3 | 1 | 0.045118 | 8 bps/lato; NAV 0.00003609 | 16 bps/lato; NAV 0.00007219 |
| S4-M3 | LUNAUSDT | 3 | 1 | 0.046901 | 8 bps/lato; NAV 0.00003752 | 16 bps/lato; NAV 0.00007504 |
| S4-B1 | LUNAUSDT | 3 | 1 | 0.017600 | 8 bps/lato; NAV 0.00001408 | 16 bps/lato; NAV 0.00002816 |
| S4-B2 | LUNAUSDT | 3 | 1 | 0.017730 | 8 bps/lato; NAV 0.00001418 | 16 bps/lato; NAV 0.00002837 |
| S4-B3 | LUNAUSDT | 3 | 1 | 0.017952 | 8 bps/lato; NAV 0.00001436 | 16 bps/lato; NAV 0.00002872 |
| Tutte e 6 | SRMUSDT | 94 | 0 | 0.000000 | Nessuna posizione da liquidare; guardia osservata e attiva | Nessuna posizione da liquidare |

Prime barre guardate: LUNAUSDT `2022-05-12 16:00Z`, SRMUSDT `2022-11-15 08:00Z`; liquidazione su barra successiva consentita dalla causalita' della guardia.

## Quality gate

| Gate | Comando | Esito |
|---|---|---|
| Unit mirati v3/PIT | `pytest -q tests/unit/test_crypto_dataset_v3.py tests/unit/test_crypto_dataset_causality.py tests/unit/test_crypto_pit_simulation.py tests/unit/test_crypto_slow_families.py tests/unit/test_research_loop.py` | PASS, 75 passed |
| Offline CI suite | `bash -p ops/evidence_offline.sh "$scratch" .venv/bin/pytest -q -m 'not integration and not slow'` | PASS, 3666 passed, 80 deselected |
| mypy sorgenti nuove/toccate | `mypy --strict analytics/research/crypto_dataset.py analytics/research/crypto_dataset_v3.py analytics/research/crypto_families.py analytics/research/loop.py tests/unit/test_crypto_dataset_v3.py` | PASS, 5 files |
| mypy CI configurato | `mypy --strict core/ application/ execution/ policy/ alerting/` | PASS, 108 files |
| Ruff mirato | `ruff check analytics/research/{crypto_dataset_v3,loop,crypto_families,crypto_dataset}.py tests/unit/test_crypto_dataset_v3.py` | PASS |
| Gitleaks | `gitleaks git --redact --config .gitleaks.toml --log-opts=--all` | PASS, 335 commit, nessun leak |
| Tree e artefatti protetti | `git status --short --branch; git diff --check` | Branch corretto; report audit, report runner e 7 manifest Sprint 4 non committati; v2, Sprint 3 e report precedenti invariati |

La prima suite offline completo' la verifica alla scadenza del comando a 120s (exit 124, non pass). Il rerun con 360s ha completato con successo: 3666/3666 test applicabili. Il soak Docker/NATS/QuestDB/Postgres non e' stato controllato, riavviato o modificato. La qualificazione termina alla sola DISCOVERY; ogni eventuale azione Holdout richiede nuova conferma esplicita.
