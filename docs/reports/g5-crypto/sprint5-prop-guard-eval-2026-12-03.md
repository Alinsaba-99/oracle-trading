# G5-PROP-GUARD-V1 — S5-B5 (solo DISCOVERY)

> Simulazione di ricerca, non termini verificati né autorizzazione a operare. Il verdetto alpha Sprint 5 `REJECTED_PBO` resta invariato.

## Provenienza e perimetro

- Branch `research/g5-profit-engine-v1`, base `5b35620c4f29883f09ea60c5e1adadb52c8cabe7`; data UTC `2026-12-03`. Si vedano gli hash del codice e dei profili nel JSON.
- `crypto-perp-v3` / `ba88bc245d4ef1ae817200479f4180a15d0a57a4436b0128de79e81ef635ebb8`: 120 parquet DISCOVERY verificati prima del decode; 2,135,623 klines 1h e 273,781 settlement; `2020-10-01T00:00:00+00:00` → `2025-06-30T23:00:00+00:00`.
- `HOLDOUT_START=2025-07-01T00:00:00+00:00` esclusivo: 0 file Holdout aperti, 0 righe lette. La barra aperta alle 23:00 del 30/06 può chiudere al confine; non usa klines successive.
- Registro SQLite `mode=ro&immutable=1`: 41 → 41 trial alpha; SHA-256 prima `fcc3588d3c567b1a2fad747bdccad30ee4b56b954def9a09e260b654d6ea242c`, dopo `fcc3588d3c567b1a2fad747bdccad30ee4b56b954def9a09e260b654d6ea242c`. Nessun grid search, nuovo trial o servizio live.

## 1. Impatto dei guardrail

Raw e Guard principali usano gli stessi target frozen e lo stesso ledger 1h; Raw non usa il filtro nozionali né l'overlay. Il confronto isola l'overlay usando $100k senza floor in entrambi i casi. Il controllo `simulate_crypto` usa la convenzione Sprint 5 (ritorni ponderati e fee su Δpesi), non i fill e gli importi del ledger: non va confuso con il Raw intraday comparabile.

| Libro | Costi | Net Sharpe | CAGR | Vol ann. | MaxDD | Max peso (sizing) | Max peso (mark 1h) | Max gross / abs net (sizing) | LUNA / portafoglio (8–15 mag) | Worst DD 4h | Worst DD 1h | Giorni ≤−3%/≤−5% (1h) | Giorni 1h completi | Soft stop | QDay strict/senza 5% | Sharpe 2020/21/22/23/24/25-H1 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S5-B5 Raw | 1× | 2.045 | 19.931% | 9.088% | -11.677% | 29.482% | 29.553% | 197.899% / 9.422% | -3.888% / -3.949% | -5.398% | -6.891% | 12/4 | 583/1734 | 0 | 36/1703 | 2.533 / 3.758 / 1.987 / 0.797 / 1.221 / 2.651 |
| S5-B5 + Prop Guard (no floor) | 1× | 2.147 | 19.738% | 8.561% | -11.728% | 5.995% | 7.483% | 148.838% / 4.996% | 0.150% / -0.367% | -3.105% | -4.969% | 10/0 | 1340/1734 | 2 | 33/1702 | 2.718 / 4.009 / 2.384 / 0.549 / 1.280 / 2.576 |
| S5-B5 + Prop Guard | 1× | 2.148 | 19.744% | 8.561% | -11.726% | 5.995% | 7.484% | 148.838% / 4.996% | 0.150% / -0.367% | -3.106% | -4.969% | 10/0 | 1340/1734 | 2 | 33/1702 | 2.718 / 4.008 / 2.385 / 0.551 / 1.281 / 2.577 |
| S5-B5 Raw | 2× | 1.511 | 14.293% | 9.114% | -12.424% | 29.526% | 29.597% | 198.001% / 9.422% | -3.892% / -4.021% | -5.465% | -6.958% | 12/4 | 583/1734 | 0 | 37/1703 | 2.122 / 3.402 / 1.477 / 0.146 / 0.597 / 2.013 |
| S5-B5 + Prop Guard (no floor) | 2× | 1.590 | 14.175% | 8.569% | -12.450% | 5.989% | 7.468% | 148.624% / 4.991% | 0.150% / -0.432% | -3.163% | -4.969% | 10/0 | 1340/1734 | 2 | 34/1702 | 2.242 / 3.653 / 1.829 / -0.122 / 0.653 / 1.925 |
| S5-B5 + Prop Guard | 2× | 1.591 | 14.181% | 8.569% | -12.448% | 5.989% | 7.470% | 148.624% / 4.991% | 0.150% / -0.432% | -3.164% | -4.968% | 10/0 | 1340/1734 | 2 | 34/1702 | 2.242 / 3.652 / 1.830 / -0.120 / 0.653 / 1.926 |

