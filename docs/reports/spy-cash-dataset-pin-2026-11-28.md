# Pin dataset CASH SPY — BL-PIN-SPY-2026-11-28

**Scope**: creazione dei pin dati richiesti da qualunque preregistrazione CASH-lane (EF-002 turn-of-month e successori). Nessun run di strategia; nessun accesso holdout; soglie e gate invariati.

## Artifacts pinnati (schema `oracle-dataset-pin-v1`)

| Pin | File | Contenuto | Uso lecito |
|---|---|---|---|
| `SPY_1d_cash_raw` | `data/pinned/SPY_1d_cash_raw.parquet` | 8.516 barre daily **grezze** (auto_adjust=False), 1993-01-29 → 2026-11-27, con `adj_close` | **Riferimento fill simulato** (opening print) e prezzi di valutazione coerenti con le quote |
| `SPY_corporate_actions` | `data/pinned/SPY_corporate_actions.parquet` | 136 azioni societarie (136 dividendi cash, 0 split), con ex-date | **NAV PIT**: dividendi su azioni detenute, disponibilità cassa modellata all'ex-date (limite: payment date non disponibile da yfinance, non inventata) |
| `SPY_1d_curated_adj` | `data/pinned/SPY_1d_curated_adj.parquet` | byte-pin della serie curated esistente (auto_adjust=True), 6.718 righe | **Solo diagnostico** (total-return reference); MAI prezzo d'ordine o input di sizing |

## Verifica di coerenza incrociata (fail-closed)

Lo script `scripts/pin_spy_cash_datasets.py` valida, in modo bloccante:

- raw: timestamp sorted/univoci, zero null, prezzi > 0, volume ≥ 0, geometria OHLC
- **cross-check aggiustamenti ↔ azioni societarie**: ogni cambiamento del ratio `close/adj_close` (soglia relativa 1e-4, sopra il rumore float di Yahoo ~2e-6) deve coincidere con un ex-dividendo registrato → risultato: **136 cambi = 136 dividendi, corrispondenza esatta**

`--verify` ricontrolla gli sha256 dei tre pin senza rete: `PASS` su tutti.

## Limitazioni registrate (oneste, nel provenance)

1. Le barre daily grezze Yahoo sono OHLC di sessione consolidate: **l'opening print non è un fill garantito** — resta una convenzione di simulazione da dichiarare in prereg.
2. **Nessun calendario operativo ARCX vintage è pinnato**: la lista sessioni storiche = barre presenti. Il calendario pubblicato consultato 5 minuti prima dell'apertura è requisito del runner operativo della futura preregistrazione, non di un dataset.
3. Volume raw (semantica Yahoo).

## Regola di consumo

`Do not refresh in place`: un nuovo vintage richiede un nuovo pin (nuovo `pinned_by`) e la ri-approvazione di ogni preregistrazione che referenzi il pin vecchio.

## Test

`tests/unit/test_pin_spy_cash_datasets.py` — 12 test sui validatori sintetici (sorted/univocità, null, geometria OHLC, volume negativo, prezzo nullo, cambi allineati agli ex-dividendo, rumore float sotto soglia ignorato, dividendi senza cambio ratio → fail). Ruff, format e mypy strict puliti.
