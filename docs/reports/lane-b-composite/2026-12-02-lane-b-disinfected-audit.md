# Wave 4B Lane B composite audit

**Diagnostic decision** `KILL`. Lane B status is `REJECTED_TREE_INTEGRITY`.

A stop setting must pass every diagnostic gate under both stale penalties. Undefined gates fail.

## Inputs and method

The price CSV spans 2020-09-16 through 2025-08-20. The audit covers 2020-10-01 through 2025-08-14 inclusive across 1223 observed sessions per case. The no-stop, zero-penalty case first filled positions on the 2021-04-01 rebalance. Short history limits the 20-observation liquidity and 252-observation trailing return signals. The audit retains initial cash sessions.

Train (2020-10-01 through 2023-12-31), bear 2022, and validation (2024-01-01 through 2025-08-14) are historical slices of each continuous run. Quarterly selection uses the BL-726 weights and threshold with up to 15 selections, raw price ≥ $5, and a trailing 20-observation average raw dollar volume ≥ $2M. Portfolio and SPY marks use `Adj. Close`. Net returns include 20 bps per side of rebalance turnover and stop exits. Stops mark the breach close and put the slot in cash from the next session. The two stale-exit penalties apply after five missing sessions. Sizing is equal weight when slots fill at rebalance, subject to the backtester’s suspended-position rules.

SPY (`1072401`) has 1238 rows and 1238 valid adjusted closes in the CSV. The full window has 1223/1223 SPY quotes and 1223/1223 matched daily returns. The entry mark is 2020-09-30. Each slice fits its own intercept and beta using paired daily returns requiring adjacent session closes. Annual alpha is 252 × the daily intercept at a zero risk-free rate. Residual IR is annual alpha divided by annualized residual volatility. JSON also includes active IR, calculated on daily Lane B minus SPY returns.

Quarterly IC is Spearman correlation of composite scores with adjusted forward returns across liquid names with both endpoint closes, before the selection threshold and top-N cutoff. The final partial quarter contributes portfolio returns only. JSON includes each quarterly IC, standard t, and moving-block bootstrap t (two-quarter blocks, 2,000 draws, seed 42).

## Net results by window

| Stop | Stale penalty | Window | Sessions | Total | Annual | Sharpe | Max DD | SPY pairs | SPY total | Beta | Ann. alpha | Residual IR | IC mean (n) | IC block t |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| None | 0% | full | 1223 | 33.57% | 6.14% | 0.389 | 31.28% | 1223/1223 | 106.07% | 0.856 | -5.89% | -0.400 | 0.063 (18) | 1.927 |
| None | 0% | train | 817 | 26.56% | 7.54% | 0.481 | 20.09% | 817/817 | 49.05% | 0.718 | -0.92% | -0.066 | 0.047 (12) | 1.038 |
| None | 0% | bear_2022 | 251 | 9.84% | 9.88% | 0.525 | 15.32% | 251/251 | -18.17% | 0.826 | 26.24% | 2.351 | 0.102 (4) | 29.816 |
| None | 0% | validation | 406 | 5.54% | 3.40% | 0.258 | 31.28% | 406/406 | 38.25% | 1.136 | -18.14% | -1.201 | 0.093 (6) | 2.935 |
| None | -30% | full | 1223 | -48.84% | -12.90% | -0.372 | 60.37% | 1223/1223 | 106.07% | 0.902 | -24.77% | -1.143 | 0.063 (18) | 1.927 |
| None | -30% | train | 817 | -50.55% | -19.52% | -0.634 | 60.37% | 817/817 | 49.05% | 0.783 | -28.35% | -1.184 | 0.047 (12) | 1.038 |
| None | -30% | bear_2022 | 251 | -17.27% | -17.34% | -0.633 | 31.52% | 251/251 | -18.17% | 0.851 | -1.26% | -0.088 | 0.102 (4) | 29.816 |
| None | -30% | validation | 406 | 3.46% | 2.14% | 0.209 | 32.63% | 406/406 | 38.25% | 1.144 | -19.49% | -1.277 | 0.093 (6) | 2.935 |
| 5% | 0% | full | 1223 | 5.66% | 1.14% | 0.152 | 26.58% | 1223/1223 | 106.07% | 0.405 | -4.59% | -0.397 | 0.063 (18) | 1.927 |
| 5% | 0% | train | 817 | 12.04% | 3.57% | 0.334 | 17.02% | 817/817 | 49.05% | 0.420 | -1.45% | -0.134 | 0.047 (12) | 1.038 |
| 5% | 0% | bear_2022 | 251 | 10.01% | 10.06% | 0.652 | 13.19% | 251/251 | -18.17% | 0.472 | 19.10% | 1.541 | 0.102 (4) | 29.816 |
| 5% | 0% | validation | 406 | -5.69% | -3.57% | -0.177 | 26.58% | 406/406 | 38.25% | 0.376 | -10.69% | -0.824 | 0.093 (6) | 2.935 |
| 5% | -30% | full | 1223 | -54.14% | -14.84% | -0.639 | 57.71% | 1223/1223 | 106.07% | 0.440 | -20.77% | -1.051 | 0.063 (18) | 1.927 |
| 5% | -30% | train | 817 | -50.37% | -19.44% | -0.772 | 55.98% | 817/817 | 49.05% | 0.468 | -24.85% | -1.112 | 0.047 (12) | 1.038 |
| 5% | -30% | bear_2022 | 251 | -7.88% | -7.91% | -0.350 | 23.94% | 251/251 | -18.17% | 0.467 | 1.52% | 0.103 | 0.102 (4) | 29.816 |
| 5% | -30% | validation | 406 | -7.59% | -4.78% | -0.260 | 28.05% | 406/406 | 38.25% | 0.383 | -12.08% | -0.924 | 0.093 (6) | 2.935 |
| 15% | 0% | full | 1223 | 21.42% | 4.08% | 0.310 | 30.58% | 1223/1223 | 106.07% | 0.702 | -5.84% | -0.430 | 0.063 (18) | 1.927 |
| 15% | 0% | train | 817 | 23.75% | 6.79% | 0.473 | 17.47% | 817/817 | 49.05% | 0.612 | -0.47% | -0.036 | 0.047 (12) | 1.038 |
| 15% | 0% | bear_2022 | 251 | 9.20% | 9.23% | 0.530 | 15.48% | 251/251 | -18.17% | 0.683 | 22.70% | 1.834 | 0.102 (4) | 29.816 |
| 15% | 0% | validation | 406 | -1.88% | -1.17% | 0.048 | 30.58% | 406/406 | 38.25% | 0.886 | -18.14% | -1.292 | 0.093 (6) | 2.935 |
| 15% | -30% | full | 1223 | -51.55% | -13.87% | -0.472 | 59.59% | 1223/1223 | 106.07% | 0.740 | -23.79% | -1.135 | 0.063 (18) | 1.927 |
| 15% | -30% | train | 817 | -49.61% | -19.06% | -0.660 | 59.00% | 817/817 | 49.05% | 0.665 | -26.51% | -1.128 | 0.047 (12) | 1.038 |
| 15% | -30% | bear_2022 | 251 | -14.31% | -14.36% | -0.577 | 29.15% | 251/251 | -18.17% | 0.689 | -1.13% | -0.075 | 0.102 (4) | 29.816 |
| 15% | -30% | validation | 406 | -3.85% | -2.41% | -0.011 | 31.97% | 406/406 | 38.25% | 0.893 | -19.51% | -1.374 | 0.093 (6) | 2.935 |

