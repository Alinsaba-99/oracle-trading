# G5 crypto discovery sprint - g5-crypto-discovery-sprint2

Contract: `oracle.g5.crypto.discovery-sprint.v1`\
Generated (UTC): 2026-12-02T10:16:31+00:00\
Code commit: `0a2ed0f42c3d8e65960aa94e76db46e2e978573c`

## Dataset

| field | value |
|---|---|
| discovery digest | `c5e77e8f1cd53489da4bae4cdcbe60d8ccaea8becbc28cc2b54ceefa195a2058` |
| holdout commitment | `84347dbdbd4262cbd9671b01fb1ece616da12704fe3dc8e41626a98f0e352e21` |
| survivorship | TOP_LIQUID_LISTING_AWARE_BASKET |
| symbols | 16 |
| bars | 463827 |
| settlements | 58115 |
| mapped settlements (4h) | 58113 |
| pre-bar settlements (4h) | 2 |
| last discovery bar (UTC) | 2025-06-30T23:00:00+00:00 |
| sealed rows seen by this run | 0 |

## Hypotheses

Funding share = `sum(funding PnL) / sum(abs(price PnL) + abs(funding PnL))`. Fee drag includes slippage and is annualized.
Performance figures on a `REJECTED_IC` row are diagnostic only.

| hypothesis | variant | Net Sharpe 1x | Net Sharpe 2x | Taker diag | MaxDD | 2022 | 2023 | 2024 | 2025-H1 | Corr BTC | Mean net exp | Mean gross exp | Funding share | Fee drag bps | Turnover/day | DSR | DSR trials | PBO | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S2-M1 | {'lookback_hours': 720.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 0.432 | 0.194 | - | -0.208 | 0.222 | -0.001 | 1.185 | 0.337 | 0.008 | 0.002 | 0.560 | 0.002 | 313.398 | 0.143 | 0.788 | 21 | - | REJECTED_COST_STRESS |
| S2-M2 | {'lookback_hours': 1080.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 0.824 | 0.608 | - | -0.140 | 0.310 | 1.241 | 1.061 | 0.571 | 0.047 | 0.008 | 0.569 | 0.002 | 277.518 | 0.127 | 0.938 | 21 | - | REJECTED_DSR |
| S2-C1 | {'carry_hours': 72.0, 'vol_hours': 720.0} | 0.601 | 0.535 | 0.469 | -0.215 | -0.733 | 1.261 | 1.561 | 0.572 | 0.105 | 0.018 | 0.650 | 0.014 | 88.784 | 0.122 | - | - | - | REJECTED_IC |
| S2-C2 | {'carry_hours': 168.0, 'vol_hours': 720.0} | 0.531 | 0.493 | 0.455 | -0.240 | -0.584 | 0.636 | 1.935 | -0.068 | 0.134 | 0.021 | 0.682 | 0.015 | 50.214 | 0.069 | - | - | - | REJECTED_IC |
| S2-B1 | {'lookback_hours': 336.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 0.450 | -0.023 | - | -0.193 | 0.589 | -0.123 | 0.979 | 0.236 | 0.065 | 0.009 | 0.605 | 0.004 | 616.865 | 0.282 | - | - | - | REJECTED_IC |
| S2-B2 | {'lookback_hours': 720.0, 'vol_hours': 720.0, 'funding_hi': 0.9, 'funding_lo': 0.1} | 1.048 | 0.711 | - | -0.138 | 1.563 | -0.331 | 1.595 | 1.741 | 0.056 | 0.016 | 0.613 | 0.004 | 439.603 | 0.201 | 0.975 | 21 | - | REJECTED_PBO_UNMEASURED |
| S2-ENS | {} | 0.916 | 0.545 | - | -0.111 | 1.121 | -0.018 | 1.622 | 0.865 | 0.051 | 0.010 | 0.512 | 0.003 | 380.969 | 0.174 | 0.957 | 21 | - | REJECTED_PBO_UNMEASURED |

## Stage 1 IC

| hypothesis | mode | horizon (h) | IC selected | IC t selected | ICIR haircut | Linear IC | Linear IC t | Rank IC | Rank IC t | Price rank IC |
|---|---|---|---|---|---|---|---|---|---|---|
| S2-M1 | linear_ic | 168 | 0.072 | 3.465 | 0.165 | 0.072 | 3.465 | 0.029 | 1.393 | 0.025 |
| S2-M2 | linear_ic | 168 | 0.075 | 3.718 | 0.170 | 0.075 | 3.718 | 0.042 | 2.252 | 0.038 |
| S2-C1 | linear_ic | 168 | 0.020 | 0.798 | 0.052 | 0.020 | 0.798 | -0.015 | -0.618 | -0.030 |
| S2-C2 | linear_ic | 168 | 0.034 | 1.471 | 0.089 | 0.034 | 1.471 | -0.014 | -0.632 | -0.031 |
| S2-B1 | linear_ic | 168 | 0.047 | 2.030 | 0.113 | 0.047 | 2.030 | 0.042 | 1.902 | 0.036 |
| S2-B2 | linear_ic | 168 | 0.058 | 2.693 | 0.143 | 0.058 | 2.693 | 0.043 | 2.180 | 0.038 |
| S2-ENS | - | - | - | - | - | - | - | - | - | - |

Ensemble: `RAN`.

## Eligible ensemble legs

| family | funding_filtered_momentum_neutral | vol_breakout_cs |
|---|---|---|
| funding_filtered_momentum_neutral | 1.000 | 0.385 |
| vol_breakout_cs | 0.385 | 1.000 |

## Diagnostic family correlations (equal variant average, including IC rejects)

| family | funding_filtered_momentum_neutral | slow_funding_carry | vol_breakout_cs |
|---|---|---|---|
| funding_filtered_momentum_neutral | 1.000 | 0.126 | 0.365 |
| slow_funding_carry | 0.126 | 1.000 | 0.124 |
| vol_breakout_cs | 0.365 | 0.124 | 1.000 |

## Sintesi

- varianti valutate: 7
- verdetto sprint: REJECTED
- n_trials_cumulative: 21
- n_trials usato dal DSR: 21
- PBO dello sprint: -
- righe sigillate lette da questo run: 0

## Piste per una preregistrazione successiva

1. identify whether price or future funding drives the failed IC screen. Use diagnostic returns to prioritize new signal evidence or lower execution costs
2. separate gross edge from fee and slippage drag; validate passive execution on observed fills before relying on a maker cost assumption
