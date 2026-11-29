# G6-WP3 sweep — sopravvivenza challenge su 25 anni di ES — 2026-11-28

**Scope**: sweep sistematico dell'harness challenge-mode (`run_g6_wp2_challenge_sim.py`) su **108 finestre non sovrapposte da 60 barre daily ES** (lake normalizzato 2000-09 → 2026-09, 6.560 barre). Il segnale è quello BL-024 già REJECTED — lo sweep misura la **sopravvivenza strutturale di un profilo all-in/all-out su account Topstep TC 50K**, non un nuovo edge. Dati lake non pinned (uso diagnostico dichiarato dal runner); nessun gate toccato; live/funded disabilitati.

JSON completo: `g6-wp3-challenge-sweep-2026-11-28.json` (108 finestre con breach log, day metrics e governor profile).

## Risultati

| Outcome | N | % | Return medio | Return mediano |
|---|---|---|---|---|
| **PASSED** (target 6% raggiunto) | 13 | **12.0%** | +12.68% | +8.95% |
| **failed_overall** (breach hard) | 74 | **68.5%** | -3.56% | -2.98% |
| in_progress (fine finestra senza esito) | 21 | 19.4% | +2.34% | +2.32% |

Dettagli:

- **Tutti i 74 fallimenti scattano sul daily loss** ($1.000 lim) o sull'overall floor ($2.000 trailing EOD): 74 breach daily + 18 breach overall registrati.
- **30 fallimenti su 74 avvengono entro la barra 30** — metà delle morti è precoce.
- Per epoca: 2000-2013 → **3/54 pass** (5.6%); 2014-2026 → **10/54 pass** (18.5%). Il profilo long-only su trend sopravvive di più nei bull run recenti, ma **mai stabile**: anche nel decennio migliore fallisce 4 volte su 5.
- Un 1 contratto ES (50×/punto) con daily budget $1.000 = **20 punti di margine**: una singola finestra di volatilità normale 2025-26 (range giornaliero ES 50-100 punti) può esaurirlo in una barra.

## Lettura quantitativa

Pass rate dello sweep: **12.0%**. Riferimenti:

- Baseline zero-edge simulata su regole Topstep (studio pubblicato 2025): **26.2–31.0%** per tentativo
- Pass rate effettivo Topstep 2025: 16.8% per tentativo

Lo sweep conferma con 108 campioni ciò che BL-024 suggeriva su 100: **il profilo P&L attuale sopravvive meno di un trader senza edge**. Il daily-loss limit è il meccanismo dominante di morte (100% dei fail lo tocca), e il sizing a 1 contratto mini su 50K rende il budget giornaliero statisticamente inevitabile da breachare in finestre volatili. Nessuna finestra è morta per consistency o per min-days: la fragilità è pura volatilità-per-unità-di-budget.

## Implicazioni pratiche (per il prossimo candidato, non per questo)

1. **Il sizing è il primo vincolo di design**: un challenge-compatible edge deve dimensionare l'entry così che il worst-case giornaliero stia dentro il 20% del budget daily (≤ $200 su $1.000), non l'opposto.
2. **Stop espliciti**: il signal BL-024 non ha stop; il governor usa uno stop sintetico $8 solo per la proiezione. Un candidato reale deve avere stop proprio e verificato contro il daily budget.
3. **La soglia G6 (pass rate ≥ 0.90 per-sessione)** e la **sopravvivenza challenge** sono metriche diverse: un candidato dovrebbe passare entrambe prima di toccare una fee reale. Questo sweep è lo strumento per misurare la seconda.
4. Micro (MES, 1/10) abbasserebbe la mortalità ma anche il pass potential: serve edge, non solo leva più piccola — il pass rate zero-edge resta il confronto da battere (26–31%).

## Follow-up: sweep MES (1 micro, $5/punto) — il dilemma del sizing è misurato

Stesso sweep completo (108 × 60 barre) con `--point-value 5.0` (MES) — `g6-wp3-challenge-sweep-mes-2026-11-28.json`:

| Outcome | ES mini ($50/pt) | MES micro ($5/pt) |
|---|---|---|
| PASSED | 13 (12.0%) | **0 (0%)** |
| failed_overall | 74 (68.5%) | **4 (3.7%)** |
| in_progress | 21 (19.4%) | **104 (96.3%)** |
| Return medio finestra | -0.46% | +0.16% (max +4.18%) |

Il micro **elimina quasi tutta la mortalità** (4 fail vs 74) ma rende il target **matematicamente irraggiungibile**: 1 micro su 60 barre tocca al massimo +4.18%, il target +6% non arriva mai. In 60 barre nessuna combinazione 1-contratto supera il target.

**Conclusione misurata, non ipotetica**: senza edge, il dilemma sizing è un corno a due punte — mini muore per daily-loss (68.5%), micro non arriva al target (0%). Il passabile sta tra i due SOLO con un edge che alzi l'aspettativa per unità di rischio: sizing dinamico (scale-in dopo profitti), stop verificati, e soprattutto **un segnale con aspettativa positiva**. Questo quantifica esattamente cosa deve fare il prossimo candidato: battere il pass rate zero-edge (26–31%) a sizing compatibile col budget daily, non solo avere uno Sharpe gradevole su carta.

## Verifica harness

- Gate estratto in factory testabile (`make_challenge_gate`): rifattorizzazione comportamento-preservante (run di controllo identico al pre-refactor: mean return 30.5326%)
- `tests/execution/test_g6_wp3_challenge_sim.py` — 5 test: slicing finestre (tail-fit, slide, too-small), bypass close-flatten su account fallito, rifiuto entry su account fallito con audit log
- Suite completa post-refactor: **3785 passed, 14 skipped, 0 failed**; ruff/format puliti

## Boundary

Non è un verdetto di qualifica; il segnale usato è REJECTED; i dati non sono pinned; le regole firm sono i fixtures verificati del repo (Topstep 2026-08-21). Lo sweep non modifica soglie né riabilita nulla.
