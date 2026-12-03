# G5 crypto discovery sprint - G5-CRYPTO-DISCOVERY-SPRINT5

Contract: `oracle.g5.crypto.discovery-sprint.v1`  
Generated (UTC): 2026-12-03T11:05:53+00:00  
Code commit: `1812d0328a9578b15b3a8b2b5c371b81d06d0c92`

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
| S5-B1 | {'lookback_hours': 540.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.944 | 1.341 | - | -0.119 | 1.435 | 0.664 | 0.871 | 2.877 | 0.055 | 0.004 | 0.010 | 0.050 | 0.387 | 0.007 | 538.734 | 0.184 | 1.000 | 41 | 0.743 | REJECTED_PBO |
| S5-B2 | {'lookback_hours': 720.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.857 | 1.330 | - | -0.111 | 1.421 | 0.604 | 1.032 | 2.696 | 0.050 | 0.005 | 0.011 | 0.050 | 0.389 | 0.007 | 474.494 | 0.162 | 1.000 | 41 | 0.743 | REJECTED_PBO |
| S5-B3 | {'lookback_hours': 840.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.611 | 1.130 | - | -0.113 | 1.074 | 1.050 | 0.700 | 2.422 | 0.041 | 0.005 | 0.011 | 0.050 | 0.386 | 0.008 | 436.142 | 0.149 | 1.000 | 41 | 0.743 | REJECTED_PBO |
| S5-B4 | {'lookback_hours': 720.0, 'vol_hours': 480.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.901 | 1.369 | - | -0.122 | 1.269 | 0.683 | 1.179 | 2.468 | 0.046 | 0.004 | 0.011 | 0.050 | 0.391 | 0.007 | 477.942 | 0.164 | 1.000 | 41 | 0.743 | REJECTED_PBO |
| S5-B5 | {'lookback_hours': 720.0, 'vol_hours': 960.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.951 | 1.424 | - | -0.115 | 1.349 | 0.806 | 1.202 | 2.685 | 0.050 | 0.004 | 0.011 | 0.050 | 0.387 | 0.007 | 471.504 | 0.161 | 1.000 | 41 | 0.743 | REJECTED_PBO |
| S5-B6 | {'lookback_hours': 720.0, 'vol_hours': 720.0, 'funding_hi': 0.85, 'funding_lo': 0.15} | 1.901 | 1.369 | - | -0.112 | 1.298 | 0.546 | 1.274 | 2.717 | 0.054 | 0.006 | 0.013 | 0.050 | 0.384 | 0.008 | 478.876 | 0.164 | 1.000 | 41 | 0.743 | REJECTED_PBO |

## Stage 1 IC

| hypothesis | mode | horizon (h) | IC selected | IC t selected | ICIR haircut | Linear IC | Linear IC t | Rank IC | Rank IC t | Price rank IC |
|---|---|---|---|---|---|---|---|---|---|---|
| S5-B1 | linear_ic | 168 | 0.040 | 2.981 | 0.128 | 0.040 | 2.981 | 0.040 | 2.755 | 0.034 |
| S5-B2 | linear_ic | 168 | 0.040 | 3.299 | 0.128 | 0.040 | 3.299 | 0.034 | 2.428 | 0.027 |
| S5-B3 | linear_ic | 168 | 0.040 | 3.256 | 0.126 | 0.040 | 3.256 | 0.031 | 2.184 | 0.025 |
| S5-B4 | linear_ic | 168 | 0.039 | 3.221 | 0.125 | 0.039 | 3.221 | 0.032 | 2.322 | 0.025 |
| S5-B5 | linear_ic | 168 | 0.041 | 3.356 | 0.130 | 0.041 | 3.356 | 0.032 | 2.327 | 0.025 |
| S5-B6 | linear_ic | 168 | 0.038 | 3.052 | 0.122 | 0.038 | 3.052 | 0.032 | 2.223 | 0.024 |

## Sintesi

- varianti valutate: 6
- verdetto sprint: REJECTED
- n_trials_cumulative: 41
- n_trials usato dal DSR: 41
- PBO dello sprint: 0.743
- righe sigillate lette da questo run: 0

## Piste per una preregistrazione successiva

1. the selection does not survive CSCV: prefer fewer, pre-committed variants over a wider sweep
