# G5 crypto discovery sprint - g5-crypto-discovery-sprint1

Contract: `oracle.g5.crypto.discovery-sprint.v1`  
Generated (UTC): 2026-12-01T19:25:51+00:00  
Code commit: `b8e5d36bfa2c805959cd10c3848fb1ea964cda69`

## Dataset

| field | value |
|---|---|
| discovery digest | `c5e77e8f1cd53489da4bae4cdcbe60d8ccaea8becbc28cc2b54ceefa195a2058` |
| holdout commitment | `84347dbdbd4262cbd9671b01fb1ece616da12704fe3dc8e41626a98f0e352e21` |
| survivorship | TOP_LIQUID_LISTING_AWARE_BASKET |
| symbols | 16 |
| bars | 463827 |
| settlements | 58115 |
| last discovery bar (UTC) | 2025-06-30T23:00:00+00:00 |
| sealed rows seen by this run | 0 |

## Hypotheses

| hypothesis | IC | IC t | Net Sharpe 1x | Net Sharpe 2x | MaxDD | 2022 | 2023 | 2024 | 2025-H1 | Funding share | Fee drag bps | DSR | PBO | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| g5-h1-crypto-funding-carry | -0.008 | -1.408 | - | - | - | - | - | - | - | - | - | - | - | REJECTED_IC |
| g5-h1-crypto-funding-carry | -0.010 | -2.149 | - | - | - | - | - | - | - | - | - | - | - | REJECTED_IC |
| g5-h2-crypto-funding-momentum | -0.000 | -0.052 | - | - | - | - | - | - | - | - | - | - | - | REJECTED_IC |
| g5-h2-crypto-funding-momentum | 0.012 | 1.495 | - | - | - | - | - | - | - | - | - | - | - | REJECTED_IC |
| g5-h3-crypto-shock-reversal | 0.004 | 0.557 | - | - | - | - | - | - | - | - | - | - | - | REJECTED_IC |
| g5-h4-crypto-regime-carry | -0.008 | -1.743 | - | - | - | - | - | - | - | - | - | - | - | REJECTED_IC |
| g5-h4-crypto-regime-carry | -0.011 | -2.600 | - | - | - | - | - | - | - | - | - | - | - | REJECTED_IC |

## Sintesi

- varianti valutate: 7
- verdetto sprint: REJECTED
- n_trials_cumulative: 7
- n_trials usato dal DSR: 7
- PBO dello sprint: -
- righe sigillate lette da questo run: 0

## Piste correttive (Sprint 2)

1. pre-register maker/limit entry and exit on a 1h grid, then re-run the IC screen: a taker-only book pays ~6 bps against ~1 bp of carry per settlement
