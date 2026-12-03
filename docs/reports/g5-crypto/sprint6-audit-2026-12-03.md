# G5 Crypto Sprint 6 — Micro-audit DISCOVERY

- Branch `research/g5-profit-engine-v1`; preregistrazione `efd10dcdf66a32b6948cd62fb2aac685ba797c8c` (`Freeze crypto discovery sprint 6 preregistration`), prima del solo run ufficiale, exit 0. Spec SHA-256 `e3ded8f85b2a5d7e32a3ea7e0f0664b523ef6e9efde5f8502ce636e13ba59c17`.
- Dataset `crypto-perp-v3` / `ba88bc245d4ef1ae817200479f4180a15d0a57a4436b0128de79e81ef635ebb8`; 120 file DISCOVERY verificati prima del decode, 60 simboli, 2,135,623 klines 1h, 273,781 settlement. Ultima apertura 1h `2025-06-30T23:00:00+00:00`. `HOLDOUT_START=2025-07-01T00:00:00+00:00` esclusivo: nessun file o record Holdout aperto/letto, `sealed_rows_seen = 0`. Una chiusura delle 00:00 al confine usa soltanto la barra aperta il 30 giugno alle 23:00.
- Verdetto esatto del runner: **`CANDIDATE_READY_FOR_HOLDOUT`** (solo DISCOVERY). Non è una validazione Holdout né una promozione operativa. Nessuna ricerca di parametri, GA o ensemble. Report sorgente SHA-256 `111cc14ef53e4d16e0b3fb7e1625c6b4e7738cfd72a4f31a8fdfd22981a10075`.
- Registro canonico SQLite append-only: **41 → 47 alpha** al run; trial precedenti identici riga per riga; nuovi trial 42–47. I sei SHA-256 dei manifest concordano con report e registro. DSR su **47** trial.
- Micro-audit **47 → 47**, zero trial aggiuntivi. SQLite `mode=ro&immutable=1` + `PRAGMA query_only=ON`, filesystem del repo montato in sola lettura, WAL vuoto, `quick_check` e `foreign_key_check` OK. SHA-256 **prima** `dd9ba94472583bc25d6358a5ee2a8d5fb3768534ec9500064a3ee94186b7e849`; **dopo** `dd9ba94472583bc25d6358a5ee2a8d5fb3768534ec9500064a3ee94186b7e849`.

## Risultati ufficiali — sei varianti

`top_k` dallo spec committato; altre metriche dal JSON ufficiale. `fee_slippage_drag_bps` annualizzato al costo 1×, `max_drawdown` in percentuale, Sharpe annualizzati. `sharpe_by_year`: 2020 / 2021 / 2022 / 2023 / 2024 / 2025-H1. `—` = non misurato, non zero. La performance di `S6-I1` è solo diagnostica: il t-stat IC è sotto 2,5 e non entra in CSCV.

| hypothesis_id | family | top_k | ic_windows | linear_ic_mean | linear_ic_tstat | rank_ic_mean | gross_sharpe | net_sharpe_base | net_sharpe_2x | fee_slippage_drag_bps | max_drawdown | corr_with_btc | dsr | pbo | sharpe_by_year (2020 … 2025-H1) | zombie_liquidations | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S6-B1 | vol_breakout_cs | 32 | 242 | 0.040706 | 3.3562 | 0.032032 | 2.4790 | 1.9510 | 1.4235 | 471.50 | -11.458% | 0.0503 | 0.999989 | 0.357143 | 2.701 / 4.006 / 1.349 / 0.806 / 1.202 / 2.685 | 6 | CANDIDATE_READY_FOR_HOLDOUT |
| S6-B2 | vol_breakout_cs | 12 | 242 | 0.066383 | 3.4318 | 0.075096 | 2.2362 | 1.7998 | 1.3627 | 396.43 | -13.616% | 0.0501 | 0.999962 | 0.357143 | 5.035 / 2.605 / 0.300 / 1.298 / 2.310 / 1.353 | 1 | CANDIDATE_READY_FOR_HOLDOUT |
| S6-B3 | vol_breakout_cs | 16 | 242 | 0.070611 | 3.9463 | 0.061253 | 2.2815 | 1.8573 | 1.4327 | 394.75 | -13.296% | 0.0495 | 0.999976 | 0.357143 | 4.939 / 3.928 / 0.269 / 1.017 / 1.876 / 1.334 | 2 | CANDIDATE_READY_FOR_HOLDOUT |
| S6-M1 | funding_filtered_momentum_neutral | 32 | 242 | 0.042241 | 2.8117 | 0.001470 | 1.9345 | 1.6027 | 1.2705 | 303.23 | -13.475% | 0.0312 | 0.999761 | 0.357143 | 2.983 / 3.779 / 0.102 / 1.665 / 0.809 / 0.884 | 6 | CANDIDATE_READY_FOR_HOLDOUT |
| S6-M2 | funding_filtered_momentum_neutral | 32 | 240 | 0.043120 | 2.7646 | 0.010971 | 1.5838 | 1.2892 | 0.9946 | 268.64 | -13.706% | 0.0429 | 0.997212 | 0.357143 | 2.704 / 3.292 / -0.348 / 1.535 / 0.352 / 1.299 | 6 | CANDIDATE_READY_FOR_HOLDOUT |
| S6-I1 | idio_mom_btc_neutral_cs | 32 | 236 | 0.037570 | 2.3983 | -0.000520 | 1.3173 | 1.0762 | 0.8349 | 206.87 | -16.821% | 0.0822 | — | — | -0.765 / 3.884 / -1.197 / 1.813 / 0.424 / 0.700 | 5 | REJECTED_IC |

