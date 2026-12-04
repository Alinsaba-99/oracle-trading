# FX/Gold Sprint 1 — read-only DISCOVERY micro-audit

Commit `bc90a040fa868cbad5ae13604212419ef3d30769`; registry SHA-256 before and after audit `6881e95c4db9de05e295f023df71381617c9f533ec0a2368c3eca81aae439f9c`. Zero extra trials. Tables use the existing executed inventory without loading data again or evaluating any new signal.

## Variant correlations

Pearson on paired 1× net returns per session. Windows include warm-up. IC rejects are diagnostic only; `—` means undefined.

| Pearson r | FX1-T1 | FX1-T2 | FX1-B1 | FX1-B2 | FX1-R1 | FX1-R2 | FX1-M1 | FX1-M2 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| FX1-T1 | 1.000 | 0.749 | 0.503 | 0.774 | -0.197 | -0.271 | 0.311 | 0.405 |
| FX1-T2 | 0.749 | 1.000 | 0.387 | 0.587 | -0.154 | -0.225 | 0.210 | 0.252 |
| FX1-B1 | 0.503 | 0.387 | 1.000 | 0.789 | -0.482 | -0.627 | 0.461 | 0.331 |
| FX1-B2 | 0.774 | 0.587 | 0.789 | 1.000 | -0.324 | -0.448 | 0.456 | 0.468 |
| FX1-R1 | -0.197 | -0.154 | -0.482 | -0.324 | 1.000 | 0.707 | -0.183 | -0.139 |
| FX1-R2 | -0.271 | -0.225 | -0.627 | -0.448 | 0.707 | 1.000 | -0.269 | -0.186 |
| FX1-M1 | 0.311 | 0.210 | 0.461 | 0.456 | -0.183 | -0.269 | 1.000 | 0.531 |
| FX1-M2 | 0.405 | 0.252 | 0.331 | 0.468 | -0.139 | -0.186 | 0.531 | 1.000 |

## Family correlations

Arithmetic mean of the two standalone series per family; descriptive proxy only, not a portfolio trial and not a selection rule.

| Pearson r | tsmom_vol_scaled | donchian_breakout_ts | cs_fx_mean_reversion | metals_fx_risk_rotation |
| --- | --- | --- | --- | --- |
| tsmom_vol_scaled | 1.000 | 0.638 | -0.246 | 0.360 |
| donchian_breakout_ts | 0.638 | 1.000 | -0.538 | 0.519 |
| cs_fx_mean_reversion | -0.246 | -0.538 | 1.000 | -0.240 |
| metals_fx_risk_rotation | 0.360 | 0.519 | -0.240 | 1.000 |

## Macro regimes — Stage 2 entrants only

1× net, calendar ranges inclusive; MaxDD on 4h marks.

No Stage 2 entrants; regime metrics were not evaluated.

## Prop stress — existing inventory replayed on 1h DISCOVERY closes

No resizing or optimization. Cumulative net PnL and worst loss from fixed 00:00 UTC equity within a reset day, including base costs. Empty quote days are excluded from breach counts. Uses closed observations and stale marks across gaps; neither intrahour extrema nor broker qualification. IC rejects are diagnostic. Missing/held counts are symbol-hours during hours with at least one quote. Loss breaches are observed counts, not proof that a stale mark avoided a breach.

