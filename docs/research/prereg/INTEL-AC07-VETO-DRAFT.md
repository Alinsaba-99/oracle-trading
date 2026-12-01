# INTEL-AC07-VETO — protezione del drawdown senza perdita eccessiva di Sharpe

**DRAFT_NOT_FROZEN · AC-07: OPEN — non esecutiva.**
**Revisore: PENDING_HUMAN_SIGN_OFF · 0 holdout aperti · 0 trial di mercato.**
Nessun holdout identificato/acquisito/aperto, nessun trial di mercato eseguito o registrato,
nessuna stima osservata. [AC-07](../../ACCEPTANCE_CRITERIA_LIVE_PROMOTION.md#ac-07--pre-registrare-lablation-separare-test-alpha-e-test-veto)
resta aperto. Questo test non è il test alpha; non condivide il suo holdout
confermativo né quello di EF-002 e non è condizionato dal risultato di alpha.

## Ipotesi operativa e ablation

Il veto evita nuovi ingressi long durante uno shock negativo ben identificato;
un miglioramento del drawdown è utile solo se il costo di opportunità resta
entro il margine Sharpe. Replay offline di **V0 senza veto** contro **V1 con
veto**, stesso segnale base non-Intel: a ogni minuto RTH, proporre un ingresso
long quando il rendimento sugli ultimi 15 minuti di mid indipendenti e noti
supera +10 bps. Nessun segnale di entrata Intel. V1 respinge soltanto il nuovo
rischio sull'asset in presenza di un impatto Intel diretto negativo (`hop=0`,
`expected_sign=-1`, `INSTITUTIONAL_CONFIRMED` o `CORROBORATED`), non scaduto e
già durevolmente disponibile. Per identità e asset vale la revisione più alta
nota al cutoff; il blocco dura al massimo fino a 15 minuti dalla pubblicazione
e termina prima se il segnale scade o una revisione lo revoca. Duplicati non
prolungano la finestra; dedup per `(signal_id, revision, asset)`, senza
riscrittura temporale. Congelare queste regole. Uscite, stop e
riduzione rischio passano sempre; nessuna liquidazione o leva è indotta da
Intel. Dati Intel mancanti non sono prova di assenza di shock: nessun veto
inventato, registrare e applicare il veto di copertura sul **test**, non al
trading. V0/V1 rispettano sempre gli hard guard comuni.

- Paniere proposto SPY, QQQ, AAPL, MSFT, cash USD long/flat; claims limitati a
  questo paniere. Fissare ogni identità e membership PIT, corporate action,
  calendario US cash di listing, chiusure straordinarie e delisting come allora
  conosciuti. Non sostituire asset delistati con i superstiti o prezzi grezzi
  con serie aggiustate ex post. Corporate action e cash dividend entrano nel
  NAV senza doppio conteggio.
- Clock UTC, sedute regolari `America/New_York` fissate prima del run. Decisioni
  per minuto dal minuto 15 fino a 20 minuti prima della chiusura, dati effettivi
  e disponibili al cutoff; uscita comune dopo 15 minuti dal fill e comunque
  prima della chiusura. Uscite e stop precedono gli ingressi; ordine per simbolo
  stabile. Se l'uscita non può essere eseguita, registrare e ritentare alla
  prossima opportunità valida, senza cancellare l'esposizione o inventare fill.
  Entrambi iniziano dallo stesso stato di portafoglio e condividono opportunità,
  benchmark e calendario, non per forza i trade realizzati.

## Parità di budget, fill, costi e benchmark

- USD 100.000 iniziali per braccio; long/flat, azioni intere, zero leva e short,
  un lotto per simbolo, massimo USD 5.000 per asset e USD 20.000 lordi (e
  rispettivamente 5% e 20% del NAV), USD 20.000 di nuovi acquisti per seduta,
  cash non negativo incluse commissioni. Stop comune ai nuovi ingressi a
  −1% dal NAV di apertura o −5% dal picco osservato di NAV. Congelare soglie,
  limiti, regole per gap e precisione, e verificare **zero violazioni hard**
  per ciascun braccio in entrambi gli scenari. Nessun aumento del budget
  di V1 per compensare i trade bloccati; meno esposizione realizzata è una
  conseguenza da misurare, non un obiettivo manipolato ex post.
