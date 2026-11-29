# Analisi oggettiva: capacità del sistema e attesa in una prop-firm challenge — 2026-11-28

**Scope**: valutazione basata sulle evidenze registrate dal sistema stesso (G5/G6/Lane B/BL-740/741) + suite di verifica 2026-11-28 (3768 passed) + benchmark di settore pubblici 2025–2026. Nessuna nuova strategia testata; nessun accesso a holdout; nessuna modalità operativa abilitata.

---

## 1. Cosa ho testato oggettivamente oggi (e cosa no)

**Testato (verde)**: correttezza ingegneristica — suite completa (3768 passed / 0 failed), mypy strict (382 file), import-linter (4 contratti), ruff/format puliti. Questo dimostra che **il sistema misura in modo affidabile**, non che l'edge esista.

**NON testato (e perché)**: nuovi run di strategia. I gate pre-registrati (soglie congelate via ADR) vietano riutilizzare run storici o toccare holdout senza preregistrazione fresca; rieseguire qualifiche su un albero non pinned produrrebbe evidenze non valide (è esattamente il motivo del HEAD_MISMATCH BL-726).

## 2. Inventario metriche: cosa il sistema calcola

| Famiglia | Metriche | Implementazione |
|---|---|---|
| Rendimento/rischio canonical | Sharpe, Sortino, Calmar, Max DD, total/annual return | `analytics/metrics/canonical.py` |
| Significatività probabilistica | PSR, DSR (con n_trials) | gate ADR-017 (min 0.95) |
| Robustezza overfitting | PBO (≤0.5), CPCV OOS Sharpe median (≥0.5), Haircut Sharpe (≥0.5) | `analytics/qualification/lane_b.py`, CPCV |
| Predittività del segnale | IC screen pre-registrato (17 window, IC mean/ICIR) | BL-706, `analytics/research/factory/ic_screen.py` |
| Resilienza regime | Bear subwindow 2022 (Sharpe/DD/PSR separati) | report qualifica |
| Validazione out-of-sample | Walk-forward multi-asset vs buy&hold (0/9), single-bar causal shift, vol-target, costi per turnover | BL-738/739/740 pipeline |
| Prop-firm governor | Max daily loss (basis equity/balance, reset TZ), max loss static/trailing, profit target a tier, consistency rule, blackout calendar, min trading days, allowed products, hard-incident kill | `policy/prop_firm/governor.py`, `profile.py`, `dual_channel.py` |
| Esecuzione paper | Reconcile 100%, fill rate, slippage/spread/commissioni (10 bps+5 bps+$0.85), pass rate sessioni, hard incidents | BL-024 harness, paper chain completa |
| Operazione (nuova slice) | Idempotency retry/restart, outbox, invarianti cash/fill/position pre-commit, reconcile read model | PostgreSQL paper execution |

È un set di misurazione **di livello istituzionale**: la parte antidoto-overfitting (DSR+PBO+CPCV+haircut+IC screen) è più rigorosa della media retail di gran lunga.

## 3. Cosa gli risulta (evidenze registrate)

### G5 — research truth: REJECTED
- ADR-016 Fase 5 (48 obs): median Sharpe **-0.251** (< 0.5), worst DD 3.98% ok, 0 hard breach, **luck p=1.0** → nessun edge statistico.
- Rerun canonico ensemble v2: median Sharpe **-2.51**. Multi-asset walk-forward **0/9** vs buy&hold. Sweep 8 candidati: **8/8 REJECTED**.

### G6 — paper reale: REJECTED (BL-024, 2026-08-21)
Distribuzione su 100 sessioni reali (catena completa, ES 1d, 95 barre, 390 trade):

| Metrica | Valore | Gate | Esito |
|---|---|---|---|
| Pass rate sessioni | **0.35** | ≥ 0.90 | ❌ |
| Median P&L per sessione | **-$1.043** | — | ❌ (mean +$163) |
| Sessioni positive | 41/100 | — | ❌ |
| Mean max DD | **5.53%** (max 11.57%) | ≤ 3% | ❌ |
| Sessioni con DD ≤ 3% | **8/100** | — | ❌ |
| P&L aggregato | +$16.273 | > 0 | ✅ (fuorviante) |
| Median Sharpe sessione | -0.61 | ≠ 0 | ✅ formale |
| Reconcile | 100% | = 100% | ✅ |