| Controllo frozen ufficiale | Net Sharpe | CAGR | Vol ann. | MaxDD | Max peso | Barre nette | Sharpe 2020/21/22/23/24/25-H1 |
|---|---|---|---|---|---|---|---|
| Raw 1×, `simulate_crypto` | 1.951 | 18.722% | 9.008% | -11.458% | 28.983% | 10399 | 2.701 / 4.006 / 1.349 / 0.806 / 1.202 / 2.685 |
| Raw 2×, `simulate_crypto` | 1.424 | 13.252% | 9.032% | -12.178% | 28.983% | 10399 | 2.288 / 3.645 / 0.870 / 0.152 / 0.583 / 2.057 |

- S5-B5 Raw 1×: solo giorni completi, peggior 1h -6.891%, ≤−3%/≤−5% 7/3; date ≤−5%: 2020-11-06, 2020-11-07, 2022-05-11, 2023-07-13; eccezioni alla proiezione dei cap 0; uscite di rischio in attesa al cutoff: AGIXUSDT, EOSUSDT, FTMUSDT, LUNAUSDT, MATICUSDT, RNDRUSDT, WAVESUSDT; barre LUNA 4h con esposizione non completamente osservata 20 (subtotale osservato -3.889%).
- S5-B5 + Prop Guard (no floor) 1×: solo giorni completi, peggior 1h -4.969%, ≤−3%/≤−5% 10/0; date ≤−5%: nessuna; eccezioni alla proiezione dei cap 2334; uscite di rischio in attesa al cutoff: AGIXUSDT, EOSUSDT, FTMUSDT, MATICUSDT, RNDRUSDT, WAVESUSDT; barre LUNA 4h con esposizione non completamente osservata 0 (subtotale osservato 0.150%).
- S5-B5 + Prop Guard 1×: solo giorni completi, peggior 1h -4.969%, ≤−3%/≤−5% 10/0; date ≤−5%: nessuna; eccezioni alla proiezione dei cap 2334; uscite di rischio in attesa al cutoff: AGIXUSDT, EOSUSDT, FTMUSDT, MATICUSDT, RNDRUSDT, WAVESUSDT; barre LUNA 4h con esposizione non completamente osservata 0 (subtotale osservato 0.150%).
- S5-B5 Raw 2×: solo giorni completi, peggior 1h -6.958%, ≤−3%/≤−5% 7/3; date ≤−5%: 2020-11-06, 2020-11-07, 2022-05-11, 2023-07-13; eccezioni alla proiezione dei cap 0; uscite di rischio in attesa al cutoff: AGIXUSDT, EOSUSDT, FTMUSDT, LUNAUSDT, MATICUSDT, RNDRUSDT, WAVESUSDT; barre LUNA 4h con esposizione non completamente osservata 20 (subtotale osservato -3.892%).
- S5-B5 + Prop Guard (no floor) 2×: solo giorni completi, peggior 1h -4.969%, ≤−3%/≤−5% 10/0; date ≤−5%: nessuna; eccezioni alla proiezione dei cap 2334; uscite di rischio in attesa al cutoff: AGIXUSDT, EOSUSDT, FTMUSDT, MATICUSDT, RNDRUSDT, WAVESUSDT; barre LUNA 4h con esposizione non completamente osservata 0 (subtotale osservato 0.150%).
- S5-B5 + Prop Guard 2×: solo giorni completi, peggior 1h -4.968%, ≤−3%/≤−5% 10/0; date ≤−5%: nessuna; eccezioni alla proiezione dei cap 2334; uscite di rischio in attesa al cutoff: AGIXUSDT, EOSUSDT, FTMUSDT, MATICUSDT, RNDRUSDT, WAVESUSDT; barre LUNA 4h con esposizione non completamente osservata 0 (subtotale osservato 0.150%).

