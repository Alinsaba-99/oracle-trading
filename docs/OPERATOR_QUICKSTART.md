# Guida operatore — Oracle Path-to-Profit v1

Tutto quello che segue si esegue dalla root di `oracle-trading`, con
`UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1`. Nessun comando qui dentro avvia
`SHADOW`, `EVALUATION`, `FUNDED` o `LIVE`, e nessuno tocca il PostgreSQL su `5432`.

---

## 1. Dashboard e `oracle-mcp`

```bash
# API read-only (nessun writer, nessun ordine)
uv run --frozen uvicorn apps.api.main:app --host 127.0.0.1 --port 8000

# Dashboard (Vite, legge solo l'API)
cd apps/dashboard && npm ci && npm run dev
```

Apri `http://127.0.0.1:5173`: pagine `paper`, `intel`, `trades`. Se l'API non
risponde, la dashboard mostra lo stato vuoto — non inventa numeri.

MCP in Cherry Studio: importa il JSON di `oracle-mcp` (`--transport stdio`).
Dieci tool, in sola lettura; `oracle_intel_status` risponde `UNAVAILABLE` finché
lo shadow observer non ha mai scritto. `oracle_research_query` legge lo stesso
`experiments/research_registry.db` che scrive il loop di ricerca.

---

## 2. Un ciclo di ricerca Discovery

```bash
uv run --frozen oracle research crypto-sync            # scarica + pinna il dataset
uv run --frozen oracle research discovery-run \
    --spec docs/research/prereg/G5-CRYPTO-DISCOVERY-SPRINT1.spec.json
uv run --frozen oracle research discovery-summary --limit 50
```

`discovery-run` scrive, in ordine:

1. `docs/research/prereg/<sprint>.<hypothesis>.manifest.json` — le soglie
   congelate **prima** della prima valutazione, legate al commit di codice;
2. un trial per ogni variante in `experiments/research_registry.db`, anche i
   rifiutati (`REJECTED_IC`, `REJECTED_COST_STRESS`, …);
3. `docs/reports/g5-crypto/sprint1-discovery-<data>.{json,md}`.

Il gate anti-HARKing (`verify_prereg_commit`) rifiuta la run se l'albero ha
modifiche tracciate o se `analytics/` è cambiato dopo il commit pinnato: prima
di rilanciare, committa.

Leggere il registro **non** tocca i dati: `n_trials_cumulative` è la posizione
nella ricerca, `dsr` è già deflazionato di quel numero. `null` = non misurato,
mai `0.0`.

---

## 3. Aprire l'Holdout — una volta sola, per sempre

L'Holdout non ha un comando di comodo, di proposito. Si apre con una decisione
umana, un prereg nuovo e i byte giusti:

```python
# 1. il prereg DEVE pinnare l'impegno: extra.holdout_sha256 = digest del pin
# 2. poi, e solo poi:
registry.seal_holdout(prereg_sha256, holdout_bytes)
registry.record_trial(trial_id, ..., holdout=holdout_bytes)
```

`seal_holdout` rifiuta byte che non corrispondono al pin; `record_trial`
rifiuta un secondo trial sullo stesso seal. Se il numero dell'Holdout delude,
non esiste una seconda apertura: esiste uno Sprint 2.

---

## 4. Soak `oracle-intel` e paper 24/7 (4–8 settimane)

```bash
bash -p ops/bootstrap_intel_soak.sh --dry-run     # default: stampa e non tocca nulla
bash -p ops/bootstrap_intel_soak.sh --apply       # container 127.0.0.1:5433 + ruoli + template 0600
```

Lo script **non** avvia servizi. Quando decidi tu:

```bash
systemctl --user start oracle-intel-shadow.service
uv run --frozen oracle paper crypto --ledger data/paper/marks.json
```

Metriche da guardare ogni lunedì (dashboard `intel` + `paper`):

| metrica | cosa significa | soglia di allarme |
|---|---|---|
| `last_received_ns` | ultimo evento Intel ricevuto | fermo > 5 min in orario di mercato |
| `quarantine` | payload scartati dall'igiene | cresce per 3 giorni |
| `advisory_multiplier` | peso dei consigli Intel | **diverso da 1.0** = stop |
| `markout_ok` | markout contro prezzi reali | 2 settimane false |
| `paper_vs_backtest_slippage_bps` | scarto paper vs backtest | mediana > 5 bps |
| drawdown paper | perdita dal picco | ≥ 15% = stop, non "aspettiamo" |

`AC-01..AC-09` restano `OPEN` (`PENDING_HUMAN_SIGN_OFF`): nessun soak le chiude,
solo una review umana con l'artefatto §0 in `docs/evidence/ac/`.

---

## 5. I cinque requisiti prima del primo euro (Live Micro)

1. **Holdout aperto una volta e superato** — non "il Discovery era bello":
   il verdetto `CANDIDATE_READY_FOR_HOLDOUT` deve reggere sull'Holdout, con lo
   stesso cost model 2× e lo stesso DSR.
2. **Paper 24/7 per ≥ 4 settimane consecutive** — nessun buco di
   riconciliazione, `paper_vs_backtest_slippage_bps` mediano ≤ 5, zero
   halt per drawdown, idempotenza provata su almeno un retry reale.
3. **Soak Intel ≥ 4 settimane con `AC-07` firmato** — veto che ha visto
   almeno un regime avverso, non solo il mercato calmo.
4. **Budget architetturale verde sul commit da deployare** — `<=10` core
   deps, `15 scripts`, `0` orfani nuovi, `8/8` contratti.
5. **Firma umana esplicita** — `SHADOW→LIVE` è una decisione scritta,
   tracciata e reversibile, non un default che si attiva da solo.