| Variant | Stage | Shock | PnL 1× | Worst daily DD (1h) | Missing/held |
| --- | --- | --- | --- | --- | --- |
| FX1-T1 | IC reject; diagnostic | GFC | 8.80% | -2.22% | 16 / 7093 |
| FX1-T1 | IC reject; diagnostic | SNB / USDCHF | -2.65% | -2.84% | 2 / 312 |
| FX1-T1 | IC reject; diagnostic | Brexit | 2.94% | -0.01% | 0 / 273 |
| FX1-T1 | IC reject; diagnostic | COVID | 5.75% | -2.53% | 46 / 6903 |
| FX1-T2 | IC reject; diagnostic | GFC | 8.21% | -2.42% | 16 / 7137 |
| FX1-T2 | IC reject; diagnostic | SNB / USDCHF | -3.01% | -3.24% | 2 / 312 |
| FX1-T2 | IC reject; diagnostic | Brexit | 1.52% | -0.07% | 0 / 273 |
| FX1-T2 | IC reject; diagnostic | COVID | 1.36% | -2.88% | 46 / 6903 |
| FX1-B1 | IC reject; diagnostic | GFC | 5.94% | -2.30% | 10 / 5790 |
| FX1-B1 | IC reject; diagnostic | SNB / USDCHF | -0.74% | -1.28% | 2 / 264 |
| FX1-B1 | IC reject; diagnostic | Brexit | -0.43% | -1.49% | 0 / 150 |
| FX1-B1 | IC reject; diagnostic | COVID | 6.66% | -2.30% | 36 / 5207 |
| FX1-B2 | IC reject; diagnostic | GFC | 7.37% | -2.32% | 13 / 6588 |
| FX1-B2 | IC reject; diagnostic | SNB / USDCHF | -1.21% | -1.82% | 2 / 288 |
| FX1-B2 | IC reject; diagnostic | Brexit | 1.65% | -0.04% | 0 / 128 |
| FX1-B2 | IC reject; diagnostic | COVID | 6.16% | -2.14% | 36 / 5475 |
| FX1-R1 | IC reject; diagnostic | GFC | -0.94% | -2.58% | 16 / 6710 |
| FX1-R1 | IC reject; diagnostic | SNB / USDCHF | 1.22% | -0.00% | 2 / 289 |
| FX1-R1 | IC reject; diagnostic | Brexit | 0.31% | -0.01% | 0 / 231 |
| FX1-R1 | IC reject; diagnostic | COVID | -11.10% | -4.82% | 31 / 4269 |
| FX1-R2 | IC reject; diagnostic | GFC | -3.85% | -2.20% | 16 / 6683 |
| FX1-R2 | IC reject; diagnostic | SNB / USDCHF | 0.12% | -0.20% | 2 / 289 |
| FX1-R2 | IC reject; diagnostic | Brexit | 4.50% | -0.01% | 0 / 231 |
| FX1-R2 | IC reject; diagnostic | COVID | -9.00% | -5.50% | 30 / 4269 |
| FX1-M1 | IC reject; diagnostic | GFC | 5.34% | -2.12% | 16 / 4392 |
| FX1-M1 | IC reject; diagnostic | SNB / USDCHF | -3.06% | -3.58% | 1 / 96 |
| FX1-M1 | IC reject; diagnostic | Brexit | 0.15% | -1.07% | 0 / 63 |
| FX1-M1 | IC reject; diagnostic | COVID | 4.96% | -1.59% | 46 / 4248 |
| FX1-M2 | IC reject; diagnostic | GFC | 4.94% | -1.92% | 16 / 4392 |
| FX1-M2 | IC reject; diagnostic | SNB / USDCHF | -3.76% | -4.23% | 1 / 49 |
| FX1-M2 | IC reject; diagnostic | Brexit | 1.69% | -0.01% | 0 / 168 |
| FX1-M2 | IC reject; diagnostic | COVID | 4.68% | -1.38% | 46 / 4248 |

| Variant | Stage | UTC days observed | Days DD ≤ −3% | Days DD ≤ −5% | Days with a missing held mark | Missing/held symbol-hours |
| --- | --- | --- | --- | --- | --- | --- |
| FX1-T1 | IC reject; diagnostic | 6257 | 1 | 0 | 3858 | 10837 / 1600925 |
| FX1-T2 | IC reject; diagnostic | 6257 | 2 | 0 | 3750 | 10499 / 1582548 |
| FX1-B1 | IC reject; diagnostic | 6257 | 0 | 0 | 3434 | 8565 / 1261307 |
| FX1-B2 | IC reject; diagnostic | 6257 | 1 | 0 | 3423 | 8429 / 1231936 |
| FX1-R1 | IC reject; diagnostic | 6257 | 1 | 0 | 3796 | 10550 / 1536031 |
| FX1-R2 | IC reject; diagnostic | 6257 | 1 | 1 | 3792 | 10514 / 1535813 |
| FX1-M1 | IC reject; diagnostic | 6257 | 3 | 0 | 3529 | 7235 / 696307 |
| FX1-M2 | IC reject; diagnostic | 6257 | 3 | 0 | 3504 | 7261 / 702243 |

