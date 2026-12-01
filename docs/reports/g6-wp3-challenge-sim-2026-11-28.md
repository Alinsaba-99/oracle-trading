# G6-WP3 — Challenge-mode harness: prop-governor end-to-end — 2026-11-28

**Scope**: colmata la lacuna #7 dell'analisi readiness (`prop-firm-readiness-analysis-2026-11-28.md`): il governor prop-firm ora viene esercitato **end-to-end in semantica challenge** su un account simulato, non solo come filtro per-ordine. Nessun gate modificato, nessuna nuova strategia, live/funded disabilitati.

## Cosa fa `scripts/run_g6_wp2_challenge_sim.py`

Un account di valutazione simulato (Topstep TC 50K, regole `2026-08-21` verificate nei fixtures) attraversa una finestra di barre ES del **pin**:

1. **Ogni barra**: mark-to-market → `governor.update(balance, equity)` → `evaluate()` con breach hard/soft al livello tick
2. **Ogni giorno** (barre daily = 1 giorno): rollover con cattura floor EOD-trailing, storico profitti giornalieri per la consistency rule
3. **Ogni ordine**: gate proiezione-perdita via `check_replay_order` (percorso replay dichiarato per profili RESEARCH_ONLY — automazione live resta bloccata)
4. **Breach hard**: lo status del governor passa a FAILED_DAILY/FAILED_OVERALL e **la posizione viene liquidata al prezzo corrente** (come farebbe la firm) — contabilità onesta, non unrealized fantasma
5. **Fine finestra**: flatten + `challenge_outcome()` → PASSED/FAILED_*/IN_PROGRESS con le soglie del governor, non il proxy pass-rate per-sessione

Scelte di design documentate nel codice:
- I close (flatten/liquidazione) **bypassano il gate proiezione-perdita**: sono conseguenze dello stato account, non nuove decisioni di rischio; loggati nell'audit trail
- `OrderManager` mantiene il risk gate obbligatorio (BL-040) tramite adapter `_ChallengeGate`
- Dati: **solo pin** (`data/pinned/ES_1d_m31.parquet`, sha256 verificato nel provenance); flag `--allow-unpinned-data` esplicito per uso diagnostico su slice non pinnate

## Run dimostrativo (4 finestre × 60 barre daily, pin M31)

| Finestra | Periodo ES | Esito | Bar | Return | Dettaglio |
|---|---|---|---|---|---|
| 0 | 6356→6908 | **PASSED** | 60 | **+38.2%** | target raggiunto senza breach |
| 1 | 6925→6945 | failed_overall | 17 | -8.65% | daily loss $4.325 > $1.000 + overall floor |
| 2 | 6981→7100 | failed_overall | 44 | -2.81% | daily loss $1.405 > $1.000 |
| 3 | 7171→7497 | failed_overall | 31 | -14.14% | daily loss $7.066 > $1.000 + floor |

Summary: pass 1/4, fail_overall 3/4, mean +3.16%, **median -5.73%**.

JSON completo: `docs/reports/g6-wp3-challenge-sim-2026-11-28.json`

## Cosa dice (e cosa NON dice)

**Dice**: il governor è ora misurabile end-to-end; il profilo P&L del segnale corrente (1 contratto ES all-in/all-out su segnale regime) produce **estremi di daily loss da 1.4× a 7× il limite** nelle finestre sfavorite — la fragilità alla consistency/daily-loss non è un'ipotesi, è misurata con le regole reali della firm.

**NON dice**: nessun verdetto di qualifica (non è un run preregistrato); il segnale è quello BL-024 già REJECTED — l'harness misura l'interazione governor, non un nuovo edge; 1 contratto su 50K è la configurazione più aggressiva possibile (il contract cap permette 5 mini); le finestre sono tail-end del bull run, non un campione bilanciato.

## Prossimi passi che questo tool abilita

1. Sweep sistematico di finestre (Monte Carlo) per stimare la **probabilità di sopravvivenza challenge** di qualunque candidato futuro — prima di pagare fee reali
2. Sensitivity sul sizing (micro vs mini, `--contract-cap-override`) per vedere se il rischio per trade può stare dentro il daily budget
3. Integrazione col futuro prereg runner: outcome challenge-level come metrica G6 accanto a pass-rate e DD

## Verifica

- Ruff/format/mypy strict: puliti
- Regressioni mirate (paper sessions + prereg + pin): 42 passed, 2 skipped
- Nessun dato non-pinnato nel run dimostrativo; nessun segreto; nessun ordine reale
