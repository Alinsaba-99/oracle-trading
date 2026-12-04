# fx-gold-v1 — integrità ingest, 2026-12-04 UTC

Perimetro: ETL locale e sigillo sul branch `research/g5-profit-engine-v1` (HEAD `425ad8d`).
Nessun download, strategia, backtest, IC screen, Sharpe o PnL sui dati canonici.

## Provenienza e cutoff

- Unici input con OHLCV: `data/lake/curated/<SYMBOL>_1h.parquet` per i 13 simboli prefissati.
  Nessun `*_1d.parquet` o `*_1m.parquet` aperto. Coverage `1h` e tag a livello di riga
  concordano: `dukascopy` nativo e/o `resample:1m` preesistente. Per ogni mese con tag
  `resample:1m`, coverage e lineage `1m` indicano **solo Dukascopy**; nessun Yahoo.
- Schema sorgente: `timestamp` Parquet `datetime[μs]` senza timezone (UTC per convenzione del lake),
  `open`, `high`, `low`, `close`, `volume` Float64; `symbol`, `source`, `timeframe` stringhe
  (`timeframe` vuoto nei file curati, suffisso e coverage `1h`). Output: `ts` UTC-aware `datetime[μs, UTC]`,
  `symbol` e i cinque valori OHLCV originali. Timestamp dei parquet = apertura oraria.
- Limiti UTC: DISCOVERY `[2004-01-01 00:00, 2024-01-01 00:00)`;
  Holdout `[2024-01-01 00:00, 2026-08-31 23:00]` (ultimo open incluso).
- Il partitore seleziona per timestamp, poi applica una pulizia comune e deterministica:
  ordina, deduplica copie identiche su timestamp+OHLCV, rifiuta duplicati discordanti.
  Rimuove solo artefatti `resample:1m` che sono al contempo piatti (O=H=L=C) e a volume
  zero nella chiusura settimanale da venerdì 17:00 a domenica 17:00 `America/New_York`
  (DST inclusa). Nessun riempimento, winsorization, clipping o filtro shock.
- Holdout: elaborazione OHLCV confinata alla scrittura/deduplica/pulizia ETL; nessun uso
  di ricerca. I parquet sono scritti con statistiche di colonna disabilitate, hashati come
  byte e resi read-only (`0400`). I metadati vengono dal partitore, senza riaprire i parquet sigillati.

## Copertura sulle due partizioni

Timestamp UTC (precisione oraria). `Pulizia D/H` = duplicati + artefatti weekend rimossi in
ciascuna partizione. `Fuori finestra` = righe escluse per timestamp prima/dopo, non pulizia.
`Gap D/H` conta i buchi *interni* >72 ore attese mancanti fra due open consecutivi, escluso
il weekend NY (stessa convenzione sopra); nessun calendario ferie specifico per asset.