## Stage 2 — correlazioni pairwise e scomposizione CSCV

Pearson dei rendimenti netti 4h a costo base, su osservazioni finite comuni a ciascuna coppia (nessuna imputazione). Riprodotti `simulate_crypto` e `FAMILIES` sulle cinque varianti congelate in Stage 2; le metriche 1× coincidono con il runner.

| Pearson | S6-B1 | S6-B2 | S6-B3 | S6-M1 | S6-M2 |
|---|---|---|---|---|---|
| S6-B1 | 1.0000 | 0.6659 | 0.7622 | 0.5692 | 0.4529 |
| S6-B2 | 0.6659 | 1.0000 | 0.8479 | 0.3763 | 0.3123 |
| S6-B3 | 0.7622 | 0.8479 | 1.0000 | 0.4235 | 0.3325 |
| S6-M1 | 0.5692 | 0.3763 | 0.4235 | 1.0000 | 0.8187 |
| S6-M2 | 0.4529 | 0.3123 | 0.3325 | 0.8187 | 1.0000 |

| Barre comuni pairwise | S6-B1 | S6-B2 | S6-B3 | S6-M1 | S6-M2 |
|---|---|---|---|---|---|
| S6-B1 | 10399 | 10399 | 10399 | 10399 | 10398 |
| S6-B2 | 10399 | 10400 | 10400 | 10399 | 10398 |
| S6-B3 | 10399 | 10400 | 10400 | 10399 | 10398 |
| S6-M1 | 10399 | 10399 | 10399 | 10400 | 10399 |
| S6-M2 | 10398 | 10398 | 10398 | 10399 | 10399 |

Come il runner: intersezione finita di **tutte** le colonne temporali delle cinque serie (10,398/10,403 barre), rimosse 6 righe più vecchie per un multiplo di otto, otto blocchi contigui sulle osservazioni rimanenti, `C(8,4) = 70`, senza purge/embargo. I blocchi indicano i timestamp delle barre di simulazione (UTC) e non partizioni esterne.
**PBO = 0.357143 (25/70 sotto la mediana OOS; 35 a mediana; 10 sopra)**, gate `< 0,50` superato. Il replay CSCV coincide split per split con `purgedcv` (Sharpe IS/OOS del vincitore e logit di rank), oltre che col PBO del runner. Pendenza OOS su IS: -1.0064. Gli split si sovrappongono: non sono 70 osservazioni indipendenti.

Lo spec ha testato tre meccanismi, ma Stage 2 contiene solo breakout e momentum con filtro funding. Tra le due famiglie la correlazione va da 0.3123 a 0.5692: inferiore a quella tra varianti della stessa famiglia, ma non zero. I breakout vincono 66 split IS su 70. Il pass del PBO non dimostra ortogonalità di tre famiglie, né una capacità stabile di selezionare il miglior candidato OOS.

