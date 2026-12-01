# Stato piano recupero edge — 2026-11-28

**Obiettivo**: eseguire il piano di recupero edge mantenendo live/funded disabilitati e gate pre-registrati invariati. Report padre: `prop-firm-readiness-analysis-2026-11-28.md`.

## Stato per fase

| Fase | Stato | Deliverable |
|---|---|---|
| P0.1 Autopsia BL-726 | ✅ **COMPLETATA** | `bl726-tree-integrity-autopsy-2026-11-28.md` — root cause: qualifica eseguita con codice non committato + bypass `--allow-head-mismatch`; riprodotta sperimentalmente in worktree usa-e-getta; verdetto REJECTED confermato definitivo (doppio rigetto: integrity + IC screen) |
| P0.1b Fix runner | ✅ **COMPLETATA** | `scripts/run_bl726_prereg_qualification.py` migrato a `verify_prereg_commit` (semantica D1, primo cablaggio reale); ruff/mypy/test puliti; exit 2 corretto su tree sporca |
| P0.2 Pin dataset CASH | ✅ **COMPLETATA + GUARD** | `spy-cash-dataset-pin-2026-11-28.md` — 3 pin SPY (`SPY_1d_cash_raw` 8.516 barre, `SPY_corporate_actions` 136 dividendi, `SPY_1d_curated_adj` byte-pin); cross-check fail-closed 136=136 ex-dividendo; `--verify` PASS; 12 test unit; draft EF-002 aggiornato con i pin. **Guard anti-overwrite**: `build_curated_contracts.py` rifiuta (exit 1) il rebuild di un curated byte-pinnato (verificato: SPY bloccato, NQ passa); +2 test; pin integri dopo il tentativo |
| P1 Harness G6 challenge-mode | ✅ **COMPLETATA + SWEEP** | `g6-wp3-challenge-sim-2026-11-28.md` + JSON — governor end-to-end: rollover giornaliero, EOD-trailing floor, consistency history, liquidazione post-breach, `challenge_outcome()`; **sweep 108 finestre su 25 anni ES** (`g6-wp3-challenge-sweep-2026-11-28.md`): pass 12.0% < baseline zero-edge 26–31%; sweep MES: dilemma sizing misurato (mini muore 68.5%, micro non arriva al target 0%); 5 test unit sul gate/slicing |
| P2 Certificazione broker G7 | ⚠️ **HARNESS PRONTO + DOPPIO PERCORSO VERIFICATO, ESECUZIONE BLOCCATA** | `scripts/certify_ibkr_g7_readonly.py` — 7 check fail-closed readonly; sincrono (fix bug event-loop conflict con ib_insync trovato dal test fake-server); verificati ENTRAMBI i percorsi di fallimento: gateway giù (FAIL+SKIP) e TCP aperto ma non-IBKR (PASS TCP + FAIL handshake pulito + SKIP cascata); **bloccato su**: `.env.ibkr` assente + porta 4002 chiusa (round 2-5 consecutivi). Richiede azione umana: credenziali paper in `.env.ibkr` + `bash scripts/start_ibkr_gateway.sh` |
| P3 Verifica finale | ✅ **COMPLETATA** | Suite completa rerunata dopo tutti i fix: **3780 passed, 14 skipped, 0 failed** (232 s); ruff check 0 finding; format 1044 file OK; mypy strict perimetro 382 file 0 errori; import-linter 4/4 contratti. I 2 failure intermedi (fake IBKR senza kwarg `readonly`) risolti e rerunati |

## Verifica cumulativa dell'albero finale (rerun post-tutti-i-fix)

| Check | Esito |
|---|---|
| Suite completa `pytest tests/ -q` (finale, round 4) | ✅ **3787 passed, 14 skipped, 0 failed** (212 s) |
| Subset unit+execution (post guard) | ✅ **2877 passed, 4 skipped, 0 failed** (212 s) |
| Ruff check | ✅ 0 finding |
| Ruff format | ✅ 1046 file già formattati |
| Mypy strict (perimetro baseline) | ✅ 382 file, 0 errori |
| Import-linter | ✅ 4/4 contratti kept, 0 broken |
| Pin integrità (post-tentativo-rebuild) | ✅ 3/3 sha256 PASS, curated source immutata |

Nota: i test `tests/execution/test_ibkr.py` sono stati aggiornati per il nuovo kwarg `readonly` di `BrokerConfig`/`IBKRBroker._do_connect` (fakes con firma allineata).

## File nuovi/modificati oggi (tutti non committati, come da decisione utente)

Script: `pin_spy_cash_datasets.py`, `run_g6_wp2_challenge_sim.py`, `certify_ibkr_g7_readonly.py`, `run_bl726_prereg_qualification.py` (migrato), `pin`/`ibkr.py`/`config.py` (readonly flag)
Test: `tests/unit/test_pin_spy_cash_datasets.py` (12)
Pin dati: 6 file in `data/pinned/SPY_*`
Report: 4 (`bl726-tree-integrity-autopsy`, `spy-cash-dataset-pin`, `g6-wp3-challenge-sim` .md/.json, `diagnostic` aggiornato, questo)
Draft: `EF-002-spy-cash-draft.md` aggiornato con i pin

## Cosa resta aperto (fuori scope o bloccato su azione umana)

1. **G7 esecuzione certificazione**: richiede gateway IBKR paper attivo (azione umana sopra). L'harness è pronto e verificato nel suo comportamento fail-closed (testato con gateway giù: FAIL pulito + SKIP a cascata).
2. **Commit**: albero verificato e coerente (suite 3780 passed). La decisione resta all'utente come concordato.
3. **Review EF-002**: con i pin pronti, la decisione umana su go/no-go preregistrazione è ora possibile ma spetta all'utente (holdout sigillato, test binario, PBO non applicabile — tutto nel draft).
4. **Sweep sistematico challenge-sim** (Monte Carlo a 50+ finestre) quando servrà stimare probabilità di sopravvivenza di un candidato futuro.
5. Live/funded restano **disabilitati**; G5/G6 REJECTED invariati; nessuna soglia toccata.