| Simbolo | earliest_discovery | latest_discovery | rows_discovery | earliest_holdout | latest_holdout | rows_holdout | Pulizia D/H | Fuori finestra prima/dopo | Gap D/H >72h |
|---|---|---|---:|---|---|---:|---:|---:|---:|
| EURUSD | 2004-01-01 00:00 | 2023-12-29 21:00 | 124863 | 2024-01-01 22:00 | 2026-08-31 23:00 | 16489 | 0/0 | 4148/0 | 0/1 |
| GBPUSD | 2004-01-01 03:00 | 2023-12-29 21:00 | 124857 | 2024-01-01 22:00 | 2026-08-31 23:00 | 16607 | 0/0 | 4149/0 | 0/0 |
| USDJPY | 2004-01-01 01:00 | 2023-12-29 21:00 | 124863 | 2024-01-01 22:00 | 2026-08-31 23:00 | 16607 | 0/0 | 4144/0 | 0/0 |
| AUDUSD | 2004-01-01 00:00 | 2023-12-29 21:00 | 123981 | 2024-01-01 22:00 | 2026-08-31 23:00 | 16606 | 0/0 | 2573/0 | 0/0 |
| USDCAD | 2004-01-01 00:00 | 2023-12-29 21:00 | 124823 | 2024-01-01 22:00 | 2026-08-31 23:00 | 16605 | 0/0 | 2583/0 | 0/0 |
| USDCHF | 2004-01-01 00:00 | 2023-12-29 21:00 | 124853 | 2024-01-01 22:00 | 2026-08-31 23:00 | 16607 | 0/0 | 4120/0 | 0/0 |
| NZDUSD | 2004-01-01 00:00 | 2023-12-29 21:00 | 124811 | 2024-01-01 22:00 | 2026-08-31 23:00 | 16604 | 0/0 | 2576/0 | 0/0 |
| EURJPY | 2004-01-01 00:00 | 2023-12-29 21:00 | 124843 | 2024-01-01 22:00 | 2026-08-31 23:00 | 16607 | 0/0 | 0/0 | 0/0 |
| GBPJPY | 2004-01-01 00:00 | 2023-12-29 21:00 | 124863 | 2024-01-01 22:00 | 2026-08-31 23:00 | 16607 | 0/0 | 0/0 | 0/0 |
| EURGBP | 2004-01-01 00:00 | 2023-12-29 21:00 | 124864 | 2024-01-01 22:00 | 2026-08-31 23:00 | 16607 | 0/0 | 0/0 | 0/0 |
| AUDJPY | 2004-01-01 00:00 | 2023-12-29 21:00 | 124923 | 2024-01-01 22:00 | 2026-08-31 23:00 | 16606 | 0/0 | 0/0 | 0/0 |
| XAUUSD | 2004-01-01 00:00 | 2023-12-29 21:00 | 120679 | 2024-01-01 23:00 | 2026-08-31 23:00 | 15772 | 0/0 | 3923/0 | 0/0 |
| XAGUSD | 2004-01-01 14:00 | 2023-12-29 21:00 | 119965 | 2024-01-01 23:00 | 2026-07-27 23:00 | 15197 | 0/0 | 3329/0 | 0/0 |

Totale: **1.613.188** righe DISCOVERY e **213.521** righe Holdout (13 file ciascuna).
Tutti i simboli sono presenti. Nessun duplicato né artefatto weekend rimosso;
31.545 righe sono antecedenti al 2004, nessuna è oltre il termine Holdout.

### Interruzioni e limiti

- EURUSD Holdout: `2024-12-01 23:00` → `2024-12-08 22:00`: 118 h mancanti.
- **XAGUSD** termina a `2026-07-27 23:00 UTC` nel lake `1h`; 840h di coda di calendario prima del cutoff incluso. Non si inferisce un delisting e non si ricostruiscono barre.
- Il primo open DISCOVERY è un limite di copertura osservato, non la data ufficiale di listing.
- Confronto OHLCV esatto con la sorgente **solo DISCOVERY**: USDCHF 2015-01-15
  (24 barre), GBPUSD 2016-10-07 (21 barre) ed EURUSD marzo 2020 (531 barre) sono invariati.

### Coverage del lake prima dei cutoff

`resample:1m` è un tag di derivazione locale già presente sul `1h`, non una sorgente aggiuntiva.

| Simbolo | earliest UTC | latest UTC | Rows | Sources |
|---|---|---|---:|---|
| EURUSD | 2003-05-04 21:00 | 2026-08-31 23:00 | 145500 | dukascopy, resample:1m |
| GBPUSD | 2003-05-04 21:00 | 2026-08-31 23:00 | 145613 | dukascopy, resample:1m |
| USDJPY | 2003-05-04 21:00 | 2026-08-31 23:00 | 145614 | dukascopy, resample:1m |
| AUDUSD | 2003-08-03 21:00 | 2026-08-31 23:00 | 143160 | dukascopy, resample:1m |
| USDCAD | 2003-08-03 21:00 | 2026-08-31 23:00 | 144011 | dukascopy, resample:1m |
| USDCHF | 2003-05-04 21:00 | 2026-08-31 23:00 | 145580 | dukascopy, resample:1m |
| NZDUSD | 2003-08-03 21:00 | 2026-08-31 23:00 | 143991 | dukascopy, resample:1m |
| EURJPY | 2004-01-01 00:00 | 2026-08-31 23:00 | 141450 | dukascopy, resample:1m |
| GBPJPY | 2004-01-01 00:00 | 2026-08-31 23:00 | 141470 | dukascopy, resample:1m |
| EURGBP | 2004-01-01 00:00 | 2026-08-31 23:00 | 141471 | dukascopy, resample:1m |
| AUDJPY | 2004-01-01 00:00 | 2026-08-31 23:00 | 141529 | dukascopy |
| XAUUSD | 2003-05-05 00:00 | 2026-08-31 23:00 | 140374 | dukascopy, resample:1m |
| XAGUSD | 2003-05-04 23:00 | 2026-07-27 23:00 | 138491 | resample:1m |