## Diagnostic gates

| Stop | Stale penalty | Stale exits | Full alpha > 0 | Validation alpha > 0 | Bear Sharpe > 0 | Full IC > 0 | Haircut ICIR > 0.05 | Full IC block t > 2.5 |
|---|---|---:|:---:|:---:|:---:|:---:|:---:|:---:|
| None | 0% | 19 | fail | fail | pass | pass | pass | fail |
| None | -30% | 19 | fail | fail | fail | pass | pass | fail |
| 5% | 0% | 13 | fail | fail | pass | pass | pass | fail |
| 5% | -30% | 13 | fail | fail | fail | pass | pass | fail |
| 15% | 0% | 17 | fail | fail | pass | pass | pass | fail |
| 15% | -30% | 17 | fail | fail | fail | pass | pass | fail |

## Historical comparison

BL-727 recorded `REJECTED_TREE_INTEGRITY`. The comparison uses this audit’s 5% stop and 0% stale penalty. The window start, session construction, costs, liquidity, and causality rules all differ. [BL-727 source](2026-09-03-bl726-qualification.md)

| Window | Measure | BL-727 | Wave 4B |
|---|---|---:|---:|
| full | Sessions | 1078 | 1223 |
| full | Total | 115.65% | 5.66% |
| full | Annual | 19.68% | 1.14% |
| full | Sharpe | 1.429 | 0.152 |
| full | Max DD | 11.73% | 26.58% |
| bear_2022 | Sessions | 251 | 251 |
| bear_2022 | Total | 20.04% | 10.01% |
| bear_2022 | Annual | 20.13% | 10.06% |
| bear_2022 | Sharpe | 1.207 | 0.652 |
| bear_2022 | Max DD | 11.73% | 13.19% |

The archived IC proxy mean was -0.032. The quarterly cross-sectional mean is 0.063. BL-727 used its own portfolio returns as a factor proxy. Historic beta-adjusted alpha and residual IR were unavailable.

## Limitations and rerun

The bulk snapshot has date-level publication and restatement timestamps and incomplete as-filed history. Adjusted prices and the observed session calendar inherit vendor coverage and corporate action adjustments. IC omits missing endpoints, which can bias the estimate. Stale recovery is assumed. The close-only model omits overnight stop gaps, market impact, and terminal liquidation costs. The declared 40% volatility target has no sizing effect. The six settings share one historical sample. Formal BL-726 qualification requires a separate review.

From the repository root with the research dependencies installed.

```bash
unshare --user --map-root-user --net env -i PATH=/usr/bin:/bin \
  UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 UV_OFFLINE=1 \
  OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 POLARS_MAX_THREADS=4 \
  .venv/bin/python -m analytics.research.lane_b_audit
```

JSON includes CSV and source hashes, package versions and all six case summaries.
