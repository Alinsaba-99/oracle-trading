# Autopsia BL-726/727 — tree integrity: root cause e ricostruzione — 2026-11-28

**Scope**: analisi forense del report `docs/reports/lane-b-composite/2026-09-03-bl726-qualification.{md,json}` (verdetto `REJECTED_TREE_INTEGRITY`, tree_integrity_ok=false a pinned==actual_head). Riproduzione sperimentale in worktree usa-e-getta, rimossa dopo l'analisi. Nessun gate modificato, nessun bypass usato, nessun holdout toccato.

---

## 1. La domanda

Il report BL-727 registra `pinned_commit == actual_head == 7f4058a…` e comunque `tree_integrity_ok=false`. Due hash identici con un gate fallito: anomalia apparente, da spiegare prima di fidarsi di qualunque evidenza futura.

## 2. Ricostruzione della timeline (fatti verificati su git)

| Quando | Cosa | Evidenza |
|---|---|---|
| 2026-08-23 | Il manifest BL-726 nasce pinnato a `6e3f8a0` (commit vecchio di 11 giorni, puramente documentale) | `git show 7f4058a:docs/research/prereg/BL-726.manifest.json` → `"code_commit": "6e3f8a0…"` |
| 2026-09-03 ~11:54 | Commit `7f4058a` (BL-726..737): aggiunge `analytics/research/factory/prereg.py` (il gate stesso). **Non tocca il manifest né lo script runner né lo strategy adapter** | `git show 7f4058a --stat` |
| 2026-09-03 11:23 | **Esecuzione della qualifica** — la working tree conteneva file NON committati: `M docs/research/prereg/BL-726.manifest.json` (code_commit aggiornato a mano a 7f4058a) e `?? analytics/strategy/lane_b_adapter.py` (la strategia stessa, untracked) + lo script runner non ancora esistente in git | Ricostruzione sperimentale, §3 |
| 2026-09-03 11:23 | Il gate `verify_clean_tree` fallisce (correttamente): tracked-modified nel percorso sorvegliato `docs/research/` — no, sorvegliati sono `analytics/*`; il manifest modificato è tracked-modified → blocca ovunque. Untracked `lane_b_adapter.py` in `analytics/strategy/` → blocca | `PreregError(DIRTY_TREE)` |
| 2026-09-03 11:23 | Run proceduto con `--allow-head-mismatch`: il backtest gira **con codice non versionato** e il runner registra onestamente `tree_integrity_ok=false` come verdetto. Il JSON dell'epoca non aveva i campi `tree_failure_kind`/`tree_bypass_used` (aggiunti dopo), quindi il bypass non è esplicito nel report — ma il report esiste e il gate è registrato fallito: può essere solo un run bypassato | flusso script `6cdfd20` (abort se non bypass) |
| 2026-09-03 13:26 | Commit `6cdfd20` — **3 minuti dopo il run**: committa manifest corretto, runner, adapter, test e il report stesso. Il diff 7f4058a→6cdfd20 tocca `analytics/strategy/lane_b_adapter.py` (+693, percorso sorvegliato) | `git show 6cdfd20 --stat`, `git diff 7f4058a 6cdfd20` |
| 2026-09-17 | Il progetto riconosce il paradosso strutturale e introduce `verify_prereg_commit` (pin-antenato, D1) con amendment approvato: *"un manifest non può pinnare il commit che lo contiene… la via d'uscita praticata è stata `--allow-head-mismatch` — cioè un verdetto registrato come fallito"*. **Nota: la funzione è coperta da test ma non è cablata in nessun runner di qualifica esistente** (verificato 2026-11-28: un solo uso reale, nei test) | `prereg.py:312` docstring |

## 3. Riproduzione sperimentale

Worktree temporaneo su `7f4058a` (tree pulita). Riprodotti i due stati:

1. Solo manifest modificato (`code_commit` → `7f4058a`): `verify_clean_tree('7f4058a…')` → **FAIL** `working tree not clean… M docs/research/prereg/BL-726.manifest.json`
2. + `analytics/strategy/lane_b_adapter.py` untracked (stato completo delle 11:23): **FAIL** con entrambe le entry — identico a ciò che il gate registrò quel giorno.