- Primo bid/ask indipendente, finale, reale, eseguibile, size sufficiente per
  l'intero ordine, effettivo dopo decisione +250 ms e disponibile entro 5 s
  dal target. Unico simulatore, regole di no-fill e mark-to-market comuni;
  registra lag, feed, venue, sessione e disponibilità. Valutare il NAV con mid
  finali indipendenti e flussi di cassa; non riempire NAV mancanti. Yahoo
  intraday è solo `study` (`executable=False`) e quote sintetiche sono
  escluse da fill e misure eseguibili. Nessun accesso a un broker o conto.
- Costo base a lato: mezzo spread osservato, +5 bps slippage sul mid, +USD
  0,50 commissione per eseguito. A **2×** raddoppiare **tutte** le componenti e
  rieseguire con lo stesso modello, ricalcolando NAV/cash/guard; cash residuo
  a rendimento zero. Parametri simulati: non una stima osservata dei costi.
- Benchmark comune di paniere equiponderato + cash (cap 5% per asset, 20%
  totale); peso investito calibrato solo su sviluppo per approssimare il
  rischio di V0, poi fisso, ribilanciamento alla prima opportunità mensile;
  costi e corporate action comuni. Riportare rischio realizzato rispetto al
  benchmark e, come diagnostica non confermativa, V0 riscalato all'esposizione
  di V1 per quantificare il semplice effetto cash. Non selezionare il risultato
  usando un confronto con benchmark ricalibrato sul holdout.

## Co-primarie, soglie e decisione proposta