- Sharpe e volatilità: rendimenti netti 4h e 2.190 barre/anno. CAGR sul tempo calendario; MaxDD su equity di chiusura 4h. DD 4h/1h relativo al NAV di reset 00:00 UTC. LUNA è somma di contributi netti per barra sul NAV pre-bar; portafoglio geometrico, UTC 8–15 maggio 2022 inclusi. Il totale modello include last mark dove manca evidenza.
- Caps a ogni sizing 4h con informazioni chiuse, inclusa vol 30d (almeno 60 return 4h) riscalata a 1d; redistribuzione proporzionale a parità di segno. Il peso può derivare tra sizing; assenza di prezzo lascia lotti non eseguibili e può rendere il cap non eseguibile. Gli ingressi zombie e i crash trailing 24h si bloccano per 42 barre. Solo il rebalance giornaliero congelato può aggiungere posizioni; i controlli a 4h tra i rebalance possono solo ridurle. Se non c'è una quotazione per un'uscita forzata, la posizione resta esposta fino al prossimo close quotabile.
- Stop: al close 1h ≤−2,5% si richiede il flat; si esce al prossimo close quotabile di ciascuna posizione, con fee+slippage pari a 16 bps (2× il base, anche nel caso stress), senza rientri fino al nuovo giorno UTC. I low dei long e gli high degli short possono non essere simultanei: sono uno stress, non un fill né un limite garantito. Dati mancanti: ultimo mark, settlement noti, flag incompleto; i giorni parziali entrano nella serie modellata ma non certificano assenza di breach.

## 2. Historical rolling-start — $100k con floor

1704 start giornalieri da `2020-10-31` (prima esposizione frozen disponibile dopo il warm-up) a `2025-06-30`. Le fasi ripartono da nominale il giorno dopo il pass; deadline per fase da profilo. Censura a fine campione, non fallimento osservato. Breakdown esclusivo: daily / max / simultanei / timeout. Blocchi a target (solo non-passati): QDay / consistenza / entrambi, anche in giorni diversi. P2 è condizionato all'ingresso nella fase.

| Costi | Modalità | Start | Pass P1 | Pass P2 cond. | Pass totale | Mediana gg P1/P2/tot. | Fallimenti P1 | Fallimenti P2 | Censure P1/P2 | Blocchi P1 a target | Blocchi P2 a target | Start con telemetria incompleta |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1× | `strict_hyro` | 1704 | 1258/1704 (73.826%) | 962/1258 (76.471%) | 56.455% | 255.0/242.0/494.0 | 0/10/0/268 | 0/4/0/5 | 168/287 | 192/0/0 | 5/0/0 | 1575 |
| 1× | `no_qday_constraint` | 1704 | 1450/1704 (85.094%) | 1089/1450 (75.103%) | 63.908% | 160.0/68.0/269.0 | 0/10/0/76 | 0/19/0/52 | 168/290 | 0/0/0 | 0/0/0 | 1436 |
| 2× | `strict_hyro` | 1704 | 830/1704 (48.709%) | 465/830 (56.024%) | 27.289% | 258.0/245.0/529.0 | 0/17/0/569 | 0/125/0/126 | 288/114 | 263/0/0 | 105/0/0 | 1568 |
| 2× | `no_qday_constraint` | 1704 | 1093/1704 (64.143%) | 851/1093 (77.859%) | 49.941% | 172.0/79.0/314.0 | 0/17/0/306 | 0/84/0/44 | 288/114 | 0/0/0 | 0/0/0 | 1455 |

