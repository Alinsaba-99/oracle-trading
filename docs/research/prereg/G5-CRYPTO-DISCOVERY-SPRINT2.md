# G5 Crypto — preregistrazione DISCOVERY Sprint 2

| Campo | Valore |
|---|---|
| Sprint | `g5-crypto-discovery-sprint2` |
| Codice congelato | `9fa8433aa3fb554fcb07e6c203bd6829455b3647` |
| Universo | `crypto-perp-v1`: 16 perpetui Binance USD-M, basket liquido con date di listing, non privo di survivorship bias |
| Finestra | 2022-01-01 → 2025-06-30 UTC, solo DISCOVERY |
| Digest DISCOVERY | `c5e77e8f1cd53489da4bae4cdcbe60d8ccaea8becbc28cc2b54ceefa195a2058` |
| Inizio Holdout | 2025-07-01 UTC; nessun file aperto |
| Commitment Holdout | `84347dbdbd4262cbd9671b01fb1ece616da12704fe3dc8e41626a98f0e352e21` |
| Registro | `experiments/research_registry.db`, 14 trial alpha preesistenti, nessun reset |

## Varianti e ordine

Tutte su barre da 4h, ribilanciamento ogni 24h, volatilità di segnale su 720h.
Il veto per momentum e breakout usa i percentili 0,9/0,1 del funding pagato
nelle ultime 24h. Il carry non usa veto. I target sono centrati a netto zero
sui simboli eleggibili, poi normalizzati a lordo unitario. La banda è per simbolo
sul target non scalato; può lasciare esposizione netta nelle posizioni effettive.

| ID | Famiglia | Finestra (h) | Banda | Fee + slippage 1× (bps) | Fee + slippage 2× (bps) |
|---|---|---:|---:|---:|---:|
| S2-M1 | `funding_filtered_momentum_neutral` | 720 | 0,06 | 4,5 + 1,5 | 9 + 3 |
| S2-M2 | `funding_filtered_momentum_neutral` | 1080 | 0,06 | 4,5 + 1,5 | 9 + 3 |
| S2-C1 | `slow_funding_carry` | 72 | 0,08 | 1,5 + 0,5 | 3 + 1 |
| S2-C2 | `slow_funding_carry` | 168 | 0,08 | 1,5 + 0,5 | 3 + 1 |
| S2-B1 | `vol_breakout_cs` | 336 | 0,06 | 4,5 + 1,5 | 9 + 3 |
| S2-B2 | `vol_breakout_cs` | 720 | 0,06 | 4,5 + 1,5 | 9 + 3 |

Momentum misura la persistenza dei rendimenti relativi, carry i trasferimenti
tra controparti del funding, breakout la posizione relativa nel canale high/low.
Shock reversal è escluso. Nessuna ricerca genetica (`--no-ga`). Per le due
varianti maker si ricalcolano gli stessi scambi anche a 4,5 + 1,5 bps;
non è una misura di fill o di adverse selection. Il funding non viene scalato
tra scenari. I costi sono applicati al notional effettivamente scambiato.

## Screen, simulazione e gauntlet congelati

- Stage 1: `linear_ic` (Pearson cross-sezionale tra target e rendimento forward
  long di prezzo meno funding pagato) a 168h, finestre non sovrapposte. Richiede
  IC medio > 0, ICIR con haircut del 30% > 0,05, t > 2,5 da block bootstrap
  (lunghezza 8 finestre, 1000 repliche, seed 42). Rank IC e IC rank sul solo
  prezzo sono diagnostici. Lo screen non è ricalibrato dopo il run.
- Simulazione: volatilità target annuale 12%; cap lordo 2,0 e netto 0,25.
  La banda precede scaling e cap. La decisione a fine barra entra nella barra
  successiva. Finestre, costi e soglie sono identici in tutti i fold.
- Gauntlet: Sharpe netto 1× ≥ 0,50, a 2× ≥ 0,25 e rendimento totale a 2× > 0;
  drawdown in valore assoluto < 15%; Sharpe positivo in ≥ 3 periodi annuali
  (2025 è H1); DSR ≥ 0,95 con tutti i trial alpha cumulativi (20 o 21); PBO
  < 0,50 con CSCV a 8 split se ≥ 4 varianti Stage 2 sono ammissibili sullo
  stesso grid. Un PBO non misurabile non consente la promozione.
- `rejected_ic_diagnostics: true`: una variante respinta allo Stage 1 può avere
  P&L diagnostico, ma non cambia verdetto, non riceve DSR/PBO e non entra
  nell’ensemble. Il registro accumula comunque ogni tentativo.

## Ensemble condizionale e decisione

`S2-ENS` è un solo trial, solo se ≥ 2 famiglie distinte superano Stage 1 e hanno
entrambe le simulazioni. Tutte le varianti passanti di una famiglia hanno la stessa
quota della famiglia, senza classifica ex post. Le famiglie sono pesate con
l’inverso della volatilità trailing a 30 giorni dei rendimenti netti 1×, con
`.shift(1)` e reset per anno UTC; si resta flat finché tutte le stime sono
misurabili (almeno 10 giorni di barre). Gli stessi pesi valgono a 2×. Gli scambi
per modificare l’allocazione vengono addebitati per sleeve senza assumere netting
o crossing gratuito. Nessuna ottimizzazione ex post e nessun IC proprio del
portafoglio combinato; si applica il gauntlet di performance. Il PBO usa solo
le varianti Stage 2 ammissibili, senza aggiungere l’ensemble alla matrice CSCV.
Con meno di due famiglie, `SKIPPED_INSUFFICIENT_LEGS` non aggiunge trial.

La spec JSON è la fonte eseguibile. Nessun run o nuova variante dopo aver visto
questi risultati. I dati non misurati sono `null`; `AC-01`–`AC-09` restano `OPEN`,
`SHADOW/EVALUATION/FUNDED/LIVE` restano `DISABLED`, `advisory_multiplier = 1.0`.
Un candidato DISCOVERY non autorizza l’apertura del Holdout, che richiede una
separata decisione umana e un’unica valutazione preregistrata.
