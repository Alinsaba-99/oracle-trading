# G5 crypto DISCOVERY — preregistrazione Sprint 1-bis

| Campo | Valore |
|---|---|
| Sprint | `g5-crypto-discovery-sprint1-bis` |
| Data UTC | 2026-12-01 |
| Universo | Binance Vision USD-M, `crypto-perp-v1`, basket liquido con date di listing del pin |
| Finestra DISCOVERY | 2022-01-01 → 2025-06-30 UTC |
| Digest DISCOVERY | `c5e77e8f1cd53489da4bae4cdcbe60d8ccaea8becbc28cc2b54ceefa195a2058` |
| Inizio HOLDOUT sigillato | 2025-07-01 UTC |
| Commitment HOLDOUT | `84347dbdbd4262cbd9671b01fb1ece616da12704fe3dc8e41626a98f0e352e21` |

Replication corretta dei bug di allineamento funding/orizzonte/H4 dello Sprint 1. I 7 trial
precedenti restano contabilizzati in `n_trials_cumulative` (nessun reset del registro).
Il run richiede esattamente 7 trial alpha preesistenti e aggiunge le 7 varianti base in ordine.

## Ipotesi e parametri congelati

| Ipotesi | Barra | Ribilanciamento | Orizzonte IC | Parametri |
|---|---|---|---|---|
| H1 `funding_carry` | 1h | 8h | 8h | `carry_hours=8` |
| H1 `funding_carry` | 1h | 24h | 24h | `carry_hours=24` |
| H2 `funding_filtered_momentum` | 4h | 1d | 24h | `lookback_hours=168` o `720` |
| H3 `shock_reversal` | 1h | 4h | 4h | `shock_sigma=3`, `volume_mult=5`, `hold_hours=6` |
| H4 `regime_ensemble` | 4h | 1d | 24h | `calm_carry=0.7` o `0.8`, soglia percentilica `0.7` |
| H5 `bounded_ga` | 1h | 8h | 8h | Solo se almeno una variante H1–H4 supera Stage 1 |

H1 cerca carry sul lato meno affollato del funding. H2 filtra il momentum per evitare
finanziamento estremo. H3 cerca il rimbalzo dopo shock di prezzo e volume. H4 favorisce il carry
nei regimi calmi e il momentum negli shock. H5 combina carry, momentum e reversal con quattro
geni, popolazione 5, quattro generazioni, seed `20261201` e massimo 25 valutazioni più il
best-of-search. La fitness è lo Sharpe netto a costi 2×. In assenza di segnale base si registra
`SKIPPED_NO_BASE_SIGNAL`.

## Misure e soglie congelate

- Stage 1 valuta il rank IC su finestre non sovrapposte usando il rendimento prezzo al netto del
  funding long delle sole barre future. Richiede IC medio > 0, ICIR con haircut del 30% > 0,05
  e t da block bootstrap > 2,5. L’IC prezzo è diagnostico.
- Il portafoglio mira al 15% di volatilità annua con cap lordo 2× e cap netto 1×. I costi per
  unità scambiata sono 4,5 bps di fee + 1,5 bps di slippage al base, 9 + 3 bps nello stress.
  Entrambi applicano gli stessi tassi di funding effettivi.
- La valutazione richiede Sharpe netto ≥ 0,50, drawdown massimo < 15% e Sharpe annuale positivo
  in almeno tre anni. A costi 2× richiede Sharpe ≥ 0,25 e rendimento totale > 0.
- DSR ≥ 0,95 con il conteggio alpha cumulativo e il budget completo di ricerca, inclusi i trial
  precedenti. PBO < 0,50 con CSCV a 8 split quando ci sono almeno quattro serie ammissibili.
- Per le varianti respinte allo Stage 1, le simulazioni a 1× e 2× sono diagnostiche. Il verdetto
  resta `REJECTED_IC`, DSR e PBO restano `null` e quelle serie non sono ammissibili per H5 o PBO.
- Le statistiche non misurate sono `null`. Il pin sigillato viene usato esclusivamente come
  commitment. Un’eventuale apertura richiede una decisione umana separata e una sola esecuzione.
