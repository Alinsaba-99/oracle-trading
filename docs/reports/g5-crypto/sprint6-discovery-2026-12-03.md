# G5 crypto discovery sprint - G5-CRYPTO-DISCOVERY-SPRINT6

Contract: `oracle.g5.crypto.discovery-sprint.v1`  
Generated (UTC): 2026-12-03T18:39:06+00:00  
Code commit: `efd10dcdf66a32b6948cd62fb2aac685ba797c8c`

## Dataset

| field | value |
|---|---|
| discovery digest | `ba88bc245d4ef1ae817200479f4180a15d0a57a4436b0128de79e81ef635ebb8` |
| holdout commitment | `-` |
| survivorship | CURATED_PIT_BASKET_RESIDUAL_SELECTION_AND_SURVIVORSHIP_BIAS |
| symbols | 60 |
| bars | 2135623 |
| settlements | 273781 |
| mapped settlements (4h-pit) | 273758 |
| pre-bar settlements (4h-pit) | 23 |
| last discovery bar (UTC) | 2025-06-30T23:00:00+00:00 |
| sealed rows seen by this run | 0 |

## Hypotheses

Funding share = `sum(funding PnL) / sum(abs(price PnL) + abs(funding PnL))`. Fee drag includes slippage and is annualized.
Performance figures on a `REJECTED_IC` row are diagnostic only.

| hypothesis | variant | Net Sharpe 1x | Net Sharpe 2x | Taker diag | MaxDD | 2022 | 2023 | 2024 | 2025-H1 | Corr BTC | Mean net exp | Mean abs net | Max abs net | Mean gross exp | Funding share | Fee drag bps | Turnover/day | DSR | DSR trials | PBO | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S6-B1 | {'lookback_hours': 720.0, 'vol_hours': 960.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.951 | 1.424 | - | -0.115 | 1.349 | 0.806 | 1.202 | 2.685 | 0.050 | 0.004 | 0.011 | 0.050 | 0.387 | 0.007 | 471.504 | 0.161 | 1.000 | 47 | 0.357 | CANDIDATE_READY_FOR_HOLDOUT |
| S6-B2 | {'lookback_hours': 720.0, 'vol_hours': 960.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.800 | 1.363 | - | -0.136 | 0.300 | 1.298 | 2.310 | 1.353 | 0.050 | 0.003 | 0.012 | 0.050 | 0.312 | 0.009 | 396.429 | 0.136 | 1.000 | 47 | 0.357 | CANDIDATE_READY_FOR_HOLDOUT |
| S6-B3 | {'lookback_hours': 720.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.857 | 1.433 | - | -0.133 | 0.269 | 1.017 | 1.876 | 1.334 | 0.050 | 0.004 | 0.012 | 0.050 | 0.327 | 0.008 | 394.753 | 0.135 | 1.000 | 47 | 0.357 | CANDIDATE_READY_FOR_HOLDOUT |
| S6-M1 | {'lookback_hours': 720.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.603 | 1.271 | - | -0.135 | 0.102 | 1.665 | 0.809 | 0.884 | 0.031 | 0.000 | 0.008 | 0.050 | 0.322 | 0.007 | 303.225 | 0.104 | 1.000 | 47 | 0.357 | CANDIDATE_READY_FOR_HOLDOUT |
| S6-M2 | {'lookback_hours': 1080.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.289 | 0.995 | - | -0.137 | -0.348 | 1.535 | 0.352 | 1.299 | 0.043 | 0.000 | 0.009 | 0.050 | 0.333 | 0.008 | 268.636 | 0.092 | 0.997 | 47 | 0.357 | CANDIDATE_READY_FOR_HOLDOUT |
| S6-I1 | {'lookback_hours': 1080.0, 'beta_hours': 720.0} | 1.076 | 0.835 | - | -0.168 | -1.197 | 1.813 | 0.424 | 0.700 | 0.082 | -0.000 | 0.011 | 0.050 | 0.435 | 0.003 | 206.869 | 0.071 | - | - | - | REJECTED_IC |

## Stage 1 IC

| hypothesis | mode | horizon (h) | IC selected | IC t selected | ICIR haircut | Linear IC | Linear IC t | Rank IC | Rank IC t | Price rank IC |
|---|---|---|---|---|---|---|---|---|---|---|
| S6-B1 | linear_ic | 168 | 0.041 | 3.356 | 0.130 | 0.041 | 3.356 | 0.032 | 2.327 | 0.025 |
| S6-B2 | linear_ic | 168 | 0.066 | 3.432 | 0.147 | 0.066 | 3.432 | 0.075 | 3.584 | 0.068 |
| S6-B3 | linear_ic | 168 | 0.071 | 3.946 | 0.171 | 0.071 | 3.946 | 0.061 | 3.246 | 0.056 |
| S6-M1 | linear_ic | 168 | 0.042 | 2.812 | 0.110 | 0.042 | 2.812 | 0.001 | 0.107 | -0.005 |
| S6-M2 | linear_ic | 168 | 0.043 | 2.765 | 0.113 | 0.043 | 2.765 | 0.011 | 0.813 | 0.003 |
| S6-I1 | linear_ic | 168 | 0.038 | 2.398 | 0.107 | 0.038 | 2.398 | -0.001 | -0.034 | -0.002 |

## Diagnostic family correlations (equal variant average, including IC rejects)

| family | vol_breakout_cs | funding_filtered_momentum_neutral | idio_mom_btc_neutral_cs |
|---|---|---|---|
| vol_breakout_cs | 1.000 | 0.470 | 0.254 |
| funding_filtered_momentum_neutral | 0.470 | 1.000 | 0.738 |
| idio_mom_btc_neutral_cs | 0.254 | 0.738 | 1.000 |

## Sintesi

- varianti valutate: 6
- verdetto sprint: CANDIDATE_READY_FOR_HOLDOUT
- n_trials_cumulative: 47
- n_trials usato dal DSR: 47
- PBO dello sprint: 0.357
- righe sigillate lette da questo run: 0

## Piste per una preregistrazione successiva

1. identify whether price or future funding drives the failed IC screen. Use diagnostic returns to prioritize new signal evidence or lower execution costs
