# G5 crypto discovery sprint 1 — pre-registration

Frozen **before** the first run. Any later change is a new sprint with a new file,
a new manifest and a new trial counter, never an edit to this one.

| field | value |
|---|---|
| sprint id | `g5-crypto-discovery-sprint1` |
| registered (UTC) | 2026-12-01 |
| dataset | `crypto-perp-v1` (Binance Vision USD-M perpetuals) |
| discovery digest | `c5e77e8f1cd53489da4bae4cdcbe60d8ccaea8becbc28cc2b54ceefa195a2058` |
| holdout commitment | `84347dbdbd4262cbd9671b01fb1ece616da12704fe3dc8e41626a98f0e352e21` |
| discovery window | 2022-01-01 → 2025-06-30 UTC |
| sealed window | 2025-07-01 → 2026-11 (never read, never modelled) |
| survivorship status | `TOP_LIQUID_LISTING_AWARE_BASKET` |

## Why the holdout digest is written down but never opened

Whoever picks the threshold after seeing the score has not tested a strategy, they
have fitted a number. The commitment above is published so that the later, single
opening of the sealed window is checkable against it. It is a hash of bytes this
sprint does not read: `load_discovery_panel` refuses any path naming `holdout`,
refuses any row at or after the boundary, and a test perturbs the sealed bytes to
prove the refusal fires.

## Universe (fixed, declared by listing, no forward fill)

Listing floors come from the first observed bar in the pin, not from a memory of
Binance announcements. 13 of 16 assets are listed before the discovery start;
three enter mid-sample and are simply absent before that hour.

| symbol | first observation (UTC) |
|---|---|
| BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT, DOGEUSDT, ADAUSDT, AVAXUSDT, LINKUSDT, DOTUSDT, LTCUSDT, ATOMUSDT, NEARUSDT | 2022-01-01T00:00 |
| OPUSDT | 2022-06-01T08:00 |
| ARBUSDT | 2023-03-23T08:00 |
| SUIUSDT | 2023-05-03T16:00 |

## The five hypotheses (max two variants each, all counted)

**H1 — cross-sectional funding carry / crowding reversal (market neutral).**
Long the perps whose funding is low or negative (crowded shorts paying), short the
ones with extreme positive funding (leveraged longs paying). Rebalance 8h.
*Who loses:* the leveraged long that pays a rich rate to keep a basis trade open
and unwinds into the settlement. Variants: `carry_hours` 8 and 24.

**H2 — funding-filtered momentum (4h grid, daily rebalance).**
Risk-adjusted trend following on the liquid basket, with long entries vetoed when
funding sits in the top decile and shorts vetoed in the bottom decile.
*Who loses:* the late trend chaser who pays the crowd's carry to join a stale move.
Variants: `lookback_hours` 168 (1w) and 720 (30d).

**H3 — volume-shock reversal (liquidation proxy, 1h grid).**
A move beyond 3σ accompanied by a volume burst above 5× the median tends to snap
back once forced liquidations are done. Hold 6h, 4h rebalance.
*Who loses:* the forced deleverager selling into a thin book.
Variant: `shock_sigma` 3, `volume_mult` 5, `hold_hours` 6.

**H4 — regime-conditioned carry + momentum ensemble.**
Carry-weighted book in calm tape, momentum-weighted in a volatility shock. The
regime label is the *expanding* percentile of the basket's own realized vol: every
label at `t` uses data at or before `t`, so nothing is fitted on the sample it is
applied to. Variant: `calm_carry` 0.5, threshold 0.7.

**H5 — bounded GA refinement, only if H1–H4 clears Stage 1.**
At most four genes (carry / momentum / shock weights, momentum lookback), fitness =
2× net Sharpe, 25 evaluations, every individual registered. If no base family
clears Stage 1 the sprint records `SKIPPED_NO_BASE_SIGNAL` and runs no search: a
genetic algorithm over noise reports the noise it found.

## Cost models (frozen, symmetric, no post-result tuning)

| model | fee | slippage | funding |
|---|---|---|---|
| base | 4.5 bps | 1.5 bps | real, charged at each settlement |
| stress | 9.0 bps | 3.0 bps | real and **unchanged** |

The stress doubles execution friction and leaves the carry as it happened, so the
verdict separates "the edge is a fee illusion" from "the edge is a financing bet".

## Thresholds (frozen)

| stage | criterion |
|---|---|
| causality | past signal identical bit for bit when the future is shocked |
| IC | ICIR haircut > 0.05, block-bootstrap t > 2.5, mean IC > 0 |
| book | net Sharpe ≥ 0.50, MaxDD < 15%, positive in ≥ 3 calendar years |
| 2× stress | net Sharpe ≥ 0.25 and total return > 0 |
| DSR | ≥ 0.95 against the registry's real `n_trials_cumulative` |
| PBO | < 0.50 (CSCV, 8 splits) |

## Verdict vocabulary

`CANDIDATE_READY_FOR_HOLDOUT`, `REJECTED_CAUSALITY`, `REJECTED_IC`,
`REJECTED_COST_STRESS`, `REJECTED_DRAWDOWN`, `REJECTED_SHARPE`,
`REJECTED_REGIME_DECAY`, `REJECTED_DSR`, `REJECTED_DSR_UNMEASURED`,
`REJECTED_PBO`, `REJECTED_PBO_UNMEASURED`, `SKIPPED_NO_BASE_SIGNAL`.

An `UNMEASURED` statistic prints as `null`; it never prints as `0.0`.

## Trial budget, declared in advance

6 base variants + (25 GA individuals + 1 best-of-search, only if a base family clears
Stage 1). Every row is appended to `experiments/research_registry.db` with its
`n_trials_cumulative`, and the DSR is computed against the **budgeted ceiling**, not
against the count that happened to survive. A sprint that reports the winner's Sharpe
without this denominator is not reporting a sprint.

## What would make this sprint fail, stated now

Fee drag above the carry; turnover above the funding collected; an edge that lives in
2022 and dies in 2024–2025; or a signal that never clears Stage 1. Any of these
is a finding, and the report will name the one that happened rather than re-specify the
strategy until something passes.