Il fallimento è **deterministico e spiegato**: non c'è corruzione, non c'è attacco, non c'è bug del gate. Il gate ha fatto esattamente il suo lavoro.

## 4. Root cause (in una frase)

**La qualifica è stata eseguita con codice non committato** — adapter, runner e manifest-pin erano tutti nella working tree, non in git — e il run è stato forzato con `--allow-head-mismatch`; il gate ha rifiutato la certificazione e il verdetto `REJECTED_TREE_INTEGRITY` è la registrazione onesta di quel rifiuto.

Conseguenza irreversibile: **il commit che contiene il codice esatto che ha prodotto quei numeri non esiste**. Sharpe 1.43, DSR 0.999 ecc. non sono riproducibili per costruzione. Nessun `git checkout` può ricostruire quell'albero.

## 5. Il paradosso strutturale (già noto e già risolto, ma non migrato)

`verify_clean_tree` richiede `HEAD == pin`, ma un manifest non può pinnare il commit che lo contiene (quando lo scrivi, quel commit non esiste). Il progetto lo sa: il 2026-09-17 ha introdotto `verify_prereg_commit` (pin-antenato con watched-paths invariati). **Il runner BL-726 però non è mai stato migrato** — usa ancora `verify_clean_tree` (riga 508), insoddisfacibile per costruzione per un manifest self-referencing.

Nota: anche sotto la semantica nuova, la qualifica BL-726 fallirebbe comunque — `7f4058a` è antenato ma `git diff 7f4058a..HEAD -- analytics/strategy/` contiene `lane_b_adapter.py`, creato DOPO il pin. Il codice che ha girato non esisteva al pin. Il nuovo gate rechouderebbe `HEAD_MISMATCH`, giustamente.

## 6. Verdetto dell'autopsia

1. **Il verdetto REJECTED_TREE_INTEGRITY è corretto, onesto e definitivo** per la variante `lane_b_composite_aggressive`. Per la clausola anti-HARKing §7 del prereg BL-726, l'unica azione post-esito valida è: variante dichiarata REJECTED, eventuale nuovo manifest come nuova preregistrazione.
2. **Doppio rigetto indipendente**: anche senza il problema di integrità, l'IC screen pre-registrato è fallito (IC mean -0.0322, ICIR -0.2205 — il segnale non predice). La strategia era rejectata su due binari.
3. **Nessuna evidenza di manipolazione dei dati o delle soglie**: i parametri del JSON combaciano col manifest; il bypass è dichiarato nel flusso del runner e coerente con la cronologia.
4. **Il vero difetto era di processo**: qualifica su albero non committato. Corretto in seguito (D1, `verify_prereg_commit`), **ma la correzione è rimasta a livello di libreria: nessun runner di qualifica la usa ancora (stato 2026-11-28)**.

## 7. Azioni correttive (da fare, in ordine)

1. **Migrare `scripts/run_bl726_prereg_qualification.py` a `verify_prereg_commit`** — primo cablaggio reale della semantica D1 in un runner. Il vecchio runner resta valido solo come registro storico, non come strumento da riusare. (Anche così, BL-726 resta REJECTED: serve un nuovo manifest per qualunque nuovo tentativo.)
2. **Regola di processo da fissare nel prereg template**: "pin = commit antenato che *contiene* il codice finale della strategia; il manifest si committa dopo il codice; mai qualificare con file non tracciati nei percorsi sorvegliati".
3. **Aggiungere al JSON del report i campi** `tree_failure_kind` e `tree_bypass_used` (già presenti nel codice attuale: verificare che tutti i runner li scrivano).
4. BL-726 chiude come REJECTED-con-cause-nota; il prossimo candidato Lane B (se mai) parte da preregistrazione fresca su dati pinned.

---

*Boundary: questa autopsia non riabilita nessun risultato BL-726, non modifica soglie, non riapre la qualifica. Conferma il verdetto esistente e chiude l'anomalia di processo.*