| Blocco | Prima barra UTC | Ultima barra UTC | N |
|---|---|---|---|
| 1 | 2020-10-02 04:00Z | 2021-05-06 12:00Z | 1299 |
| 2 | 2021-05-06 16:00Z | 2021-12-09 04:00Z | 1299 |
| 3 | 2021-12-09 08:00Z | 2022-07-13 16:00Z | 1299 |
| 4 | 2022-07-13 20:00Z | 2023-02-15 08:00Z | 1299 |
| 5 | 2023-02-15 12:00Z | 2023-09-20 08:00Z | 1299 |
| 6 | 2023-09-20 12:00Z | 2024-04-23 20:00Z | 1299 |
| 7 | 2024-04-24 00:00Z | 2024-11-26 08:00Z | 1299 |
| 8 | 2024-11-26 12:00Z | 2025-06-30 20:00Z | 1299 |

| Variante | Vittorie IS | Vittorie IS poi sotto mediana OOS |
|---|---|---|
| S6-B1 | 27 | 4 |
| S6-B2 | 18 | 10 |
| S6-B3 | 21 | 7 |
| S6-M1 | 4 | 4 |
| S6-M2 | 0 | 0 |

Sharpe di tabella annualizzati con √2.190, fattore comune che non cambia ranking o PBO. Gap = Sharpe OOS del vincitore IS meno la mediana OOS delle cinque varianti. Rank OOS 1 = peggiore, 5 = migliore. Logit < 0 conta nel PBO.

