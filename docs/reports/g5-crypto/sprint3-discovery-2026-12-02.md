# G5 crypto discovery sprint - g5-crypto-discovery-sprint3

Contract: `oracle.g5.crypto.discovery-sprint.v1`
Generated (UTC): 2026-12-02T16:52:33+00:00
Code commit: `3756e60d201adaeeab9190c83ef0480d1daebbea`

## Dataset

| field | value |
|---|---|
| discovery digest | `611fd60f84ba02f2706394a31ada274f36b28c6df429ec8871fdd0107fcc0e79` |
| holdout commitment | `0d99aed2a1f2a75032ac6390ceba657962677ddce1aaef98af4c29cb1ee0e951` |
| survivorship | CURATED_LISTING_AWARE_BASKET_WITH_HISTORICAL_CANDIDATES |
| symbols | 50 |
| bars | 1413165 |
| settlements | 178987 |
| mapped settlements (4h-pit) | 178974 |
| pre-bar settlements (4h-pit) | 13 |
| last discovery bar (UTC) | 2025-06-30T23:00:00+00:00 |
| sealed rows seen by this run | 0 |

## Hypotheses

Funding share = `sum(funding PnL) / sum(abs(price PnL) + abs(funding PnL))`. Fee drag includes slippage and is annualized.
Performance figures on a `REJECTED_IC` row are diagnostic only.

