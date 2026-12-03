# G5 crypto discovery sprint - g5-crypto-discovery-sprint4

Contract: `oracle.g5.crypto.discovery-sprint.v1`  
Generated (UTC): 2026-12-02T22:52:00+00:00  
Code commit: `82e4f5c51f6a3d1dcb4e7f21ca6a6d46fa7f185e`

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
| S4-M1 | {'lookback_hours': 540.0} | 1.378 | 1.109 | - | -0.200 | -0.071 | 2.068 | 0.727 | -0.571 | 0.031 | 0.001 | 0.009 | 0.050 | 0.479 | 0.003 | 363.575 | 0.125 | - | - | - | REJECTED_IC |
| S4-M2 | {'lookback_hours': 720.0} | 1.313 | 1.083 | - | -0.195 | -0.598 | 1.851 | 0.849 | 0.122 | 0.028 | 0.001 | 0.010 | 0.050 | 0.487 | 0.004 | 311.400 | 0.107 | - | - | - | REJECTED_IC |
| S4-M3 | {'lookback_hours': 840.0} | 0.992 | 0.778 | - | -0.231 | -0.624 | 1.920 | 0.519 | 0.460 | 0.034 | 0.001 | 0.010 | 0.050 | 0.491 | 0.004 | 292.066 | 0.100 | - | - | - | REJECTED_IC |
| S4-B1 | {'lookback_hours': 720.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.873 | 1.314 | - | -0.168 | 1.316 | 0.775 | 1.164 | 2.417 | 0.037 | 0.004 | 0.011 | 0.050 | 0.581 | 0.007 | 748.364 | 0.256 | 1.000 | 35 | - | REJECTED_DRAWDOWN |
| S4-B2 | {'lookback_hours': 720.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.838 | 1.309 | - | -0.162 | 1.430 | 0.592 | 1.038 | 2.695 | 0.049 | 0.007 | 0.016 | 0.050 | 0.581 | 0.007 | 709.310 | 0.243 | 1.000 | 35 | - | REJECTED_DRAWDOWN |
| S4-B3 | {'lookback_hours': 540.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.931 | 1.326 | - | -0.173 | 1.440 | 0.648 | 0.876 | 2.872 | 0.054 | 0.005 | 0.015 | 0.050 | 0.577 | 0.007 | 805.278 | 0.276 | 1.000 | 35 | - | REJECTED_DRAWDOWN |

## Stage 1 IC

| hypothesis | mode | horizon (h) | IC selected | IC t selected | ICIR haircut | Linear IC | Linear IC t | Rank IC | Rank IC t | Price rank IC |
|---|---|---|---|---|---|---|---|---|---|---|
| S4-M1 | linear_ic | 168 | 0.037 | 2.348 | 0.093 | 0.037 | 2.348 | -0.001 | -0.080 | -0.003 |
| S4-M2 | linear_ic | 168 | 0.037 | 2.487 | 0.091 | 0.037 | 2.487 | -0.003 | -0.201 | -0.005 |
| S4-M3 | linear_ic | 168 | 0.038 | 2.450 | 0.093 | 0.038 | 2.450 | -0.001 | -0.059 | -0.003 |
| S4-B1 | linear_ic | 168 | 0.040 | 3.299 | 0.128 | 0.040 | 3.299 | 0.034 | 2.428 | 0.027 |
| S4-B2 | linear_ic | 168 | 0.040 | 3.299 | 0.128 | 0.040 | 3.299 | 0.034 | 2.428 | 0.027 |
| S4-B3 | linear_ic | 168 | 0.040 | 2.981 | 0.128 | 0.040 | 2.981 | 0.040 | 2.755 | 0.034 |

Ensemble: `SKIPPED_INSUFFICIENT_LEGS`.

## Diagnostic family correlations (equal variant average, including IC rejects)

| family | ts_mom_cs | vol_breakout_cs |
|---|---|---|
| ts_mom_cs | 1.000 | 0.512 |
| vol_breakout_cs | 0.512 | 1.000 |

## Sintesi

- varianti valutate: 6
- verdetto sprint: REJECTED
- n_trials_cumulative: 35
- n_trials usato dal DSR: 35
- PBO dello sprint: -
- righe sigillate lette da questo run: 0

## Piste per una preregistrazione successiva

1. cap the book with a regime cut and a drawdown brake before spending a new trial
2. identify whether price or future funding drives the failed IC screen. Use diagnostic returns to prioritize new signal evidence or lower execution costs