**Il +$16k aggregato è varianza, non edge**: una sessione fa +$13.501, la mediana è negativa. È il profilo "lotteria" che le regole di consistency delle prop firm penalizzano strutturalmente.

### Lane B composite (BL-726/727): REJECTED_TREE_INTEGRITY
- Gate quantitativi **passavano tutti** (Sharpe 1.43, PSR/DSR 0.999, CPCV 1.46, bear 2022 Sharpe 1.21, PBO n/a) ma: **IC screen fallito** (IC mean -0.0322, ICIR -0.2205 → il segnale non predice) e **tree integrity fail a commit coincidente col pin** → anomalia di processo non diagnosticata.
- Lettura: un backtest con Sharpe 1.43 e IC ~0 è il classico profilo di rendimento non spiegato dal segnale (pesi/sizing/regime che sfruttano il bias rialzista 2020–2025), non alpha.

### Altri canali
- BL-740 FX carry: NO_GO (tail-check walk-forward fallito).
- BL-741 cross-pillar conditioning (VIX-z): REJECTED, pista chiusa.
- EF-002 turn-of-month SPY: solo bozza, dati non ancora pinned.

## 4. È vincente? Verdetto onesto

**No, come sistema di trading non è (ancora) vincente. Come sistema di misurazione sì.**
- Su ~10 test indipendenti e pre-registrati, **zero strategie qualificate**. La famiglia trend/breakout su futures daily è REJECTED ovunque misurata onestamente (M31, sweep 5c, walk-forward, BL-024).
- Il blocco è **l'edge, non l'infrastruttura**: esecuzione, reconcile, recovery, e misurazione funzionano al 100%.

## 5. Attesa in una prop-firm challenge (benchmark di settore 2025–2026)

Contesto di settore: Topstep 2025 — 16.8% dei Combine superati per tentativo, 51.8% delle persone almeno una volta, 33.3% dei funded pagati, **0.71% arriva a Live** [cite:c612adad-1][cite:c612adad-4]. Altre firm che pubblicano: 8.89%–36.22% per tentativo [cite:c612adad-3]. FTMO 2-Step: target 10%→5%, max daily loss 5%, max loss 10% static, min 4 giorni [cite:9459d87d-1][cite:9459d87d-4].

**Simulazione d'impatto del sistema attuale su regole tipiche (basata sui 100 stream BL-024):**

| Vincolo prop | Valore tipico | Sistema BL-024 | Attesa |
|---|---|---|---|
| Max daily loss | 3–5% | mean DD 5.53%, 92/100 sessioni DD > 3% | **Breach frequente** ❌ |
| Profit target | 10% (poi 5%) | median return per window **-2.09%** | Anni-equivalenti per target mediano ❌ |
| Consistency (best day ≤ 30–50% profitto) | sì | P&L concentrato in poche sessioni (max +$13.5k vs median -$1k) | **Fallimento strutturale** ❌ |
| Pass rate challenge | 16.8% (Topstep attempt) | 35% (gate interno 0.90) | Sopra la media di mercato, ma… |
| Baseline zero-edge simulata (stesse regole) | **26.2–31.0%** [cite:c612adad-2] | 35% | **Statistically indistinguibile dal caso** ⚠️ |

Il punto chiave: la simulazione pubblicata stima che **un trader senza alcun edge passi il Combine Topstep 26–31% delle volte** [cite:c612adad-2]. Il 35% del sistema, con median P&L negativa, è **coerente con l'ipotesi "nessun edge" anche rispetto alla distribuzione challenge**. E passare è solo il primo filtro: solo lo 0.71–4.2% dei funded arriva mai al payout ricorrente/live [cite:c612adad-4].