## Pin e loader

| Partizione | Digest aggregato SHA-256 | SHA-256 del file pin |
|---|---|---|
| [DISCOVERY](../../research/pins/fx-gold-v1.pin.json) | `941dbf63c8c364241ba2d36dc7af3b96baa5e2ff15037b428432347ffbc55350` | `6353d897855eb3f54349103357a7b69853387f90fd652b773fe0b52664e28b86` |
| [Holdout](../../research/pins/fx-gold-v1-holdout.pin.json) | `b9cc108140c08a16e5046076d20c59156a94e29f6f61c05916599174090c3713` | `51ce5cbea87f388c6bc54f4ac63def6d0026f11e1e286ae67a807bd2d795e253` |

Digest = SHA-256 della lista `files` (ordinata per `path`) serializzata JSON UTF-8 con chiavi
ordinate e separatori compatti `(",", ":")`. Il pin Holdout lega il file pin DISCOVERY tramite
`discovery_pin_sha256`; il pin DISCOVERY non dipende da quello Holdout. I parquet sotto
`data/fx_gold_v1` sono ignorati da Git. Per avviare l’ETL locale, da questa repo:

```sh
.venv/bin/python -c 'from analytics.research.fx_dataset_v1 import build_fx_dataset; build_fx_dataset()'
```

Richiede destinazioni nuove; non sovrascrive un sigillo esistente.

`load_fx_discovery()` verifica il manifesto e tutti e 13 gli SHA-256 prima del primo decode,
anche se si richiede un sottoinsieme. Accetta solo i path canonici, rifiuta path sealed,
symlink e hardlink, senza aprire directory o pin Holdout. Decodifica solo i timestamp
per controllare il cutoff prima di decodificare qualsiasi OHLCV. Per fissare anche i byte
del manifesto, passare il valore sopra come `expected_pin_sha256`.

- Nel loader `ts` è la **chiusura/istante di disponibilità**; `bucket_start` è l’apertura UTC.
  Le finestre 4h si chiudono alle 00/04/08/12/16/20 UTC; quelle 1d alle **00:00 UTC** (non NY close).
  Nessuna finestra con close al cutoff o oltre è esposta. `as_of` vede solo bucket già chiusi.
- `source_hours` indica quante ore esistono nella finestra: si aggregano soltanto quelle
  osservate, anche per bucket parziali o fine settimana; nessuna barra per un bucket vuoto.
  `listed_at(t)` parte dalla prima chiusura 1h osservata, anche a volume zero;
  `active_at(t)` richiede volume positivo nella barra che si chiude a `t` e non implica
  eseguibilità. Nessuna imputazione delle ore mancanti.

## Profili prop validati

| Profilo | Conto USD | Fee USD | Target P1/P2 | Giorni per fase | Split | Payout minimo USD |
|---|---:|---:|---|---|---:|---:|
| `the5ers_high_stakes_5k` | 5000 | 39 | 8%/5% | 3 profittevoli, ≥0,5% del saldo iniziale | 80% | 150 |
| `the5ers_high_stakes_25k` | 25000 | 165 | 8%/5% | 3 profittevoli, ≥0,5% del saldo iniziale | 80% | 150 |
| `the5ers_high_stakes_100k` | 100000 | 495 | 8%/5% | 3 profittevoli, ≥0,5% del saldo iniziale | 80% | 150 |
| `ftmo_2step_swing_10k` | 10000 | 170 | 10%/5% | 4 di trading, qualsiasi size | 80% | 0 |
| `ftmo_2step_swing_100k` | 100000 | 590 | 10%/5% | 4 di trading, qualsiasi size | 80% | 0 |