| hypothesis | variant | Net Sharpe 1x | Net Sharpe 2x | Taker diag | MaxDD | 2022 | 2023 | 2024 | 2025-H1 | Corr BTC | Mean net exp | Mean abs net | Max abs net | Mean gross exp | Funding share | Fee drag bps | Turnover/day | DSR | DSR trials | PBO | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S3-M1 | {'lookback_hours': 720.0} | 1.085 | 0.789 | - | -0.100 | 1.117 | 1.469 | 0.849 | 0.658 | -0.001 | 0.001 | 0.012 | 0.050 | 0.601 | 0.002 | 388.734 | 0.133 | - | - | - | REJECTED_IC |
| S3-M2 | {'lookback_hours': 1080.0} | 0.824 | 0.577 | - | -0.128 | 0.585 | 1.284 | 0.736 | 0.521 | 0.014 | 0.001 | 0.012 | 0.050 | 0.630 | 0.002 | 317.999 | 0.109 | 0.938 | 29 | - | REJECTED_DSR |
| S3-B1 | {'lookback_hours': 720.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.377 | 0.718 | - | -0.168 | 2.542 | -0.257 | 1.402 | 2.296 | -0.008 | 0.003 | 0.012 | 0.050 | 0.669 | 0.006 | 857.462 | 0.294 | - | - | - | REJECTED_IC |
| S3-B2 | {'lookback_hours': 1080.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.037 | 0.484 | - | -0.160 | 2.287 | -0.201 | 0.423 | 2.300 | -0.007 | 0.005 | 0.014 | 0.050 | 0.678 | 0.006 | 712.626 | 0.244 | - | - | - | REJECTED_IC |
| S3-I1 | {'lookback_hours': 720.0, 'beta_hours': 720.0} | 0.532 | 0.154 | - | -0.195 | 0.745 | 0.365 | 0.304 | 0.939 | 0.033 | 0.001 | 0.016 | 0.050 | 0.764 | 0.001 | 485.461 | 0.166 | - | - | - | REJECTED_IC |
| S3-I2 | {'lookback_hours': 1080.0, 'beta_hours': 720.0} | 0.386 | 0.084 | - | -0.176 | 0.057 | 1.010 | 0.076 | 0.363 | 0.068 | 0.001 | 0.016 | 0.050 | 0.770 | 0.001 | 385.581 | 0.132 | - | - | - | REJECTED_IC |
| S3-C1 | {'carry_hours': 336.0} | 0.512 | 0.384 | 0.312 | -0.206 | -0.154 | 1.676 | -0.555 | 1.664 | -0.081 | -0.007 | 0.017 | 0.050 | 0.666 | 0.018 | 168.025 | 0.148 | - | - | - | REJECTED_IC |
| S3-C2 | {'carry_hours': 504.0} | 0.270 | 0.149 | 0.081 | -0.227 | -0.597 | 1.554 | -0.832 | 1.639 | -0.081 | -0.005 | 0.018 | 0.050 | 0.683 | 0.018 | 158.163 | 0.139 | - | - | - | REJECTED_IC |

## Stage 1 IC

| hypothesis | mode | horizon (h) | IC selected | IC t selected | ICIR haircut | Linear IC | Linear IC t | Rank IC | Rank IC t | Price rank IC |
|---|---|---|---|---|---|---|---|---|---|---|
| S3-M1 | linear_ic | 168 | 0.036 | 2.033 | 0.100 | 0.036 | 2.033 | 0.002 | 0.113 | -0.001 |
| S3-M2 | linear_ic | 168 | 0.048 | 2.823 | 0.134 | 0.048 | 2.823 | 0.022 | 1.342 | 0.018 |
| S3-B1 | linear_ic | 168 | 0.041 | 2.236 | 0.131 | 0.041 | 2.236 | 0.011 | 0.597 | 0.004 |
| S3-B2 | linear_ic | 168 | 0.047 | 2.438 | 0.142 | 0.047 | 2.438 | 0.020 | 1.064 | 0.013 |
| S3-I1 | linear_ic | 168 | 0.017 | 0.984 | 0.051 | 0.017 | 0.984 | -0.018 | -0.998 | -0.020 |
| S3-I2 | linear_ic | 168 | 0.040 | 2.261 | 0.121 | 0.040 | 2.261 | 0.009 | 0.528 | 0.007 |
| S3-C1 | linear_ic | 168 | 0.021 | 1.203 | 0.071 | 0.021 | 1.203 | -0.016 | -0.946 | -0.034 |
| S3-C2 | linear_ic | 168 | 0.018 | 1.107 | 0.063 | 0.018 | 1.107 | -0.020 | -1.082 | -0.037 |

Ensemble: `SKIPPED_INSUFFICIENT_LEGS`.

## Diagnostic family correlations (equal variant average, including IC rejects)

| family | ts_mom_cs | vol_breakout_cs | idio_mom_btc_neutral_cs | carry_trend_filtered_cs |
|---|---|---|---|---|
| ts_mom_cs | 1.000 | 0.496 | 0.872 | 0.363 |
| vol_breakout_cs | 0.496 | 1.000 | 0.386 | 0.159 |
| idio_mom_btc_neutral_cs | 0.872 | 0.386 | 1.000 | 0.354 |
| carry_trend_filtered_cs | 0.363 | 0.159 | 0.354 | 1.000 |

## Sintesi

- varianti valutate: 8
- verdetto sprint: REJECTED
- n_trials_cumulative: 29
- n_trials usato dal DSR: 29
- PBO dello sprint: -
- righe sigillate lette da questo run: 0

## Piste per una preregistrazione successiva

1. identify whether price or future funding drives the failed IC screen. Use diagnostic returns to prioritize new signal evidence or lower execution costs
2. evidence is too weak for the cumulative search; broaden independent observations before spending another trial, without resetting the registry

## PIT, liquidazioni e integrità

Verdetto **REJECTED**. Solo S3-M2 ha raggiunto lo Stage 2. Il suo DSR a n=29 è 0,9379 contro la soglia di 0,95. Il CSCV richiede almeno quattro varianti e restituisce `null`. L’ensemble è stato saltato.

| Variante | Coin attive medie | Uscite zombie | Uscite stale | Uscite universo | Quota prezzo inosservata |
|---|---:|---:|---:|---:|---:|
| S3-M1 | 30.79 | 6 | 21 | 208 | 0.0261% |
| S3-M2 | 30.79 | 6 | 23 | 203 | 0.0406% |
| S3-B1 | 30.79 | 6 | 19 | 188 | 0.0254% |
| S3-B2 | 30.79 | 6 | 13 | 187 | 0.0346% |
| S3-I1 | 30.79 | 6 | 1 | 203 | 0.0042% |
| S3-I2 | 30.79 | 6 | 1 | 196 | 0.0028% |
| S3-C1 | 30.79 | 4 | 22 | 169 | 0.0203% |
| S3-C2 | 30.79 | 4 | 23 | 164 | 0.0190% |

I conteggi sono per variante, quindi lo stesso evento può apparire in più righe. Le uscite a prezzi mancanti sono valutate all’ultimo mark. Il rendimento del gap resta inosservato.

Il run è terminato con exit 0. Il registro canonico ha ricevuto in una transazione i trial 22–29, con confronto integrale dei 21 trial precedenti e verifica SQLite. Il confronto dei metadati ha confermato 32 file Holdout v1 e 90 v2 invariati. `sealed_rows_seen = 0`.
