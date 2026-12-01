# INTEL-AC07-ALPHA — valore incrementale del segnale

**DRAFT_NOT_FROZEN · AC-07: OPEN — non esecutiva.**
**Revisore: PENDING_HUMAN_SIGN_OFF · 0 holdout aperti · 0 trial di mercato.**
Nessun holdout identificato/acquisito/aperto, nessun trial di mercato eseguito o registrato,
nessuna stima osservata. [AC-07](../../ACCEPTANCE_CRITERIA_LIVE_PROMOTION.md#ac-07--pre-registrare-lablation-separare-test-alpha-e-test-veto)
resta aperto. Questo protocollo non include il veto e non riusa il suo campione
confermativo né quello di EF-002.

## Ipotesi, bracci e timeline

**Domanda:** aggiungere direzione Intel a una regola di entrata produce rendimento
netto incrementale OOS a parità di opportunità e limiti? Confronto controfattuale
in replay offline, non contro le sole operazioni che entrambi hanno eseguito.

- **A0 (senza Intel):** a ogni minuto RTH, candidato long se il rendimento sugli
  ultimi 15 minuti di mid indipendenti disponibili al cutoff è >10 bps.
  **A1 (con Intel):** stessa regola con soglia applicata al punteggio di base
  più 10 bps soltanto se esiste un impatto Intel diretto positivo e attivo per
  l'asset; una direzione negativa non cancella un ingresso. Nessun veto, short
  o moltiplicatore. Candidato Intel: impatto diretto (`hop=0`, `expected_sign=+1`),
  con stato `INSTITUTIONAL_CONFIRMED` o `CORROBORATED`. Al cutoff usare la
  revisione più alta già durevolmente ricevuta per identità e asset: il bonus
  vale entro 15 minuti dalla pubblicazione e prima della scadenza, mai usando
  revisioni future. Duplicati e cluster multipli non sommano il bonus.
  Congelare regola, dedup e motore prima dei run.
- Universo proposto: SPY, QQQ, AAPL, MSFT, cash USD long/flat; è un paniere,
  non rappresenta tutto il mercato. Pin PIT per identità, cambi di ticker,
  quotazione/delisting, sessioni regolari e chiusure straordinarie del listing,
  corporate action e disponibilità. Niente membership ricostruita da oggi o
  aggiustamenti usati come prezzi di fill; cash dividend contabilizzato senza
  doppio conteggio. Senza tali dati non si apre il test confermativo.
- Un clock UTC con calendario vintage US cash e sedute `America/New_York`:
  decisione sul minuto con dati effettivi e disponibili entro il cutoff, dal
  minuto 15 fino a 20 minuti prima della chiusura regolare. Uscita programmata
  dopo 15 minuti dal fill, comunque prima della chiusura; niente nuovi
  ingressi a fine seduta. Uscite dovute o hard-stop hanno precedenza, poi
  simbolo in ordine stabile. La label futura non entra nella decisione;
  qualunque posizione residua non liquidabile si registra come evento di
  rischio, senza inventare un fill. Stessa timeline anche quando A0/A1 non
  trattano; una sessione piatta con NAV noto è misurata.

## Budget, fill e benchmark comuni

- NAV iniziale simulato USD 100.000, niente leva, short o broker; massimo
  USD 5.000 nozionali per asset, USD 20.000 lordi complessivi (anche ≤20% del
  NAV e ≤5% del NAV per asset), una posizione per simbolo, azioni intere,
  cash non negativo incluse commissioni, budget di nuovi acquisti di USD 20.000
  per seduta. Richieste respinte dal controllo comune non sono fill. Stop a
  nuovi ingressi a −1% dal NAV di apertura e a −5% dal picco di NAV di seduta
  precedente o corrente; gestione uscite comune. Congelare anche la tolleranza
  numerica e le regole per salti di mercato; qualunque violazione effettiva
  dei limiti hard prefissati nei bracci a costo base o 2× fa fallire il test.
- Fill **simulato** su prima quotazione indipendente, eseguibile, finale e
  con quantità sufficiente, effettiva **dopo** la decisione + 250 ms e resa
  disponibile entro 5 s dal target. Bid/ask, size, feed, venue, calendario,
  sessione, timestamp di evento/disponibilità e motivo di no-fill registrati.
  Ordine intero o nessun fill; niente midpoint come fill. Sui dati mancanti:
  ingressi non eseguiti, uscite da riprovare sulla prossima opportunità, nessuna
  imputazione. Il mid finale indipendente e i flussi di cassa marcano il NAV
  giornaliero e intraday; se manca un NAV richiesto, non lo si riporta in avanti.
- Costi base per lato: metà spread osservato rispetto al mid (buy all'ask,
  sell al bid), +5 bps di slippage avverso sul mid, +USD 0,50 per eseguito;
  cash non investito a rendimento 0 in entrambi. Stress fisso **2×**: costo di
  mezzo spread, slippage e commissione tutti raddoppiati; stessa sequenza di
  opportunità e modello di fill, replay con cash/rischio ricalcolati. Non sono
  stime di costi reali. Yahoo intraday è solo `study`, sempre
  `executable=False`; quote sintetiche sono escluse dai fill.
- Benchmark comune: paniere equiponderato dei quattro strumenti + cash
  (massimo 5% per asset e 20% totale), con quota investita fissata su sviluppo
  per approssimare il rischio di A0, senza stima sul holdout. Ribilanciamento
  alla prima opportunità mensile, costi e corporate action comuni. Pubblicare
  esposizione, beta/volatilità e deviazione realizzata dal rischio del benchmark,
  anche per A1; non attribuire a Intel l'intero rendimento direzionale.

## Esito, dipendenza e potenza (proposte numeriche)

**Primaria:** media giornaliera di `R_net(A1) − R_net(A0)` sul NAV,
alla chiusura della stessa seduta e a costo base, in bps. H0: Δ ≤ +1 bp/seduta;
direzione attesa Δ > +1. Per avanzare a review statistica: limite inferiore
unilaterale 95% > +1 bp e a 2× > 0 bp, zero violazioni hard, copertura e gate
ADR rispettati. **FAIL:** limite superiore unilaterale 95% ≤ +1 bp a base o ≤0
bp a 2×, violazione hard o fallimento osservato di un gate ADR. Altrimenti
**INCONCLUSIVE** se fra le soglie, copertura/potenza insufficienti, campione
non sigillato o misure/diagnostici richiesti non stimabili. Non trasformare
un p-value non significativo in prova di assenza di alpha.

Secondarie descrittive: Sharpe e MaxDD canonici (Sharpe daily × √252),
benchmark-relative net return, turnover, esposizione, code, tasso di esecuzione,
P&L per regime/fonte e differenziali base→2×. Nessuna selezione ex post su tali
slice. Markout `study` dalla pubblicazione e `executable` dopo decisione sono
diagnostiche distinte, non P&L degli ordini simulati.

- Appaiare per seduta, con lo stesso regime assegnato ex ante da dati PIT
  (alto/basso: mediana di sviluppo della volatilità SPY a 20 sedute, calcolata
  fino alla seduta precedente); mantenere insieme tutti gli asset correlati
  e fan-out/revisioni dello stesso cluster evento. Bootstrap accoppiato a
  blocchi contigui di 10 sedute, 20.000 repliche, seed 42071; se un cluster
  attraversa sedute, rendere indivisibile il suo intervallo e unire blocchi
  contigui che lo tagliano secondo mappa fissata prima del test. Sensibilità
  a 20 sedute descrittiva, mai per scegliere il CI. Rendicontare cluster,
  blocchi e ampiezza dell'intervallo, non trattare trade e asset come repliche.
- Finestra proposta prospettica di **750 sedute intere**, fissata una volta
  prima del freeze e comune ai due bracci. Pavimento di 60 blocchi effettivi
  e 100 cluster evento distinti con opportunità misurabile; serie NAV complete
  per l'endpoint primario. Copertura misurabile/eleggibile ≥90% globale e ≥80%
  per fonte, asset e regime prespecificati. Usare il flusso completo osservati
  → emessi → ricevuti → eleggibili → misurabili → misurati, non i soli accettati;
  denominatore ignoto/zero = `null`, con motivi (latenza, feed assente,
  dedup, sintetico, scaduto, corporate action, delisting). Non escludere a
  posteriori i periodi sfavorevoli o sostituire sessioni mancanti.
- Pianificazione, **non stima osservata**: con SD accoppiata 10 bps/seduta,
  alternativa di progetto +2,5 bps e alfa unilaterale 0,05, circa
  `((1,645+0,842)×10/(2,5−1))² ≈ 275` sedute indipendenti per 80% di potenza
  sulla primaria; design effect 2 implica circa 550 sedute. Prima del freeze
  confermare almeno 80% di potenza per il criterio congiunto base/2× mediante
  simulazione a cluster su solo sviluppo; si richiedono anche copertura,
  serie complete e dimensione effettiva adeguata. Se non regge, non aprire
  oppure `INCONCLUSIVE`; niente fermate anticipate o estensioni post-apertura.

## Registro trial e controllo overfitting

Dopo approvazione, usare [ResearchArtifactRegistry](../../../analytics/research/registry.py)
con `test_kind=alpha` e manifest/pin separati da veto e da EF-002. Su sviluppo:
append-only per **tutti** i trial e tentativi scartati/falliti, con trial ID,
parametri (anche varianti non selezionate), hash commit/dataset/manifest,
cutoff, split, seed, output/errore/degrado e `n_trials_cumulative`. Collegare
agli artefatti le serie OOS allineate dei trial e il motivo per le righe non
valide; non ridurre il denominatore DSR alle sole prove riuscite.

Applicare [ADR-017](../../ADR/ADR-017-backtest-overfitting-validation-upgrade.md)
su sviluppo e dati OOS ammissibili: DSR/PSR ≥0,95 e PBO <0,50, riportando
trial distinti, periodi, split utilizzabili e conteggi esclusi. CSCV/PBO
richiede almeno due candidati effettivi confrontabili; il controllo A0 non è
un trial aggiuntivo. CPCV di sviluppo proposto a 6 gruppi cronologici/2 test,
purge per finestra feature/label o cluster sovrapposto, embargo di 5 sedute
oltre il massimo orizzonte; riportare 15 split programmati, eseguiti e validi,
path OOS e dispersione. Nessuna ricerca di parametri sul holdout; quando
un controllo è indefinito si riporta `null` e si blocca la qualifica in assenza
di una decisione distinta ex ante. Non creare varianti per fabbricare PBO.

## Parametri di progetto e decisioni del revisore

`min_sessions=750`, `min_observations=750`, `min_eligible_signals=300`
(candidati direzionali deduplicati per identità-evento/asset/seduta),
`min_coverage_ratio=0,90` globale. Non contare revisioni, minuti ripetuti o
fan-out come cluster distinti. L'alternativa di progetto (MDE assoluto) è
**+2,50 bps/seduta base, +1,50 bps/seduta a 2×**, cioè +1,50 bps oltre
ciascuna soglia nulla. Su sviluppo, almeno 5.000 repliche esterne con gli
stessi blocchi nei quattro percorsi; il limite inferiore Monte Carlo al 95%
della potenza congiunta deve essere ≥80%. La stima analitica sopra è solo per
la primaria, non sostituisce la prova congiunta né la verifica al confine
per errore di I tipo ≤5% oltre incertezza Monte Carlo.

CSCV: sei sottoperiodi cronologici, tutte le 20 assegnazioni simmetriche
3/3 su sviluppo, minimo due candidati realmente distinti, con purge/embargo
e conteggio esplicito degli split invalidi. CPCV 6/2: 15 split (fino a 5
percorsi completi); pubblicare la distribuzione OOS completa e fermarsi se
non ricostruibile. DSR usa il numero cumulativo distinto per alpha, inclusi
i falliti; dichiarare separatamente le serie ammissibili per PBO. PSR ha
Sharpe di riferimento 0. Nessun gate ADR può essere sostituito dal bootstrap.

Il bootstrap proposto ricampiona **blocchi cronologici non sovrapposti**, non
singoli giorni. Spezza il calendario in blocchi di 10 sedute, unisce i vicini
se un `cluster_id` Intel attraversa il confine (dal primo all'ultimo giorno
UTC coperto), conserva l'ordine interno e usa gli stessi pesi per controllo,
trattamento e due regimi di costo. Riporta l'effettivo `(ΣL)²/ΣL²` e i limiti
percentili 5% e 95% (unilaterali); meno del 95% di repliche definite rende il
limite non misurato. Nessun endpoint è misurato se manca il percorso NAV
abbinato. L'harness sintetico verifica soglie globali e aritmetica; non stima la
potenza su sviluppo né esegue i gate ADR o le verifiche per strato del run reale.

Prima del freeze il revisore deve: (1) approvare ipotesi/endpoint, soglie,
regola di entrata, calendario/cutoff, universi e conteggi; (2) accettare modello
fill/no-fill, budget hard, benchmark, costi e parità; (3) validare i limiti di
copertura/qualità, mappa dei cluster e sizing con potenza e calibrazione su solo
sviluppo; (4) approvare DSR/PSR, CSCV/PBO e CPCV con registro completo dei tentativi;
(5) nominare custode indipendente e definire finestre/pin disgiunti da veto e
EF-002, verifica dei byte, log accessi e apertura unica. Nessuna scelta è già
firmata.

### Specifica verificabile offline

<!-- AC07_SPEC_BEGIN -->
```json
{
  "status": "DRAFT_NOT_FROZEN",
  "criterion_status": "OPEN",
  "holdout_freeze_sha256": "UNASSIGNED",
  "holdout_seal_id": "UNASSIGNED",
  "custodian": "PENDING_HUMAN",
  "opened_at": "NEVER",
  "single_open": true,
  "market_trials": 0,
  "planned_sessions": 750,
  "overfit": {
    "min_dsr": 0.95,
    "min_psr": 0.95,
    "pbo_upper_exclusive": 0.5,
    "cscv_groups": 6,
    "min_distinct_candidates": 2,
    "cpcv_groups": 6,
    "cpcv_test_groups": 2,
    "embargo_sessions": 5,
    "power_simulations": 5000
  },
  "design": {
    "test_kind": "alpha",
    "min_sessions": 750,
    "min_observations": 750,
    "min_eligible_signals": 300,
    "min_coverage_ratio": 0.9,
    "min_clusters": 100,
    "min_effective_blocks": 60,
    "block_sessions": 10,
    "bootstrap_reps": 20000,
    "seed": 42071,
    "one_sided_confidence": 0.95,
    "min_joint_power": 0.8,
    "min_base_bps": 1,
    "min_stress_bps": 0,
    "mde_base_bps": 2.5,
    "mde_stress_bps": 1.5
  }
}
```
<!-- AC07_SPEC_END -->

## Holdout sigillato — campi intenzionalmente vuoti

| Campo da compilare solo nella futura preregistrazione approvata | Valore |
| --- | --- |
| Intervallo prospettico e cutoff UTC | |
| SHA-256 del manifest congelato e pin input/holdout | |
| Custode indipendente e data autorizzata di apertura | |
| `holdout_freeze_sha256` | `UNASSIGNED` |
| `holdout_seal_id` (SHA-256 dei byte, riserva esclusiva nel registro) | `UNASSIGNED` |
| `custodian` | `PENDING_HUMAN` |
| `opened_at` | `NEVER` |
| Log accessi e ricevuta dell'unica apertura | Nessun accesso; `single-open` obbligatorio |

Il custode congela prima criterio, codice e input di sviluppo; sigilla i byte
confermativi senza mostrarli agli analisti, attesta separazione temporale e
assenza di consultazioni e autorizza una sola apertura con hash corrispondenti.
Niente peek, retry o sostituzione post apertura. Questo documento non cambia
Stage 1 (solo osservazione, `advisory_multiplier=1.0`) o l'autorità di trading:
G5/G6 `REJECTED`, Lane B `REJECTED_TREE_INTEGRITY`; `SHADOW`,
`EVALUATION`, `FUNDED` e `LIVE` restano disabilitati. Un risultato futuro
non autorizza ordini o promozioni.