**QDay**: almeno un frammento FIFO chiuso nello stesso giorno, con |PnL netto| ≥1% del nozionale d'ingresso e ≥5% del NAV d'ingresso sullo stesso frammento. Sono incluse le perdite (come da specifica); non è una verifica delle regole commerciali. `no_qday_constraint` rimuove soltanto il 5%, non i quattro giorni o il PnL. La consistenza EOD è miglior giorno positivo / profitto netto della fase; frammenti precedenti alla fase esclusi per età di calendario.

## 3. Block-bootstrap Monte Carlo — $100k con floor

10,000 path comuni, blocchi stazionari circolari con media 8 giorni, seed 42, al più 365 giorni dall'avvio di P1 (non 365 aggiuntivi dopo il pass). Haircut toglie una quota della media netta giornaliera positiva a rendimento e worst case lasciando invariata la volatilità giornaliera e i QDay osservati. Non è una validazione live e non ricostruisce i trade ai confini dei blocchi. La SE misura solo il rumore Monte Carlo condizionato alla serie campionata, non incertezza di modello o dei termini della firma.

| Costi | Haircut | Modalità | P(P1) | P(P2│P1) | P(funded) | P(≥1 payout) | Gg al 1° payout | E[n payout│funded] | E[payout netti│funded] | E[refund│funded] | EV | SE Monte Carlo EV | ROI fee | P(3 fail) | p95 fee→funded | Path con telemetria incompleta |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1× | 0% | `strict_hyro` | 77.490% | 22.790% | 17.660% | 6.020% | 325.5 | 0.461 | $1,836.84 | $197.37 | −$219.76 | $15.53 | -37.955% | 55.825% | $9,264.00 | 9990 |
| 1× | 0% | `no_qday_constraint` | 90.520% | 81.352% | 73.640% | 48.700% | 267.0 | 1.228 | $4,886.20 | $382.91 | $3,301.17 | $48.62 | 570.151% | 1.832% | $1,737.00 | 9990 |
| 1× | 20% | `strict_hyro` | 69.510% | 18.515% | 12.870% | 3.660% | 327.0 | 0.371 | $1,474.06 | $164.66 | −$368.10 | $11.69 | -63.575% | 66.146% | $12,738.00 | 9983 |
| 1× | 20% | `no_qday_constraint` | 81.930% | 72.635% | 59.510% | 32.760% | 278.0 | 0.903 | $3,593.39 | $318.74 | $1,749.11 | $38.55 | 302.091% | 6.638% | $2,316.00 | 9983 |
| 1× | 30% | `strict_hyro` | 64.270% | 16.508% | 10.610% | 2.720% | 327.5 | 0.319 | $1,268.16 | $148.43 | −$428.70 | $9.60 | -74.041% | 71.428% | $15,633.00 | 9982 |
| 1× | 30% | `no_qday_constraint` | 76.310% | 67.842% | 51.770% | 25.790% | 281.0 | 0.784 | $3,118.67 | $288.44 | $1,184.86 | $34.02 | 204.639% | 11.219% | $2,895.00 | 9981 |
| 1× | 40% | `strict_hyro` | 58.150% | 14.738% | 8.570% | 1.890% | 327.0 | 0.266 | $1,057.79 | $127.69 | −$477.40 | $7.77 | -82.453% | 76.430% | $19,686.00 | 9979 |
| 1× | 40% | `no_qday_constraint` | 69.570% | 62.671% | 43.600% | 19.870% | 285.0 | 0.672 | $2,676.68 | $263.87 | $703.08 | $28.72 | 121.430% | 17.941% | $3,474.00 | 9978 |
| 2× | 0% | `strict_hyro` | 67.710% | 18.387% | 12.450% | 3.210% | 329.0 | 0.329 | $1,307.52 | $149.28 | −$397.63 | $10.64 | -68.675% | 67.107% | $13,317.00 | 9983 |
| 2× | 0% | `no_qday_constraint` | 78.740% | 69.761% | 54.930% | 28.700% | 280.0 | 0.835 | $3,325.36 | $302.52 | $1,413.79 | $35.98 | 244.179% | 9.155% | $2,316.00 | 9982 |
| 2× | 20% | `strict_hyro` | 58.880% | 15.217% | 8.960% | 1.940% | 332.0 | 0.267 | $1,061.77 | $125.36 | −$472.63 | $8.06 | -81.629% | 75.457% | $18,528.00 | 9978 |
| 2× | 20% | `no_qday_constraint` | 69.170% | 62.137% | 42.980% | 19.480% | 285.0 | 0.670 | $2,666.85 | $262.42 | $680.00 | $28.55 | 117.444% | 18.539% | $3,474.00 | 9978 |
| 2× | 30% | `strict_hyro` | 54.470% | 14.155% | 7.710% | 1.540% | 333.0 | 0.233 | $929.07 | $115.65 | −$498.45 | $6.73 | -86.088% | 78.607% | $22,002.00 | 9977 |
| 2× | 30% | `no_qday_constraint` | 64.400% | 57.609% | 37.100% | 15.780% | 289.0 | 0.606 | $2,411.17 | $246.27 | $406.91 | $25.17 | 70.278% | 24.886% | $4,053.00 | 9977 |
| 2× | 40% | `strict_hyro` | 49.420% | 12.222% | 6.040% | 1.210% | 334.0 | 0.230 | $916.17 | $115.99 | −$516.66 | $5.85 | -89.233% | 82.952% | $28,371.00 | 9976 |
| 2× | 40% | `no_qday_constraint` | 59.060% | 53.183% | 31.410% | 12.550% | 289.0 | 0.555 | $2,207.81 | $231.34 | $187.14 | $22.14 | 32.321% | 32.269% | $4,632.00 | 9976 |