| # | IS | OOS | Vincitore IS | Sharpe IS | Sharpe OOS vincitore | Mediana OOS | Gap | Rank OOS | Logit |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 5,6,7,8 | 1,2,3,4 | S6-B2 | 1.7781 | 1.8585 | 2.0134 | -0.1548 | 2.0 | -0.693147 |
| 2 | 4,6,7,8 | 1,2,3,5 | S6-B2 | 1.9645 | 1.6976 | 1.7145 | -0.0169 | 2.0 | -0.693147 |
| 3 | 4,5,7,8 | 1,2,3,6 | S6-B2 | 1.8648 | 1.7781 | 1.7781 | 0.0000 | 3.0 | 0.000000 |
| 4 | 4,5,6,8 | 1,2,3,7 | S6-B1 | 2.1204 | 1.8300 | 1.7129 | 0.1171 | 4.0 | 0.693147 |
| 5 | 4,5,6,7 | 1,2,3,8 | S6-B2 | 2.1523 | 1.5106 | 1.6944 | -0.1838 | 2.0 | -0.693147 |
| 6 | 3,6,7,8 | 1,2,4,5 | S6-B1 | 1.0253 | 2.8991 | 2.8474 | 0.0517 | 4.0 | 0.693147 |
| 7 | 3,5,7,8 | 1,2,4,6 | S6-B1 | 0.7157 | 3.1998 | 2.9584 | 0.2414 | 4.0 | 0.693147 |
| 8 | 3,5,6,8 | 1,2,4,7 | S6-B1 | 1.2390 | 2.6766 | 2.6766 | 0.0000 | 3.0 | 0.000000 |
| 9 | 3,5,6,7 | 1,2,4,8 | S6-B2 | 0.9629 | 2.6879 | 2.7911 | -0.1032 | 2.0 | -0.693147 |
| 10 | 3,4,7,8 | 1,2,5,6 | S6-B1 | 0.9410 | 2.9827 | 2.7785 | 0.2041 | 4.0 | 0.693147 |
| 11 | 3,4,6,8 | 1,2,5,7 | S6-B1 | 1.4635 | 2.4590 | 2.4590 | 0.0000 | 3.0 | 0.000000 |
| 12 | 3,4,6,7 | 1,2,5,8 | S6-B2 | 1.1285 | 2.5085 | 2.5085 | 0.0000 | 3.0 | 0.000000 |
| 13 | 3,4,5,8 | 1,2,6,7 | S6-B1 | 1.1542 | 2.7597 | 2.7597 | 0.0000 | 3.0 | 0.000000 |
| 14 | 3,4,5,7 | 1,2,6,8 | S6-B2 | 1.0566 | 2.6158 | 2.6158 | 0.0000 | 3.0 | 0.000000 |
| 15 | 3,4,5,6 | 1,2,7,8 | S6-B1 | 1.2809 | 2.6529 | 2.5308 | 0.1221 | 4.0 | 0.693147 |
| 16 | 2,6,7,8 | 1,3,4,5 | S6-B3 | 2.2822 | 1.5391 | 1.5391 | 0.0000 | 3.0 | 0.000000 |
| 17 | 2,5,7,8 | 1,3,4,6 | S6-B2 | 1.9365 | 1.7118 | 1.7118 | 0.0000 | 3.0 | 0.000000 |
| 18 | 2,5,6,8 | 1,3,4,7 | S6-B1 | 2.4186 | 1.5680 | 1.5653 | 0.0027 | 4.0 | 0.693147 |
| 19 | 2,5,6,7 | 1,3,4,8 | S6-B2 | 2.2225 | 1.4432 | 1.4432 | 0.0000 | 3.0 | 0.000000 |
| 20 | 2,4,7,8 | 1,3,5,6 | S6-M1 | 2.2327 | 1.0099 | 1.5491 | -0.5393 | 2.0 | -0.693147 |
| 21 | 2,4,6,8 | 1,3,5,7 | S6-B3 | 2.6926 | 1.1936 | 1.1936 | 0.0000 | 3.0 | 0.000000 |
| 22 | 2,4,6,7 | 1,3,5,8 | S6-B3 | 2.6582 | 1.1850 | 1.1850 | 0.0000 | 3.0 | 0.000000 |
| 23 | 2,4,5,8 | 1,3,6,7 | S6-M1 | 2.3944 | 0.8739 | 1.5641 | -0.6902 | 2.0 | -0.693147 |
| 24 | 2,4,5,7 | 1,3,6,8 | S6-B2 | 2.3009 | 1.3557 | 1.3557 | 0.0000 | 3.0 | 0.000000 |
| 25 | 2,4,5,6 | 1,3,7,8 | S6-B3 | 2.6202 | 1.2105 | 1.2105 | 0.0000 | 3.0 | 0.000000 |
| 26 | 2,3,7,8 | 1,4,5,6 | S6-B1 | 1.2164 | 2.7012 | 2.7012 | 0.0000 | 3.0 | 0.000000 |
| 27 | 2,3,6,8 | 1,4,5,7 | S6-B1 | 1.7426 | 2.1814 | 2.1814 | 0.0000 | 3.0 | 0.000000 |
| 28 | 2,3,6,7 | 1,4,5,8 | S6-B3 | 1.4905 | 2.2595 | 2.2595 | 0.0000 | 3.0 | 0.000000 |
| 29 | 2,3,5,8 | 1,4,6,7 | S6-B1 | 1.4326 | 2.4813 | 2.4813 | 0.0000 | 3.0 | 0.000000 |
| 30 | 2,3,5,7 | 1,4,6,8 | S6-B2 | 1.1260 | 2.5477 | 2.5477 | 0.0000 | 3.0 | 0.000000 |
| 31 | 2,3,5,6 | 1,4,7,8 | S6-B1 | 1.5562 | 2.3713 | 2.2932 | 0.0781 | 4.0 | 0.693147 |
| 32 | 2,3,4,8 | 1,5,6,7 | S6-B1 | 1.6577 | 2.2643 | 2.2643 | 0.0000 | 3.0 | 0.000000 |
| 33 | 2,3,4,7 | 1,5,6,8 | S6-M1 | 1.4392 | 1.7533 | 2.3659 | -0.6126 | 2.0 | -0.693147 |
| 34 | 2,3,4,6 | 1,5,7,8 | S6-B3 | 1.8578 | 1.8789 | 1.8789 | 0.0000 | 3.0 | 0.000000 |
| 35 | 2,3,4,5 | 1,6,7,8 | S6-M1 | 1.5846 | 1.6037 | 2.3879 | -0.7842 | 2.0 | -0.693147 |
| 36 | 1,6,7,8 | 2,3,4,5 | S6-B3 | 2.4638 | 1.3183 | 1.3183 | 0.0000 | 3.0 | 0.000000 |
| 37 | 1,5,7,8 | 2,3,4,6 | S6-B2 | 2.2854 | 1.3523 | 1.6330 | -0.2806 | 2.0 | -0.693147 |
| 38 | 1,5,6,8 | 2,3,4,7 | S6-B1 | 2.6777 | 1.2586 | 1.2898 | -0.0313 | 2.0 | -0.693147 |
| 39 | 1,5,6,7 | 2,3,4,8 | S6-B2 | 2.5575 | 1.0703 | 1.3408 | -0.2704 | 1.0 | -1.609438 |
| 40 | 1,4,7,8 | 2,3,5,6 | S6-B2 | 2.4634 | 1.1854 | 1.3122 | -0.1269 | 2.0 | -0.693147 |
| 41 | 1,4,6,8 | 2,3,5,7 | S6-B1 | 2.8972 | 1.0360 | 1.0360 | 0.0000 | 3.0 | 0.000000 |
| 42 | 1,4,6,7 | 2,3,5,8 | S6-B3 | 2.8172 | 0.9422 | 1.1658 | -0.2237 | 2.0 | -0.693147 |
| 43 | 1,4,5,8 | 2,3,6,7 | S6-B1 | 2.5935 | 1.3421 | 1.1991 | 0.1430 | 4.0 | 0.693147 |
| 44 | 1,4,5,7 | 2,3,6,8 | S6-B2 | 2.6295 | 0.9746 | 1.2838 | -0.3092 | 1.0 | -1.609438 |
| 45 | 1,4,5,6 | 2,3,7,8 | S6-B3 | 2.7814 | 0.9680 | 0.9680 | 0.0000 | 3.0 | 0.000000 |
| 46 | 1,3,7,8 | 2,4,5,6 | S6-B1 | 1.5309 | 2.4449 | 2.4449 | 0.0000 | 3.0 | 0.000000 |
| 47 | 1,3,6,8 | 2,4,5,7 | S6-B1 | 2.0309 | 1.8957 | 2.0497 | -0.1540 | 2.0 | -0.693147 |
| 48 | 1,3,6,7 | 2,4,5,8 | S6-B3 | 1.7056 | 2.0662 | 2.1319 | -0.0658 | 1.0 | -1.609438 |
| 49 | 1,3,5,8 | 2,4,6,7 | S6-B1 | 1.7374 | 2.2134 | 2.2925 | -0.0791 | 2.0 | -0.693147 |
| 50 | 1,3,5,7 | 2,4,6,8 | S6-B2 | 1.4875 | 2.2043 | 2.4517 | -0.2473 | 2.0 | -0.693147 |
| 51 | 1,3,5,6 | 2,4,7,8 | S6-B1 | 1.8521 | 2.0950 | 2.1016 | -0.0066 | 2.0 | -0.693147 |
| 52 | 1,3,4,8 | 2,5,6,7 | S6-B1 | 1.9503 | 1.9834 | 1.9834 | 0.0000 | 3.0 | 0.000000 |
| 53 | 1,3,4,7 | 2,5,6,8 | S6-B2 | 1.6474 | 2.0162 | 2.1202 | -0.1039 | 1.0 | -1.609438 |
| 54 | 1,3,4,6 | 2,5,7,8 | S6-B1 | 2.0623 | 1.8614 | 1.8614 | 0.0000 | 3.0 | 0.000000 |
| 55 | 1,3,4,5 | 2,6,7,8 | S6-B1 | 1.7723 | 2.1836 | 2.0375 | 0.1461 | 4.0 | 0.693147 |
| 56 | 1,2,7,8 | 3,4,5,6 | S6-B3 | 2.7244 | 1.0673 | 1.0673 | 0.0000 | 3.0 | 0.000000 |
| 57 | 1,2,6,8 | 3,4,5,7 | S6-B3 | 3.2926 | 0.5687 | 0.6578 | -0.0891 | 2.0 | -0.693147 |
| 58 | 1,2,6,7 | 3,4,5,8 | S6-B3 | 3.2490 | 0.5475 | 0.7580 | -0.2105 | 1.0 | -1.609438 |
| 59 | 1,2,5,8 | 3,4,6,7 | S6-B1 | 2.8783 | 1.0697 | 1.0697 | 0.0000 | 3.0 | 0.000000 |
| 60 | 1,2,5,7 | 3,4,6,8 | S6-B2 | 2.6947 | 0.9016 | 0.9016 | 0.0000 | 3.0 | 0.000000 |
| 61 | 1,2,5,6 | 3,4,7,8 | S6-B3 | 3.2104 | 0.5712 | 0.6142 | -0.0429 | 2.0 | -0.693147 |
| 62 | 1,2,4,8 | 3,5,6,7 | S6-B3 | 3.1071 | 0.7014 | 0.7014 | 0.0000 | 3.0 | 0.000000 |
| 63 | 1,2,4,7 | 3,5,6,8 | S6-B3 | 3.0696 | 0.6830 | 0.6830 | 0.0000 | 3.0 | 0.000000 |
| 64 | 1,2,4,6 | 3,5,7,8 | S6-B3 | 3.6262 | 0.1761 | 0.2866 | -0.1105 | 1.0 | -1.609438 |
| 65 | 1,2,4,5 | 3,6,7,8 | S6-B3 | 3.0328 | 0.7077 | 0.7077 | 0.0000 | 3.0 | 0.000000 |
| 66 | 1,2,3,8 | 4,5,6,7 | S6-B1 | 2.2184 | 1.6934 | 1.6934 | 0.0000 | 3.0 | 0.000000 |
| 67 | 1,2,3,7 | 4,5,6,8 | S6-B3 | 1.9448 | 1.7901 | 1.7901 | 0.0000 | 3.0 | 0.000000 |
| 68 | 1,2,3,6 | 4,5,7,8 | S6-B3 | 2.4426 | 1.2200 | 1.4138 | -0.1938 | 2.0 | -0.693147 |
| 69 | 1,2,3,5 | 4,6,7,8 | S6-B1 | 2.0369 | 1.8892 | 1.8242 | 0.0650 | 4.0 | 0.693147 |
| 70 | 1,2,3,4 | 5,6,7,8 | S6-B3 | 2.2917 | 1.3819 | 1.3819 | 0.0000 | 3.0 | 0.000000 |