- **Superiorità drawdown:** `ΔMaxDD = MaxDD(V0) − MaxDD(V1)` (MaxDD positivo
  dal picco al minimo del NAV giornaliero netto, inclusa l'origine); minimo
  sostanziale **+1,00 punto percentuale**. H0: ΔMaxDD ≤ +1,00 pp.
- **Non inferiorità Sharpe:** `ΔSharpe = Sharpe(V1) − Sharpe(V0)`; margine
  massimo di deterioramento **−0,10** unità annualizzate. H0: ΔSharpe ≤ −0,10.
  Usare [metriche canoniche ADR-021](../../ADR/ADR-021-canonical-performance-metrics.md),
  252 sedute/anno; Sharpe degeneri e campioni senza NAV completi non misurabili.
- **Criterio congiunto**: entrambe le soglie devono essere superate dai limiti
  inferiori unilaterali 95%, tanto a costi base quanto a 2×, con zero violazioni
  hard e potenza/copertura/gate ADR sufficienti. È un intersection–union test,
  non si sceglie fra gli endpoint o fra i due costi. **FAIL:** almeno un limite
  superiore unilaterale 95% ≤ soglia corrispondente, violazione hard o gate ADR
  osservato fallito. **INCONCLUSIVE:** intervallo attraversa la soglia, potenza
  o copertura sotto pavimento, qualità/serie insufficiente, diagnostica ADR
  non stimabile o holdout non valido. Nessun risultato di alpha supplisce.
- Secondarie: differenziale di NAV netto ed esposizione, expected shortfall
  giornaliero al 95%, tempo sotto il picco, MaxDD intraday, opportunità vetoate,
  perdita evitata e upside perso contro il percorso V0, per cluster/regime.
  Solo descrittive, non una ricerca del sottogruppo che passa. Riportare i
  conteggi di intent bloccati e di riduzioni rischio non bloccate.

## Copertura, metodo di intervallo e sizing

750 sedute complete **prospettiche**, in un intervallo fissato prima del freeze
se approvato. Non riutilizzare né estendere il periodo osservato per alpha.
Obiettivi minimi: ≥60 blocchi effettivi e ≥100 cluster veto indipendenti nella
mappa di dipendenza (non ticker o trade). Calcolare la copertura sui candidati
V0 anche quando V1 è piatto: ≥95% di minuti di decisione con salute del feed
Intel attestata e ≥90% di opportunità eleggibili *misurabili* globalmente,
≥80% per asset, fonte e regime prespecificati; riportare separatamente il
rapporto sugli eventi negativi ricevuti. Denominatori dal funnel osservati →
emessi → ricevuti → eleggibili → misurabili → misurati. Non usare i soli veto
eseguiti; assenza, disconnessione, duplicati, scadenza, quote non valide e
assenza corporate action hanno motivi distinti. Copertura ignota o N=0 vale
`null`, non zero né successo; NAV mancante non è sessione piatta.

Appaiamento per seduta/regime, senza resampling indipendente degli asset o
degli shock. Regime proposto: volatilità SPY a 20 sedute, nota prima della
seduta, sopra/sotto la mediana di sviluppo congelata. Tenere insieme i ticker
correlati, cluster evento e revisioni; bootstrap accoppiato dei rendimenti
cronologici a blocchi da 10 sedute, unendo quelli che tagliano cluster evento
multigiorno. 20.000 repliche e seed 42072. Ricomporre entrambe le traiettorie
NAV a partire dall'origine a ogni replica, ricalcolare MaxDD e Sharpe senza
mediare drawdown per blocco, e riportare intervalli unilaterali verificando
la calibrazione su simulazioni di sviluppo; sensibilità con 20 sedute solo
descrittiva. Campionare lo stesso blocco in tutti i bracci/scenari. Se il
ricampionamento non copre adeguatamente il rischio di coda o è dominato da
un evento, `INCONCLUSIVE`, non indipendenza i.i.d.

Potenza **attesa da dimostrare ex ante**, non osservata: su sviluppo usare
traiettorie simulate in coppia con vol e cluster conservati, alternativa di
progetto a base **e** 2× ΔMaxDD +2,00 pp e ΔSharpe 0,00; stimare probabilità
congiunta di superare i quattro limiti su 750 sedute (≥5.000 repliche esterne,
Monte Carlo CI), inclusi gap e cluster estremi. Disegno accettabile solo se il
limite inferiore Monte Carlo 95% della potenza congiunta è ≥80% e la verifica
al confine di non inferiorità/superiorità non mostra errore di I tipo >5%
oltre incertezza Monte Carlo. Come controllo di fattibilità, assumendo
normalità locale, per circa 95% di potenza marginale servirebbe SE di
ΔMaxDD ≤0,304 pp e di ΔSharpe ≤0,0304 (distanza dalla soglia / 3,29; quattro
marginali al 95% danno un limite congiunto ≥80%). Non assumere il MaxDD normale;
fa fede la simulazione con dipendenza. Se non si ottiene potenza credibile
prima del freeze, non aprire. Dopo apertura niente rivalutazione delle soglie
né stop/estensione opportunistici: esito `INCONCLUSIVE` se sotto pavimento.

## Trial accounting e riserva confermativa

Usare [ResearchArtifactRegistry](../../../analytics/research/registry.py) con
`test_kind=veto`, un manifest distinto; nessuna condivisione di trial con alpha.
Registrare append-only tutte le decisioni di modello/tuning e i trial eseguiti
(compresi abortiti, scartati, invalidi): ID, prereg/dataset pin, commit, ambiente,
finestre e split, parametri, seed, risultato o motivo di assenza, output hash
e `n_trials_cumulative`. Salvare le serie allineate per ogni candidato valutabile.

Controlli [ADR-017](../../ADR/ADR-017-backtest-overfitting-validation-upgrade.md):
DSR/PSR ≥0,95, PBO <0,50 su campioni OOS di sviluppo quando definiti;
riportare numero totale di trial distinti, righe allineate ammesse a CSCV/PBO
(≥2 candidati effettivi, non contare V0 per convenienza), periodi, split e
cause di esclusione. CPCV propone 6 gruppi cronologici/2 test (15 split),
purge dei label e degli eventi sovrapposti, embargo 5 sedute oltre orizzonte
massimo, senza tuning confermativo. Nessun PASS su PBO non definito o serie
Sharpe degenere; `null` e blocco salvo specifica approvazione ex ante. Questi
controlli di selezione non rimpiazzano MaxDD e non inferiorità.

## Parametri di progetto e decisioni del revisore

`min_sessions=750`, `min_observations=750`, `min_eligible_signals=300`
(candidati V0 deduplicati per identità-evento/asset/seduta),
`min_coverage_ratio=0,90` globale sulle opportunità eleggibili. I pavimenti di
salute del feed 95% e copertura per strato 80% valgono in aggiunta. Sono design
quantitativi, non numerosità osservate. MDE di progetto: **ΔMaxDD +2,00 pp** e
**ΔSharpe 0,00** a entrambi i costi, cioè +1,00 pp e +0,10 oltre le null.

CSCV: sei sottoperiodi cronologici, tutte le 20 assegnazioni simmetriche
3/3 di sviluppo, minimo due candidati distinti; pubblicare il numero degli
split utilizzabili. CPCV 6/2: 15 split, fino a 5 percorsi completi, con
purge di feature/label/eventi che si sovrappongono ed embargo indicato sopra.
Sharpe di riferimento PSR 0; DSR usa il conteggio cumulativo veto, inclusi i
fallimenti. Distinguere trial non valutabili e ipotesi di selezione; niente
sostituzioni opportunistiche di PBO/DSR.

Il bootstrap proposto ricampiona **blocchi cronologici non sovrapposti**, non
singoli giorni. Spezza il calendario in blocchi di 10 sedute, unisce i vicini
se un `cluster_id` Intel attraversa il confine (dal primo all'ultimo giorno
UTC coperto), conserva l'ordine interno e usa gli stessi pesi per controllo,
trattamento e due regimi di costo. Riporta `(ΣL)²/ΣL²` e i limiti percentili
5% e 95% (unilaterali); meno del 95% di repliche definite rende il limite non
misurato. Nessun endpoint è misurato se manca il percorso NAV abbinato.
L'harness sintetico verifica soglie globali e aritmetica, non la calibrazione
su sviluppo, i gate ADR o le verifiche per strato del run reale.

Prima del freeze il revisore deve: (1) approvare perimetro del veto, co-primarie,
margini, calendario/cutoff e universi; (2) accettare modello fill/no-fill,
budget hard, benchmark, costi e parità; (3) validare qualità e copertura incluse
salute feed, cluster e potenza/calibrazione congiunta su solo sviluppo; (4)
approvare DSR/PSR, CSCV/PBO e CPCV con registro completo dei tentativi; (5)
nominare custode indipendente e fissare finestre e pin disgiunti da alpha ed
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
    "test_kind": "veto",
    "min_sessions": 750,
    "min_observations": 750,
    "min_eligible_signals": 300,
    "min_coverage_ratio": 0.9,
    "min_clusters": 100,
    "min_effective_blocks": 60,
    "block_sessions": 10,
    "bootstrap_reps": 20000,
    "seed": 42072,
    "one_sided_confidence": 0.95,
    "min_joint_power": 0.8,
    "min_dd_improvement_pp": 1,
    "sharpe_noninferiority_margin": 0.1,
    "mde_dd_improvement_pp": 2,
    "mde_sharpe_delta": 0
  }
}
```
<!-- AC07_SPEC_END -->

### Holdout sigillato — campi intenzionalmente vuoti

| Campo da compilare solo nella futura preregistrazione approvata | Valore |
| --- | --- |
| Intervallo prospettico e cutoff UTC, disgiunti da alpha/EF-002 | |
| SHA-256 del manifest congelato e pin input/holdout | |
| Custode indipendente e data autorizzata di apertura | |
| `holdout_freeze_sha256` | `UNASSIGNED` |
| `holdout_seal_id` (SHA-256 dei byte, riserva esclusiva nel registro) | `UNASSIGNED` |
| `custodian` | `PENDING_HUMAN` |
| `opened_at` | `NEVER` |
| Log accessi e ricevuta dell'unica apertura | Nessun accesso; `single-open` obbligatorio |

Il custode, non l'analista, mantiene il sigillo dei byte e il log; pin immutabili
per codice, dati e criteri e una sola apertura verificata. Nessuna osservazione
intermedia e niente retry. Stage 1 rimane osservativo con
`advisory_multiplier=1.0`, senza modifica di sizing, guard o ledger reali.
G5/G6 restano `REJECTED`, Lane B `REJECTED_TREE_INTEGRITY`; `SHADOW`,
`EVALUATION`, `FUNDED`, `LIVE` restano disabilitati. Il protocollo non
costituisce approvazione o autorizzazione di promozione.