- Payout e rimborso sono separati e condizionati al funded (zero se funded senza payout); P(≥1 payout) è per tentativo. La mediana al primo payout è condizionata al pagamento e parte dall'avvio di P1. EV = P(funded) × (payout split netti + refund atteso − activation) − challenge fee. ROI = EV / challenge fee. Le fee di attivazione si pagano solo al funded. p95 fee include una activation, senza refund; P(3 fail) e p95 assumono tentativi IID e considerano failure economico anche il mancato pass entro 365g.
- Funded: throttling applicato dal giorno successivo a DD EOD ≥4% dal picco del ciclo, scala 50%, rilascio a ≤2%; cap nozionale e margine nominale espliciti. Auto-harvest a +4,85% EOD, cap lordo 5%, split e minimo sul netto; il ciclo torna a nominale. Il replay usa rendimenti normalizzati: floor misurato sul book storico di ciascun tier, non riordinato separatamente per ogni fase/path dopo reset, throttle o payout. QDay e margine sono proxy, non un ledger venue.

## 4. Micro-account e scaling ladder — haircut 30%

| Tier | Costi | Ordini saltati | Entrate saltate | Notional saltato | Sharpe | Δ Sharpe vs no floor | EV strict | ROI strict | EV senza 5% | Tier successivo | Payout verso 2 tentativi | Payout verso 3 tentativi |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| $1,000 | 1× | 63.466% | 53.453% | 21.498% | 1.984 | -0.163 | −$9.00 | -100.000% | −$9.00 | $5,000 | — / — / 0.000% | — / — / 0.000% |
| $1,000 | 2× | 64.674% | 57.198% | 25.889% | 1.462 | -0.128 | −$9.00 | -100.000% | −$9.00 | $5,000 | — / — / 0.000% | — / — / 0.000% |
| $2,500 | 1× | 51.237% | 10.499% | 5.452% | 2.136 | -0.011 | — | — | — | — | — | — |
| $2,500 | 2× | 51.765% | 11.394% | 5.973% | 1.587 | -0.003 | — | — | — | — | — | — |
| $5,000 | 1× | 45.458% | 2.313% | 2.855% | 2.151 | +0.004 | −$50.66 | -85.862% | $37.01 | $25,000 | 2 / 2.0 / 0.430% | 3 / 3.0 / 0.050% |
| $5,000 | 2× | 46.358% | 2.427% | 3.204% | 1.603 | +0.013 | −$54.61 | -92.552% | −$4.20 | $25,000 | 2 / 2.0 / 0.180% | 3 / — / 0.000% |
| $25,000 | 1× | 26.047% | 0.806% | 0.455% | 2.150 | +0.003 | −$159.64 | -80.221% | $256.77 | $50,000 | 1 / 1.0 / 2.730% | 2 / 2.0 / 0.570% |
| $25,000 | 2× | 27.339% | 0.844% | 0.536% | 1.595 | +0.005 | −$177.91 | -89.403% | $58.13 | $50,000 | 1 / 1.0 / 1.550% | 2 / 2.0 / 0.250% |
| $50,000 | 1× | 18.061% | 0.806% | 0.167% | 2.149 | +0.002 | −$272.46 | -78.069% | $547.90 | $100,000 | 1 / 1.0 / 2.710% | 1 / 1.0 / 2.710% |
| $50,000 | 2× | 19.123% | 0.844% | 0.199% | 1.593 | +0.003 | −$308.26 | -88.326% | $156.35 | $100,000 | 1 / 1.0 / 1.520% | 1 / 1.0 / 1.520% |
| $100,000 | 1× | 11.676% | 0.499% | 0.055% | 2.148 | +0.001 | −$428.70 | -74.041% | $1,184.86 | — | — | — |
| $100,000 | 2× | 12.375% | 0.537% | 0.066% | 1.591 | +0.001 | −$498.45 | -86.088% | $406.91 | — | — | — |

