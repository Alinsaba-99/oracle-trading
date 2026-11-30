# Oracle Data Sources — Coverage Matrix

> Aggiornato: 2026-07-31 (post BL-304: refresh perpetuo + sorgenti bloccate + TIER 8 indici/ETF)

## Coverage Reale del Data Lake

```
ASSET CLASS    TF     Stato      Copertura                Fonte
─────────────────────────────────────────────────────────────────────
FUTURES CME   1m     🟡 7gg      35 simboli (limite yahoo) yfinance
(35 simboli)  1h     ✅ 35/35    2024-03 → oggi (13.7K)   yfinance
              1d     ✅ 35/35    2000 → oggi (6.5K)       yfinance

FX majors     1m     ✅ 9/9      2003 → oggi (8.6M)       Dukascopy
+ crosses     1h     ✅ 19/19    2003 → oggi (140K)       Dukascopy
              4h     ✅ 17/17    2003 → oggi (37K)        Dukascopy
              1d     ✅ 23/23    2003 → oggi (7K)         Dukascopy

Crypto       1m     ✅ 2/2      BTC/ETH 2017 → (4.7M)    Binance REST
              1h     ✅ 4/4      BTC/ETH/SOL/BNB          Binance REST
              4h     ✅ 2/2      BTC/ETH                  Binance REST
              1d     ✅ 4/4      BTC/ETH/SOL/BNB          Binance REST

Indici       1d     ✅ 5/5      ^GSPC 1928→, ^DJI 1928→,  yfinance
(^GSPC ^NDX          ^NDX 1985→, ^RUT 1987→, ^VIX 1990→
^DJI ^RUT ^VIX) 1h  ✅ 4/4      730gg (2024-08→, limite   yfinance
                              yahoo) per GSPC/NDX/DJI/RUT

Equity/ETF   1d     ✅ 21       9 storici + 12 SPDR settori
                              (2000→; XLC 2018→, XBI 2006→) yfinance
              1h     ✅ 16       730gg (limite yahoo)      yfinance
              1m     🟡 IBKR TWS/Gateway (non attivo)    IBKR

Metalli FX    1m     ✅ XAU/XAG  2003 → oggi (7.9M)      Dukascopy
```

## 35 Futures CME Coperti (1h + 1d)

| Gruppo | Simboli |
|--------|---------|
| Index | ES, NQ, YM, RTY, MES, MNQ, MYM |
| Energy | CL, NG, RB, HO, MCL |
| Metals | GC, SI, HG, PL, PA, MGC |
| Rates | ZN, ZB, ZF, ZT |
| Grains | ZC, ZW, ZS, ZM, ZL |
| FX | 6E, 6J, 6B, 6A, 6C, 6N, 6S, M6E |

## Gap Residui (per parità col forex 1m dal 2003)

| Gap | Fonte necessaria | Costo | Stato |
|-----|-----------------|-------|-------|
| Futures 1m 2010+ | Databento free tier | 0$ (1GB/mese) | 🔴 serve API key |
| Futures 1m 2010+ | IBKR TWS/Gateway | 0$ (paper) | 🔴 serve login browser |
| Futures 1h pre-2024 | Databento / IBKR | 0$ | 🔴 come sopra |
| Equities 1m | Polygon | $29/mo | opzionale |

## Sorgenti bloccate (2026-07-31) — fuori dal piano live

| Fonte | Motivo | Workaround |
|-------|--------|------------|
| HistData | token flow rotto (404/HTML) | dati coperti da Dukascopy (1m/1h/1d) |
| Stooq | anti-bot JS challenge | dati coperti da yfinance (1d) |
| IBKR | TWS/Gateway non attivo | Databento quando c'è la key |
| Databento | serve `DATABENTO_API_KEY` | — |

Le relative entry in `data/lake/plans/backfill.conf` sono commentate
(section `BLOCKED`): il piano live (152 entry: dukascopy+yahoo+binance) è
interamente raggiungibile.

## Nota API Dukascopy jetta (lag bucket)

L'API `jetta.dukascopy.com/v1` serve SOLO bucket chiusi: il giorno/mese/anno
corrente risponde HTTP 400 ("From time is too late"). Conseguenze attese sul
refresh giornaliero (`scripts/refresh_lake.py`):

- 1m → dati fino a ieri
- 1h/4h → dati fino a fine mese precedente
- 1d → dati fino a fine anno precedente

Al rollover (1° del mese / 1° gennaio) il refresh riprende automaticamente
il bucket appena chiuso. L'adapter clampa il range ai bucket serviti
(`_clamp_bucket_range` in `market/ingestion/sources.py`); gli entry il cui
range è interamente nel bucket non servito vengono marcati `fresh` (già
aggiornati), non `failed`.

## Fonti e Rate Limits

| Fonte | Asset | TF | Profondità | Auth |
|-------|-------|----|-----------|------|
| **yfinance** | Futures, EQ, FX | 1h max 730gg; 1d max | 2000+ daily | nessuna |
| **Dukascopy** | FX 28 coppie, XAU/XAG | 1m/5m/15m/30m/1h/4h/1d | 2003+ | nessuna |
| **Binance REST** | Crypto spot | 1m..1d | 2017+ | nessuna |
| **Databento** | CME futures | 1m..1d | 2010+ (free 1GB/mo) | API key gratis |
| **IBKR REST** | Futures, EQ | 1m..1d | ~1 anno | login browser |
| **Stooq** | Futures | 1d | 1990+ | nessuna |
| **HistData** | FX | 1m..1d | 2003+ | nessuna |

`uv run --frozen python -m market.ingestion status` is the read-only
entry point for checking the lake inventory.

## Continuous Contracts

- Le serie yfinance (`ES=F`) sono **continuous proxy**: roll e adjustment
  fatti dal provider (documentato in provenance)
- `python -m market.ingestion.build_curated_contracts` consolida le partizioni Hive in
  `data/lake/curated/<SYMBOL>_<TF>.parquet` con validazione continuità
- Roll esplicito per contract month (ESU26→ESZ26): `market/roll.py`
  (serve dati per contract month da Databento)