**Verdetto prop-firm**: con l'edge attuale (nessuno dimostrato), l'attesa economicale di una challenge è **negativa**: ogni attempt costa fee, il pass rate non supera il baseline zero-edge in modo significativo, e la consistency rule esclude il profilo P&L del sistema. **Non iscriversi a challenge finché G5/G6 non girano verdi.**

## 6. Lacune e punti deboli (su cui lavorare)

### P0 — bloccanti metodologici
1. **Diagnosi tree-integrity BL-726**: `tree_integrity_ok=false` a commit coincidente col pin non è spiegato. Se l'integrità di processo è incrinata, ogni evidenza futura è indebolita. Serve autopsia del manifest (hash albero? submodule? file generati?), senza bypass.
2. **Dati non pinned per il canale CASH**: SPY aperture raw, calendario vintage, corporate action — Yahoo cache non pinnata rende ogni replay non certificabile. Pin dei dataset prima di qualsiasi preregistrazione nuova (EF-002 inclusa).
3. **Segnale vs sizing**: il caso Lane B dimostra che i gate di rendimento possono passare con segnale non predictivo (IC≈0). Aggiungere l'IC screen come gate obbligatorio in tutte le Lane, non solo dove è pre-registrato.

### P1 — ricerca edge (dove c'è spazio, con prior onesti)
4. **Le famiglie testate sono sature**: trend/momentum/breakout daily su indici = zero edge netto di costi, confermato ovunque. Diversificare la ricerca su: stagionalità intraday/turn-of-month (EF-002, prior basso: pubblica e potenzialmente decaduta), vol regime/carry (BL-740 NO_GO ma canale macro appena sfiorato), microstruttura (aperture, imbalance) dove i costi di dati sono però più alti.
5. **G6 harness troppo povero di campione**: ES-only, 95 barre, ~3.9 trade/sessione. Una "sessione" da 4 trade non può stabilizzare né Sharpe né DD. Allargare: multi-asset, finestre più lunghe, più trade per sessione, prima di fidarsi dei pass rate.
6. **Profili P&L incompatibili con consistency**: serve o un edge con vittorie distribuite (mean-reversion-like) o sizing che limita la coda destra. Oggi il sistema "vince" come lotteria — le prop non lo premiano.

### P2 — esecuzione e prop-specific
7. **Simulatore di regole prop nel paper harness**: daily-loss-basis (equity vs balance), trailing EOD DD, consistency come gate first-class, blackout news. Oggi il governor esiste (`policy/prop_firm/governor.py`) ma non è esercitato end-to-end dal paper runner.
8. **Costi di stress su barre news**: slippage 5 bps è ottimistico su FOMC/CPI (range ES 2–3× nei giorni macro [cite:30dff8d9-3]).
9. **Margine e overnight**: ES overnight margin ~$15–18k/contratto [cite:30dff8d9-3]; il harness paper non modella margin call/liquidation — rilevante per challenge futures.

### P3 — processo
10. **Config mypy con override orfani** (warn unused sections) — igiene.
11. **Test legacy con credenziali hardcoded** (`localhost:5432`) — isolare, azione già in backlog.
12. **Single point of failure dati**: ES lake "live vintage" per G6 non pinned — riproducibilità del G6 history da garantire prima del prossimo tentativo di promozione.

## 7. Priorità consigliate (sequenza)

1. Autopsia BL-726 tree integrity (P0, sblocca fiducia di processo).
2. Pin dataset CASH + review EF-002 → eventuale preregistrazione con soglie invariate (P0→P1).
3. Upgrade harness G6 (campione, multi-asset, regole prop simulate) (P1).
4. Solo dopo: un nuovo candidato con IC screen positivo + gate ADR-017 verdi → paper 100+ sessioni → solo se pass rate ≥ 0.90 e DD ≤ 3% → valutare challenge reale.
5. Live/funded restano disabilitati (G7–G9 non started).

---

*Boundary: questo report non è un verdetto di qualifica e non modifica alcun gate pre-registrato. I benchmark di settore citati sono self-reported delle firm, non auditati.*
