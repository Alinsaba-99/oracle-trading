# Crypto-perp-v3 Holdout — ingest e integrità (2026-12-03 UTC)

**Finestra:** `2025-07-01T00:00:00Z` → `2026-11-30T23:00:00Z`, inclusi (17 mesi UTC completi). **Sorgente:** Binance Vision USD-M Futures, archivi mensili `klines/1h` e `fundingRate`. Controllate le 2.040 combinazioni previste: 1.637 ZIP coincidono con il rispettivo SHA-256 `.CHECKSUM` di Binance, 403 risposte HTTP 404 (136 klines e 267 funding), nessun errore di scaricamento o checksum. Nessun mese senza archivio funding per i simboli con trading in quel mese.

## Commitment e immutabilità

- [Pin Holdout](../../research/pins/crypto-perp-v3-holdout.pin.json): digest aggregato SHA-256 `d50bcafedae72e9595de4e0fb345f1f16941f57971ef76074e0e9ca43e44bf15`. È il digest della lista canonica delle entry ordinate per percorso, nello stesso formato del pin v3. Tutti gli **86 parquet** (43 per serie) si trovano in `data/crypto_perp_v3/holdout/`, ignorata da Git. La ricostruzione dagli stessi ZIP ha prodotto gli stessi 86 hash.
- DISCOVERY: digest aggregato invariato `ba88bc245d4ef1ae817200479f4180a15d0a57a4436b0128de79e81ef635ebb8`; tutti i **120 SHA-256** individuali coincidono prima e dopo. Il file pin DISCOVERY è rimasto identico: `9429cf5ec062d3649731295de71a9b59c1e1d0d42b31c8f41b3cba3f4449006c`.
- Registro SQLite canonico, verificato in sola lettura: **47 trial alpha**, SHA-256 invariato `dd9ba94472583bc25d6358a5ee2a8d5fb3768534ec9500064a3ee94186b7e849`, WAL a zero byte.

## Copertura: stessi 60 ticker di DISCOVERY

| Stato | Simboli | Evidenza |
| --- | ---: | --- |
| `active_full` | 42 | Ognuno ha tutte le 12.432 aperture orarie con volume positivo sia in valuta base sia in valuta di quotazione. |
| `delisted_in_holdout` | 1 | **FLMUSDT**: ultima barra con scambi `2025-11-21T08:00:00Z` (apertura UTC); la coda dell’archivio contiene solo barre senza scambi. |
| `inactive_before_holdout` | 17 | Ultima attività in DISCOVERY e nessuna barra con scambi nella finestra. Tra questi: EOSUSDT, OMGUSDT, FTMUSDT e MATICUSDT. L’elenco completo e l’evidenza per ticker sono nel pin. |

Si usano i parser, gli schemi e il writer parquet di v3. Non si uniscono ticker migrati, non si generano file vuoti, non si imputano dati. Sono escluse **120.879** barre sorgente senza scambi: code dopo l’ultima attività o serie interamente prive di trading. Non sono inclusi i **3.108** record funding pubblicati sotto EOSUSDT e MATICUSDT senza klines negoziate nella finestra; sono rendicontati nel pin e non valgono come prova di attività. Le date di copertura sono osservazioni d’archivio, non orari ufficiali di delisting.

## Controlli sui parquet finali

| Serie | Righe | Minimo UTC | Massimo UTC | Duplicati `(symbol, ts)` |
| --- | ---: | --- | --- | ---: |
| Klines 1h | 525.585 | `2025-07-01T00:00:00Z` | `2026-11-30T23:00:00Z` | 0 |
| Funding | 72.619 | `2025-07-01T00:00:00.007Z` | `2026-11-30T20:00:00Z` | 0 |

- **Range:** zero righe fuori intervallo in entrambe le serie; timestamp funding originali al millisecondo. Una rilettura indipendente con PyArrow ha verificato SHA-256, schemi, compressione Zstd, conteggi, univocità e limiti temporali.
- **Funding 4h-PIT:** **72.619/72.619** settlement mappati, 0 pre-bar o fuori griglia. Si usa il bucket UTC `[T, T+4h)`, disponibile alla sua chiusura. La cadenza pubblicata lascia funding non osservato in **6 su 131.396** bucket completi per contratto: CVCUSDT (`2026-01-04T12:00Z`), LUNA2USDT (`2026-01-05T04:00Z`) e AXSUSDT, CVCUSDT, LUNA2USDT, TIAUSDT (`2026-06-24T04:00Z`). Nessun settlement imputato.

Solo ETL e integrità: nessuna simulazione, backtest o metrica di strategia; nessun intervento sui servizi live.