## Ponte HyroTrader — `G5-PROP-GUARD-V1`

`S6-B2` e `S6-B3` hanno superato Stage 1; `S6-B1` è il controllo ampio. Replay dei target frozen a 4h e del ledger 1h con `prepare_prop_market`, `simulate_with_prop_guard` e `prop_evaluator.monte_carlo`; nessuna invocazione del CLI vincolato a Sprint 5, nessun cambio di profilo e nessun trial. Entrambi i profili includono cap di sizing per simbolo 6%, cap di contributo di vol giornaliera 0,4%, soft stop 2,5%, minimo per ordine $10 e protezione intrabar 1h.
**QDay strict**: giorni UTC con almeno un frammento FIFO il cui nozionale d'ingresso è ≥5% del NAV d'ingresso e il cui |PnL netto| è ≥1% di quel nozionale (perdite incluse). `no_qday_constraint` rimuove **solo** il 5%, non il filtro |PnL| né i quattro giorni per fase. I conteggi storici non equivalgono a quattro QDay validi dentro una particolare fase.
**EV**: USD per tentativo, haircut del 30% della deriva media netta positiva applicato a rendimenti e worst case giornalieri, non a segnali, sizing o QDay. Le tre varianti condividono la stessa finestra economica dalla prima esposizione (`2020-10-31` → `2025-06-30`, 1.704 giorni) e gli stessi 10.000 path per profilo, costi e modalità: bootstrap stazionario circolare, blocchi medi di 8 giorni, seed 42 e orizzonte complessivo di 365 giorni. SHA-256 degli indici `<i8`: `47fb8295a2530372acb0235b0e4a10dd7d7d1167b87564fa05569915fb8a173f`.
**Worst DD 1h**: minimo intraday vs NAV alle 00:00 UTC, stress long ai low e short agli high delle barre 1h, non un fill simultaneo garantito. Nella tabella è storico prima dell’haircut; è riportato a parte anche il minimo dell’input economico dopo haircut. I giorni con telemetria incompleta non certificano assenza di violazioni.