Il $2.500 è una sola diagnosi di esecuzione; non ha un profilo di fee o payout inventato. La ladder usa i cinque profili JSON: fee, split, rimborso, payout minimo e leva sono modificabili e non attestati. Sul template $1,000 il cap netto è $40.00, il minimo è $50.00: nessun payout è ammissibile con questi termini. Un contratto micro con termini diversi richiede un nuovo replay economico.

La soglia $10 agisce sul delta nozionale all'equity corrente, non sulla posizione residua. Il notional troncato è la parte non eseguita nella direzione dell'ordine ideale; sono inclusi gli ulteriori tagli indotti dal ripristino dei cap. Le riduzioni obbligate possono passare sotto soglia (assunzione reduce-only). Δ Sharpe è contro lo stesso ledger senza floor (Sharpe storico, non tagliato). Ogni cella payout è **minimo teorico / mediana sui path che raggiungono il budget / probabilità per tentativo**. Cash dopo costo/activation del tier corrente, con il suo refund; serve coprire 2 o 3 fee del prossimo tier più una activation. Non somma tempi o risparmi tra path indipendenti; la probabilità condizionata al funded è nel JSON.

## 5. Verdetto ingegneristico

- **−5%:** 1×: 0 giorni con breach nel proxy (0 su 1340 completi), peggiore -4.969%, Sharpe 2.148; 2×: 0 giorni con breach nel proxy (0 su 1340 completi), peggiore -4.968%, Sharpe 1.591. Un giorno incompleto senza breach misurata non è un giorno certificato.
- **Stress congiunto ($100k, 2× e haircut 30%):** EV strict **−$498.45** (ROI -86.088%): non positivo; senza la sola soglia del 5% EV **$406.91** (ROI 70.278%, SE Monte Carlo $25.17).
- **Quattro giorni qualificanti:** con soglia, P(funded) 7.710%; senza soglia 37.100% (Δ +29.39 pp). Il confronto mantiene i quattro giorni e il filtro PnL; non attribuisce al 5% eventuali blocchi separati di DD, tempo o consistenza.
- **Taglia minima:** nessun tier privo di distorsione; a $100,000 e 2× è saltato il 12.375% degli ordini ma il 0.066% del notional richiesto. Nessuna soglia di materialità ottimizzata.
- **Scaling:** primo scalino $1,000 → $5,000, stress congiunto: 0/10000 path finanziano due tentativi entro l'orizzonte. I tassi per scalino non sono una stima del successo dell'intera sequenza.
