# FX/Gold Sprint 1 — DISCOVERY

**REJECTED_DISCOVERY** · Commit `bc90a040fa868cbad5ae13604212419ef3d30769` · DSR N=55 · Registry 47 → 55.

Dataset `fx-gold-v1`, 2004–2023 UTC; `holdout_files_opened=0`, `sealed_rows_seen=0`. This result does not authorize Holdout access or change operational gates.

| Hypothesis | Family | IC windows | Linear IC | Linear IC t | Rank IC | Gross Sharpe | Net Sharpe 1× | Net Sharpe 2× | Spread+slippage bps/yr (1×) | Swap bps/yr (1×) | Turnover/day | MaxDD 1× | Positive years (/20) | DSR (N=55) | PBO | Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| FX1-T1 | tsmom_vol_scaled | 1030 | 0.0022 | 0.1914 | 0.0040 | 0.2781 | -0.0568 | -0.2856 | 74.3092 | 195.3734 | 0.2020 | -0.2599 | 9 | 0.0004 | — | REJECTED_IC |
| FX1-T2 | tsmom_vol_scaled | 1018 | 0.0128 | 1.0496 | 0.0148 | 0.2723 | -0.0622 | -0.2788 | 47.4567 | 196.1664 | 0.1293 | -0.3718 | 10 | 0.0003 | — | REJECTED_IC |
| FX1-B1 | donchian_breakout_ts | 1036 | 0.0010 | 0.0900 | 0.0009 | 0.1924 | -0.3004 | -0.5789 | 191.4270 | 208.5582 | 0.5189 | -0.4441 | 4 | 0.0000 | — | REJECTED_IC |
| FX1-B2 | donchian_breakout_ts | 1030 | -0.0070 | -0.5920 | -0.0090 | 0.1594 | -0.2317 | -0.4986 | 121.4562 | 200.0983 | 0.3293 | -0.3837 | 6 | 0.0000 | — | REJECTED_IC |
| FX1-R1 | cs_fx_mean_reversion | 2595 | 0.0097 | 1.1784 | 0.0046 | -0.0084 | -0.7738 | — | 395.3092 | 212.3897 | 0.9970 | -0.7537 | 4 | 0.0000 | — | REJECTED_IC |
| FX1-R2 | cs_fx_mean_reversion | 2595 | 0.0004 | 0.0421 | 0.0012 | -0.0751 | -0.7248 | — | 301.4349 | 211.3408 | 0.7585 | -0.7090 | 2 | 0.0000 | — | REJECTED_IC |
| FX1-M1 | metals_fx_risk_rotation | 1020 | 0.0209 | 1.9597 | 0.0132 | 0.2454 | -0.2379 | -0.6193 | 144.4508 | 171.6639 | 0.3190 | -0.4955 | 7 | 0.0000 | — | REJECTED_IC |
| FX1-M2 | metals_fx_risk_rotation | 1010 | 0.0015 | 0.1310 | -0.0039 | 0.3996 | -0.0146 | -0.3340 | 97.0848 | 174.2675 | 0.2149 | -0.4281 | 8 | 0.0008 | — | REJECTED_IC |

IC rejects have diagnostic PnL/costs/DSR only; they do not enter Stage 2 or CSCV. CSCV uses 16 contiguous equal trading-day blocks of the common net 1× series; it drops the oldest remainder and requires at least four distinct Stage 1 paths. PBO is conditional on that screen; `—` means unmeasured.

DSR Sharpe-variance estimator: max(ddof=1 annualized net Sharpe variance of all eight FX books, 252/T). The prior 47 attempts count toward N but do not supply comparable FX Sharpes.

Costs: separately annualized spread/commission/slippage and symmetric rollover (prudential financing upper bound for this model, not a guaranteed broker bound). Stress reprices the same lots at 2× execution costs and 1.5× rollover.

| Variant | Spread+slippage bps/yr (2×) | Swap bps/yr (1.5×) |
| --- | --- | --- |
| FX1-T1 | 148.6184 | 293.0600 |
| FX1-T2 | 94.9133 | 294.2495 |
| FX1-B1 | 382.8541 | 312.8373 |
| FX1-B2 | 242.9125 | 300.1474 |
| FX1-R1 | 790.6185 | 318.5845 |
| FX1-R2 | 602.8698 | 317.0112 |
| FX1-M1 | 288.9015 | 257.4958 |
| FX1-M2 | 194.1697 | 261.4012 |