Controllo di riproducibilità: `S6-B1` coincide con `S5-B5`; a calendario e indici uguali sono riprodotti tutti gli otto EV pubblicati per questi profili/costi a haircut 30%, oltre a QDay e Worst DD 1h $100k.

| Variante | top_k | Profilo | Costi | QDay strict / giorni | QDay senza 5% | Worst DD 1h (UTC) | Worst 1h post-haircut | Giorni 1h completi | Gg DD ≤−5% (di cui completi) | EV strict_hyro | EV no_qday_constraint | P(funded) strict / senza 5% | SE MC (strict / senza 5%) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S6-B1 | 32 | $100,000 | 1× | 33/1734 | 1702 | -4.969% (2023-07-13) | -4.984% | 1340 | 0 (0) | −$428.70 | $1,184.86 | 10.610% / 51.770% | $9.60 / $34.02 |
| S6-B1 | 32 | $5,000 | 1× | 33/1734 | 1701 | -4.954% (2023-07-13) | -4.969% | 1340 | 0 (0) | −$50.66 | $37.01 | 10.610% / 51.920% | $0.53 / $1.82 |
| S6-B1 | 32 | $100,000 | 2× | 34/1734 | 1702 | -4.968% (2023-07-13) | -4.980% | 1340 | 0 (0) | −$498.45 | $406.91 | 7.710% / 37.100% | $6.73 / $25.17 |
| S6-B1 | 32 | $5,000 | 2× | 34/1734 | 1701 | -4.954% (2023-07-13) | -4.965% | 1340 | 0 (0) | −$54.61 | −$4.20 | 7.710% / 37.520% | $0.37 / $1.37 |
| S6-B2 | 12 | $100,000 | 1× | 127/1734 | 1689 | -5.027% (2023-07-13) | -5.039% | 1725 | 1 (1) | $99.58 | $211.18 | 31.620% / 33.930% | $20.50 / $22.28 |
| S6-B2 | 12 | $5,000 | 1× | 129/1734 | 1664 | -5.014% (2023-07-13) | -5.026% | 1725 | 1 (1) | −$21.75 | −$15.70 | 31.730% / 33.960% | $1.11 / $1.20 |
| S6-B2 | 12 | $100,000 | 2× | 128/1734 | 1691 | -5.019% (2023-07-13) | -5.028% | 1725 | 1 (1) | −$211.04 | −$149.32 | 21.580% / 23.280% | $14.73 / $16.21 |
| S6-B2 | 12 | $5,000 | 2× | 130/1734 | 1661 | -5.011% (2023-07-13) | -5.020% | 1725 | 1 (1) | −$38.72 | −$35.30 | 21.620% / 23.350% | $0.80 / $0.89 |
| S6-B3 | 16 | $100,000 | 1× | 73/1734 | 1696 | -4.729% (2023-07-13) | -4.744% | 1426 | 0 (0) | $249.75 | $955.34 | 37.260% / 48.520% | $22.33 / $31.58 |
| S6-B3 | 16 | $5,000 | 1× | 73/1734 | 1678 | -4.685% (2023-07-13) | -4.700% | 1426 | 0 (0) | −$12.88 | $25.39 | 37.410% / 48.750% | $1.22 / $1.70 |
| S6-B3 | 16 | $100,000 | 2× | 74/1734 | 1696 | -4.728% (2023-07-13) | -4.740% | 1426 | 0 (0) | −$93.77 | $366.08 | 26.560% / 36.290% | $17.07 / $24.69 |
| S6-B3 | 16 | $5,000 | 2× | 74/1734 | 1677 | -4.684% (2023-07-13) | -4.696% | 1426 | 0 (0) | −$31.79 | −$6.62 | 26.810% / 36.590% | $0.94 / $1.34 |