- Tutti: daily DD 5%, max DD statico 10%, nessun minimo del 5% sul nozionale di un trade,
  consistency cap `null`. The5ers: refund al primo payout. FTMO Swing: overnight e weekend
  ammessi; fee equivalenti nominali a ~€155 / ~€540, refund assunto e payout minimo zero
  solo come placeholder del profilo (non termini verificati).
- Baseline commerciali configurabili da verificare sul contratto prima del live.
  I nuovi attributi sono descrittivi: Prop Guard V1 resta HyroTrader-only e non implementa
  il conteggio dei giorni o le regole di holding FX. Gli attributi opzionali non specificati
  non cambiano la serializzazione dei cinque profili HyroTrader, che restano invariati.

## Quality gate offline

`ops/evidence_offline.sh` eseguito con rete isolata, ambiente sanificato e registro
sostituito da uno scratch. Le directory dei dataset canonici FX e crypto erano
mascherate durante i test, così i test di simulazione già esistenti sono rimasti
su fixture, non sui dataset canonici o sul soak live.

| Verifica | Comando (dalla radice del repo) | Esito |
|---|---|---|
| Unit mirati FX, v3/PIT, Prop Guard ed evaluator | `bash -p ops/evidence_offline.sh "$scratch" .venv/bin/pytest -q tests/unit/{test_fx_dataset_v1,test_crypto_dataset_v3,test_crypto_dataset_causality,test_crypto_pit_simulation,test_crypto_slow_families,test_research_loop,test_prop_guard,test_prop_evaluator}.py` | Exit 0: 143 passed in 10,17 s (22 nuovi casi FX) |
| Suite offline | `bash -p ops/evidence_offline.sh "$scratch" .venv/bin/pytest -q -m 'not integration and not slow'` (timeout esterno 720 s) | Exit 0: 3.734 passed, 80 deselected, 50 warnings in 207,58 s |
| Type check CI | `.venv/bin/mypy --cache-dir "$scratch/mypy" --strict core/ application/ execution/ policy/ intel_bridge/ desk_analysts/` | Exit 0: 117 file, nessun errore |
| Type check FX/research/prop | `.venv/bin/mypy --cache-dir "$scratch/mypy" --strict analytics/research/{fx_dataset_v1.py,crypto_dataset.py,crypto_dataset_v3.py,crypto_families.py,loop.py} analytics/qualification/{dsr.py,prop_cli.py,prop_evaluator.py,prop_guard.py,prop_profiles.py,prop_report.py} tests/unit/{test_fx_dataset_v1.py,test_crypto_dataset_v3.py,test_crypto_pit_simulation.py,test_prop_guard.py,test_prop_evaluator.py}` | Exit 0: 16 file, nessun errore |
| Lint | `.venv/bin/ruff check --no-cache .` | Exit 0 |
| Formato dei file Python modificati/nuovi | `.venv/bin/ruff format --no-cache --check analytics/research/fx_dataset_v1.py analytics/qualification/{prop_profiles,prop_cli}.py tests/unit/{test_fx_dataset_v1,test_prop_guard}.py` | Exit 0: 5 file |
| Gitleaks | `gitleaks git --redact --config .gitleaks.toml --log-opts=--all`; `gitleaks dir --redact --config .gitleaks.toml "$scratch/tree"` (copia dei soli file modificati e untracked) | Exit 0: nessun leak; 343 commit scansionati |

- Verifica indipendente: 26 hash dei file su disco, entrambi i digest aggregati e
  `discovery_pin_sha256` coincidono con i pin; la Holdout è stata riletta solo come
  byte opachi per il controllo SHA-256. Il loader reale funziona con directory **e** pin
  Holdout mascherati: `holdout_files_opened = 0`, `sealed_rows_seen = 0` in `1h`, `4h` e `1d`.
- Registro `experiments/research_registry.db` (SQLite `mode=ro&immutable=1`): **47 trial alpha**
  prima e dopo; SHA-256 invariato `dd9ba94472583bc25d6358a5ee2a8d5fb3768534ec9500064a3ee94186b7e849`.
- `git check-ignore -v` conferma `.gitignore` per tutti i 26 parquet. `git diff --check` passa;
  pin/report crypto e `analytics/research/loop.py` invariati, nessun accesso ai servizi live.
  Nessun file staged: i nuovi file di codice/configurazione/evidenza rimangono untracked.
