# G5 crypto discovery sprint - g5-crypto-discovery-sprint1-bis

Contract: `oracle.g5.crypto.discovery-sprint.v1`
Generated (UTC): 2026-12-01T20:57:56+00:00
Code commit: `41ee7e0799064b7e4a602ff78a79c66da64d4caa`

## Dataset

| field | value |
|---|---|
| discovery digest | `c5e77e8f1cd53489da4bae4cdcbe60d8ccaea8becbc28cc2b54ceefa195a2058` |
| holdout commitment | `84347dbdbd4262cbd9671b01fb1ece616da12704fe3dc8e41626a98f0e352e21` |
| survivorship | TOP_LIQUID_LISTING_AWARE_BASKET |
| symbols | 16 |
| bars | 463827 |
| settlements | 58115 |
| mapped settlements (1h) | 58113 |
| pre-bar settlements | 2 |
| absolute funding (1h) | 6.77504217 |
| last discovery bar (UTC) | 2025-06-30T23:00:00+00:00 |
| sealed rows seen by this run | 0 |

## Hypotheses

Funding share = `sum(funding PnL) / sum(abs(price PnL) + abs(funding PnL))`. Fee drag includes slippage and is annualized.
Performance figures on a `REJECTED_IC` row are diagnostic only.

| hypothesis | variant | IC total | IC price | IC t | Net Sharpe 1x | Net Sharpe 2x | MaxDD | 2022 | 2023 | 2024 | 2025-H1 | Funding share | Fee drag bps | Turnover/day | DSR | PBO | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| g5-h1-crypto-funding-carry-8h | {'carry_hours': 8.0} | -0.002 | -0.007 | -0.531 | -1.620 | -4.196 | -0.637 | -1.389 | -2.114 | -1.307 | -1.788 | 0.009 | 4270.913 | 1.950 | - | - | REJECTED_IC |
| g5-h1-crypto-funding-carry-24h | {'carry_hours': 24.0} | 0.001 | -0.007 | 0.099 | -0.302 | -1.133 | -0.410 | -1.204 | 0.104 | 0.214 | 0.044 | 0.008 | 1378.724 | 0.630 | - | - | REJECTED_IC |
| g5-h2-crypto-funding-momentum | {'lookback_hours': 168.0} | -0.008 | -0.009 | -0.976 | 0.645 | 0.084 | -0.215 | 2.425 | -0.516 | 1.141 | -1.766 | 0.002 | 900.612 | 0.411 | - | - | REJECTED_IC |
| g5-h2-crypto-funding-momentum | {'lookback_hours': 720.0} | 0.001 | -0.000 | 0.162 | 0.996 | 0.630 | -0.179 | 0.750 | 0.541 | 2.016 | 0.454 | 0.002 | 597.614 | 0.273 | - | - | REJECTED_IC |
| g5-h3-crypto-shock-reversal | {'shock_sigma': 3.0, 'volume_mult': 5.0, 'hold_hours': 6.0} | 0.005 | 0.004 | 0.630 | -1.162 | -1.827 | -0.556 | -0.586 | -0.393 | -1.284 | -3.495 | 0.002 | 1154.531 | 0.527 | - | - | REJECTED_IC |
| g5-h4-crypto-regime-carry | {'calm_carry': 0.7} | 0.001 | -0.006 | 0.181 | 0.477 | -0.216 | -0.218 | 0.083 | 0.492 | 1.136 | 0.016 | 0.014 | 1165.687 | 0.532 | - | - | REJECTED_IC |
| g5-h4-crypto-regime-carry | {'calm_carry': 0.8} | 0.001 | -0.006 | 0.137 | 0.287 | -0.430 | -0.258 | -0.161 | 0.488 | 0.783 | -0.093 | 0.014 | 1208.904 | 0.552 | - | - | REJECTED_IC |
| H5 bounded_ga | - | - | - | - | - | - | - | - | - | - | - | - | - | - | - | - | SKIPPED_NO_BASE_SIGNAL |

## Sintesi

- varianti valutate: 7
- verdetto sprint: REJECTED
- n_trials_cumulative: 14
- n_trials usato dal DSR: 14
- PBO dello sprint: -
- righe sigillate lette da questo run: 0

## Piste correttive (Sprint 2)

1. identify whether price or future funding drives the failed rank screen. Use diagnostic returns to prioritize new signal evidence or lower execution costs