### Impatto rispetto all’ancora `top_k=32`

`S6-B2` varia solo `top_k` rispetto a `S6-B1`; `S6-B3` riduce anche `vol_hours` da 960 a 720. Per `S6-B3` la differenza non identifica l’effetto isolato della concentrazione. Δ Worst DD > 0 = meno profondo.

| Variante | Profilo | Costi | Δ QDay strict | Δ Worst DD 1h (pp) | Δ EV strict | Δ EV senza 5% |
|---|---|---|---|---|---|---|
| S6-B2 | $100,000 | 1× | +94 | -0.058 | $528.28 | −$973.68 |
| S6-B2 | $5,000 | 1× | +96 | -0.060 | $28.91 | −$52.71 |
| S6-B2 | $100,000 | 2× | +94 | -0.051 | $287.41 | −$556.23 |
| S6-B2 | $5,000 | 2× | +96 | -0.057 | $15.89 | −$31.09 |
| S6-B3 | $100,000 | 1× | +40 | +0.239 | $678.45 | −$229.52 |
| S6-B3 | $5,000 | 1× | +40 | +0.269 | $37.78 | −$11.61 |
| S6-B3 | $100,000 | 2× | +40 | +0.240 | $404.68 | −$40.83 |
| S6-B3 | $5,000 | 2× | +40 | +0.270 | $22.81 | −$2.42 |

### `S6-B2` (`top_k=12`): diagnostica del cap base 6%

È lo stesso `max_single_weight=0.06` già attivo in entrambi i JSON di base, non un secondo profilo ritoccato. Un peso al sizing ≥5% non implica una chiusura FIFO qualificante: il filtro è sul singolo frammento realizzato. Massimi al mark possono superare il cap per deriva intrabar o lotti non quotabili. Le colonne QDay per fascia possono sovrapporsi se nello stesso giorno si qualificano frammenti in fasce diverse.

| Profilo | Costi | Max peso al sizing | Max peso mark 1h | Giorni sizing ≥5% | Frammenti strict [5%,6%] | Frammenti strict >6% | QDay con [5%,6%] | QDay con >6% |
|---|---|---|---|---|---|---|---|---|
| $100,000 | 1× | 5.993% | 8.474% | 1392 | 138 | 0 | 127 | 0 |
| $5,000 | 1× | 5.993% | 8.474% | 1393 | 141 | 0 | 129 | 0 |
| $100,000 | 2× | 5.986% | 8.458% | 1392 | 140 | 0 | 128 | 0 |
| $5,000 | 2× | 5.986% | 8.458% | 1393 | 143 | 0 | 130 | 0 |

Il cap 6% lascia spazio: in tutti e quattro gli scenari `S6-B2` i giorni strict derivano interamente da frammenti nel range [5%, 6%]. Però `S6-B2` supera la perdita intraday del 5% una volta in ciascuno scenario e il suo EV strict è negativo in stress 2× per entrambi i profili. `S6-B3` ha meno QDay di `S6-B2` ma un Worst DD 1h meno profondo e un EV strict migliore in tutte le celle; resta negativo a 2× e per il tier $5k anche a 1×. La maggiore frequenza di QDay da sola non rende il ponte robusto.

I profili sono ipotesi di ricerca, non termini HyroTrader verificati. La SE misura solo il rumore Monte Carlo, non l’incertezza di modello. Il replay prop non modifica il verdetto alpha e non autorizza trading.

## Quality gate

Verifiche sul commit prereg indicato sopra, senza modifiche a codice o pin. I test hanno usato rete isolata e fixture; per la suite completa tutte le radici crypto reali erano mascherate e il registro usato dai test era nello scratch, non quello canonico.

| Verifica | Comando (eseguibili della `.venv` salvo gitleaks) | Esito |
|---|---|---|
| Unit mirati v3/PIT e prop | `pytest -q tests/unit/{test_crypto_dataset_v3,test_crypto_dataset_causality,test_crypto_pit_simulation,test_crypto_slow_families,test_research_loop,test_prop_guard,test_prop_evaluator}.py` (cache e basetemp nello scratch) | Exit 0: 121 passed in 7.14 s |
| Suite offline | `bash -p ops/evidence_offline.sh "$scratch" .venv/bin/pytest -q -m 'not integration and not slow'` (timeout 720 s) | Exit 0: 3.712 passed, 80 deselected, 50 warnings in 216.70 s |
| Mypy CI | `mypy --strict core/ application/ execution/ policy/ intel_bridge/ desk_analysts/` | Exit 0: 117 file, nessun errore |
| Mypy research/prop | `mypy --strict analytics/research/{crypto_dataset.py,crypto_dataset_v3.py,crypto_families.py,loop.py} analytics/qualification/{dsr.py,prop_cli.py,prop_evaluator.py,prop_guard.py,prop_profiles.py,prop_report.py} tests/unit/{test_crypto_dataset_v3.py,test_crypto_pit_simulation.py,test_prop_guard.py,test_prop_evaluator.py}` | Exit 0: 14 file, nessun errore |
| Ruff | `ruff check --no-cache .` | Exit 0: tutti i controlli passati |
| Gitleaks storia | `gitleaks git --redact --config .gitleaks.toml --log-opts=--all` | Exit 0: 340 commit, nessun leak |

`mypy --strict` senza target restituisce exit 2 (errore d’uso); i due controlli eseguiti con target espliciti sono quelli in tabella.

Stop al verdetto DISCOVERY; Holdout sigillato in attesa di conferma esplicita. I report e i sei manifest sono solo untracked; l’unico commit di Sprint 6 contiene lo spec.
