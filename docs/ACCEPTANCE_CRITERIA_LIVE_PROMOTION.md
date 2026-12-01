# Criteri di accettazione — piano di promozione Oracle

**Data:** 2026-11-30
**Revisione:** 1 (registrazione iniziale)
**Natura:** contratto di accettazione del piano. **Non** è un report di verifica, **non** è evidenza,
**non** è una matrice gate/stato, **non** propone un gate e **non** autorizza alcun passaggio di modo.
I blocchi «Rilievo nel tree attuale» fotografano la baseline `cb36b4fb6a93` prima del refactor:
percorsi e comportamenti lì descritti possono essere cambiati. I criteri e il §0 restano invariati.

> **Verdetti correnti, invariati:** G5 research truth = **REJECTED**; G6 paper = **REJECTED**;
> Lane B = **REJECTED_TREE_INTEGRITY** (BL-726/BL-727); G7-G9 = **NOT_STARTED**.
> SHADOW, EVALUATION, FUNDED, LIVE = **DISABLED** come modi di trading.
> Lo Stage 1 Intel è una misura shadow *osservativa* (log, moltiplicatore 1.0): non è il modo
> SHADOW e non autorizza ordini.
>
> L'unica matrice gate/stato autoritativa resta `docs/ORACLE_AUTOPILOT_STATUS.md`.
> Nessun criterio qui sotto, anche se superato, apre live: al massimo autorizza a dire che *quel*
> punto del piano non è respinto. La promozione resta una decisione separata, per canale, con
> preregistrazione e approvazione umana (ADR-012, ADR-023).

## 0. Regola di lettura

1. **Criterio di accettazione ≠ risultato.** Questo file descrive cosa deve essere vero e quale
   artefatto lo dimostra. Non contiene misure indipendenti e non contiene nessun "PASS".
2. Un AC si chiude solo con un artefatto versionato che riporti: comando, commit/tree hash,
   ambiente (versione DB, DSN usa-e-getta, modalità), input congelati e loro sha256, output e
   sha256, conteggi **selezionati / eseguiti / saltati**, revisore e data.
3. **Zero test raccolti non è PASS. Lo skip di un caso obbligatorio non è PASS.** Una suite verde
   non copre un criterio che non contiene quel caso.
4. Le asserzioni del tipo "il codice fa X" sono rilievi di lettura, non misure. Se il criterio
   chiede un comportamento sotto guasto, serve il guasto iniettato e l'osservazione dell'effetto.
5. I marker `[x]` del BACKLOG non sono evidenza. Tre marker di questo tree sono già in
   contraddizione con il loro stesso testo: vedi §2.
6. Il replay a latenza sintetica è uno strumento separato e va etichettato come tale: non prova
   la latenza osservata.
7. **UNMEASURED → `null`, mai `0`.** Vale per qualunque campo, report, media o hit rate.

### Template di chiusura (da compilare, non da compilare a memoria)

```text
AC-xx: <nome>
Verifica: <script/test> @ commit <sha>
Ambiente: <DB versione, immagine/container, DSN disposable, mode>
Input congelati: <path> sha256=<...>
Output: <path> sha256=<...>
Selezionati / eseguiti / saltati: <n> / <n> / <n>   (skip obbligatori: 0)
Sub-check: <elenco, tutti osservati>
Esito: <solo se tutti i sub-check sono osservati>
Revisore: <nome> <data>
```

## 1. Registro dei criteri

Stato corrente, uniforme: **APERTO — nessuna firma umana.** I pacchetti tecnici locali
per AC-01–06 e AC-08 sono in [`docs/evidence/ac/`](evidence/ac/); AC-01 è a scope parziale
(cash PAPER, nessun broker esterno). I draft alpha e veto di AC-07 non sono evidenze; AC-09
resta senza pacchetto. Per i limiti attuali usare le sezioni `Resta OPEN` dei pacchetti. Le
righe «Rilievo» e le motivazioni sotto ogni stato sono la fotografia storica iniziale,
non una descrizione dello stato di Lean v3 o verdetti di esecuzione.

---

### AC-01 — Cash PAPER operativo separato dai percorsi PostgreSQL legacy

**Criterio.** Il cash PAPER operativo deve essere un percorso proprio e circoscritto:
`execution/application_service.py::_submit_durable` usa `PaperExecutionRepository`, un fill
integrale, la verifica del rischio e la registrazione nella transazione del conto. Non è
equivalente a `core/oms_postgres.py::record_fill`. Separazione dichiarata: il repository canonico
è distinto dal replay diagnostico (`HANDOFF.md:12-15`).

**Evidenza minima.** PostgreSQL usa-e-getta, database nuovo, ruolo di scrittura distinto dal
ruolo di lettura, versione migrazione registrata. Cinque prove, ognuna con l'effetto contabile
contato su `orders`, `fills`, `paper_cash_entries`, `positions`, `outbox`:

1. **Retry identico dopo riavvio del processo** (e dopo perdita di connessione): stessa ricevuta
   — `order_id`, `fill_id`, `broker_order_id`, `filled_at`, quantità, prezzo, commissione — e un
   solo effetto contabile per tabella.
2. **Stessa chiave, richiesta diversa** (side, quantità, strumento, strategia o source cambiati):
   conflitto esplicito, zero mutazioni, nessun secondo ordine/fill.
3. **Stessa chiave su due conti**: due effetti indipendenti, nessuna collisione; `find` di ciascun
   conto vede solo il proprio.
4. **Errore prima del commit**, iniettato dopo ciascuna scrittura (ordine, fill, cassa, posizione,
   outbox): zero righe residue, `reconcile()` pulito, nessuna ricevuta parziale.
5. **Errore dopo il commit ma prima della risposta al chiamante**: il retry ricostruisce la stessa
   ricevuta, senza un secondo effetto.

Per un broker esterno: esito incerto → **riconciliare prima di qualsiasi nuovo invio**, mai
ritentare alla cieca. Lo stato dell'intento deve essere durevole e la riconciliazione deve
precedere il nuovo invio.

**Cosa non conta.** "5 passed" su un albero diverso; il fake repository dei test unitari; il
marker `pytest.mark.integration`; la somiglianza dei nomi dei metodi.

**Rilievo nel tree attuale.**

- La separazione strutturale esiste: il servizio importa `PaperExecutionRepository`
  (`execution/application_service.py:16-23`), apre `account_transaction()`
  (`execution/application_service.py:196`), esige un solo fill integrale
  (`execution/application_service.py:219-220`), ricontrolla il rischio sul fill
  (`execution/application_service.py:227-228`) e registra nella stessa transazione
  (`execution/application_service.py:229-236`).
- Il repository usa `FOR UPDATE` sull'account e una transazione per conto
  (`core/paper_execution_repository.py:100-116`), scrive ordine/fill/cassa/posizione/outbox nella
  stessa transazione (`core/paper_execution_repository.py:337-410`) e riconcilia prima del commit.
  Il vincolo `UNIQUE (account_id, client_order_id)` è in `db/schema.sql:107-108`, l'unicità del
  fill in `db/schema.sql:137-139`.
- `find` è filtrato per `account_id` e solleva `PaperOrderConflictError` se l'hash della richiesta
  differisce (`core/paper_execution_repository.py:254-266`).
- **Non coperto dai test presenti:** il caso "stessa chiave, richiesta diversa" non è importato
  da nessun test (`PaperOrderConflictError` non compare sotto `tests/`); non c'è un caso
  "stessa chiave su due conti"; non c'è confronto byte-a-byte della ricevuta. I test coprono
  riavvio, rollback post-scrittura, concorrenza della *stessa* richiesta, scope del conto e ruolo
  di lettura (`tests/integration/test_paper_execution_postgres.py:87,133,178,255,326`).
- `record_fill` legacy è effettivamente non equivalente: legge l'ordine, esegue
  `INSERT ... ON CONFLICT (fill_id) DO NOTHING` (`core/oms_postgres.py:202-215`) e poi aggiorna
  **incondizionatamente** l'ordine (`core/oms_postgres.py:217-231`). Un fill duplicato non viene
  inserito ma l'ordine viene incrementato di nuovo; non c'è una transazione esplicita attorno a
  insert + update + ledger; il ledger è chiamato dopo l'update (`core/oms_postgres.py:234-243`).
  Il test di integrazione di questo adapter è per giunta saltato per "API mismatch"
  (`tests/integration/test_postgres_ledger_oms.py:107-115`).
- Per un broker esterno non esiste ancora uno stato `pending/unknown` né una procedura
  "riconcilia, poi invia": `recover()` non risottomette, ma non c'è un invio esterno da riconciliare
  (`core/paper_execution_repository.py:123-126`). Il paper v1 è full-fill market: non può produrre
  ordini pendenti (vedi AC-09).

**Stato:** APERTO. Il sottocaso paper è coperto in forma parziale da test non indipendenti; i casi
2, 3, 5 e il broker esterno non hanno evidenza.

---

### AC-02 — Il verdetto Intel è osservativo, non un'autorizzazione

**Criterio.** `ACCEPTED_ENTRY` in `core/events/intel_bridge.py` è un esito osservativo; il
moltiplicatore shadow resta `1.0`. Il fail-safe è asimmetrico: Intel assente → nessuna influenza
Intel; dati di mercato, stato del conto o riconciliazione non affidabili → nessun aumento di
esposizione. La riduzione non va eseguita alla cieca se posizione o mercato sono incerti. Con
kill-switch attivo o stato incerto: zero nuove esposizioni anche se il segnale quant è valido.

**Evidenza minima.** Matrice deterministica a parità di input, con la stessa timeline e lo stesso
stato di conto congelati:

| Caso | Cosa si varia | Cosa deve restare identico |
|---|---|---|
| Controllo Stage 1 | nessun Intel caricato | sequenza ordinata di intenti e verdetti |
| Intel sano | `ACCEPTED_ENTRY` | sequenza, sizing, veto |
| Intel assente | nessun segnale | sequenza |
| Intel stale | quote/feed oltre soglia | sequenza |
| Intel non decodificabile | payload corrotto/schema ignoto | sequenza |
| Intel degradato | watchdog tripped | sequenza |

Confronto esatto su: id degli intenti, strumento, side, quantità, prezzo di riferimento, ordine di
emissione, esito del rischio, righe di ledger (delta = 0 dal bridge). Poi, separatamente:

- kill-switch attivo + segnale quant valido → zero nuovi intenti;
- stato posizione/mercato incerto → nessuna riduzione alla cieca;
- bridge spento/lento/NATS giù → il risk loop continua con la sua cadenza dichiarata.

**Cosa non conta.** Il commento `shadow: log only`; il fatto che oggi nessun modulo di produzione
importi il bridge; un moltiplicatore `1.0` letto in un dataclass; "NATS non blocca" senza un risk
loop concorrente misurato.

**Rilievo nel tree attuale.**

- `ACCEPTED_ENTRY` è dichiarato esito advisory (`core/events/intel_bridge.py:330-335`) e il
  moltiplicatore è pinnato a `1.0` sia nella decisione (`core/events/intel_bridge.py:389`) sia
  nella salute degradata (`core/events/intel_bridge.py:555-561`).
- **Zero effetto sul ledger oggi è vero per assenza di collegamento, non per una protezione
  testata**: nessun modulo di `core/`, `execution/`, `application/`, `policy/`, `apps/` importa il
  bridge o il runner; gli unici importatori sono i test e lo script di valutazione. Il verso
  architetturale permette però a `execution` di importare `core`
  (`tests/unit/test_architecture_boundaries.py:64`), quindi nulla impedisce un cablaggio futuro nel
  risk path. Serve un test di confine esplicito, non un'inferenza.
- Il gate non riceve stato del conto né riconciliazione: la firma è
  `evaluate(signal, now_ns=...)` (`core/events/intel_bridge.py:385`); l'igiene è su quote,
  novelty e dominio (`core/events/intel_bridge.py:403-469`). "Conto o riconciliazione non
  affidabili → nessun aumento" non è esprimibile nel codice attuale: manca l'input, non solo il test.
- **Non c'è ammissione di confluence**: nessun controllo `T0_PRIMARY` /
  `INSTITUTIONAL_CONFIRMED`, nessun `independence_group`, nessun conteggio di due gruppi concordi.
  Qualunque asset routable e tradable con `novelty_score != 0` cade nel ramo
  `ACCEPTED_ENTRY` (`core/events/intel_bridge.py:446-469`). La confidence cap riduce un numero, non
  esclude il segnale. Un T1/T2 isolato riceve quindi lo stesso verdetto osservativo di un T0
  confermato.
- Non esiste alcun percorso di riduzione: `AdvisoryAction` non ha `REDUCE`/`EXIT`
  (`core/events/intel_bridge.py:330-335`) e il bridge non chiama `submit_intent`. La parte
  "riduzione non alla cieca" del criterio è quindi non implementata, non solo non verificata.
- Kill-switch: il percorso CLI paper lo dichiara assente — cancel e kill restituiscono 2 con un
  messaggio esplicito (`apps/cli/trade_commands.py:152-162`). `core/kill.py` è un flatten del broker
  in un processo separato, non uno stato persistente che blocchi nuovi intenti. Il runner paper
  emette un alert kill-switch dopo 3 fallimenti consecutivi e interrompe il ciclo
  (`execution/runner.py:641-648`): è un arresto del loop, non un gate sull'esposizione.
- Il banco di prova "risk loop non bloccato" non esiste perché il bridge non è nel loop. Vale come
  requisito per il cablaggio futuro, non come prova presente.

**Stato:** APERTO. La proprietà "zero effetti" oggi è vera per isolamento; non è dimostrata da un
test di equivalenza né difesa da un guard architetturale.

---

### AC-03 — Registrare quando il trading poteva davvero conoscere l'evento

**Criterio.** Il tempo dichiarato dalla fonte, l'ingestione in Intel, la pubblicazione e il
`decision_time` del trading non sono intercambiabili. In `IntelShadowRunner.poll_once` il `now` di
default è campionato **prima** della fetch e riusato per il batch: `ts_received_ns` non dimostra
quindi il primo istante di ricezione effettiva.

Una revisione diventa eleggibile solo dopo: pubblicazione, disponibilità delle fonti usate e
visibilità durevole al consumer. È utilizzabile solo **prima della scadenza**. Zero input futuri
nelle decisioni. Non imputare timestamp mancanti dalla data dell'evento. Replay a latenza sintetica
separato dalla prova osservata.

**Evidenza minima.** Fixture con:

- `ts_event`, `ts_ingest`, `ts_triaged`, `ts_published`, `ts_received`, `decision_time` distinti e
  tracciati, senza sostituzioni;
- arrivo lento: `ts_received` campionato per messaggio dopo la consegna, non una volta per batch;
- timestamp pubblicato nel futuro rispetto a `decision_time` → non eleggibile;
- revisioni fuori ordine (rev 3 prima di rev 2) → rev 2 non applicata, rev 3 resta; duplicato della
  stessa revisione → un solo effetto; parità di timestamp → tie-break deterministico dichiarato;
- confine TTL: `decision_time = expiry-1`, `= expiry`, `> expiry` → eleggibile, non eleggibile,
  non eleggibile, con la **scadenza dichiarata dalla fonte**;
- visibilità durevole: il consumer può rileggere l'evento dall'archivio dichiarato dopo un restart;
  un evento solo in memoria non è eleggibile;
- fonti usate non disponibili → non eleggibile, con causa registrata;
- latenza sintetica: file/flag separato, mai mescolato al campione osservato.

**Cosa non conta.** Un unico `now` pre-fetch; `ts_received_ns = decision.now_ns`; la scadenza
ricalcolata dal consumer al posto di quella dichiarata; la deduplica per `signal_id` spacciata per
ordinamento di revisione; un `now` iniettato nel test che coincide con la ricezione reale.

**Rilievo nel tree attuale.**

- `poll_once` campiona `now = clock_ns()` **prima** di `subscription.fetch(...)` e lo passa a ogni
  messaggio (`core/events/intel_shadow_runner.py:227-258`). Il ritardo della fetch (timeout 5 s) è
  attribuito alla ricezione: il timestamp è permissivo, non conservativo.
- Il record shadow scrive `"ts_received_ns": decision.now_ns`
  (`core/events/intel_shadow_runner.py:145-148`): è il tempo di valutazione, non la ricezione.
- La scadenza è **ricalcolata** come `ts_published_ns + half_life_sec`, ignorando il campo
  `expires_at_ns` del contratto (`core/events/intel_bridge.py:397-402`), mentre
  `AdvisorySignal.is_expired_at` usa proprio `expires_at_ns`
  (`core/events/intel_bridge.py:267-274`). Due definizioni di TTL nello stesso file; il gate non usa
  quella dichiarata.
- Non c'è controllo `ts_published_ns <= now_ns`: un segnale pubblicato nel futuro ha una scadenza
  futura e viene accettato. Il validatore confronta `ts_triaged_ns` e `ts_published_ns` con
  `ts_ingest_ns`, ma **non impone** `ts_triaged_ns <= ts_published_ns`
  (`core/events/intel_bridge.py:259-265`): l'ordine dichiarato nel messaggio di errore non è quello
  verificato.
- **Non esiste il campo `revision`** nel contratto `AdvisorySignal`
  (`core/events/intel_bridge.py:158-184`). La deduplica è per `signal_id`
  (`core/events/intel_bridge.py:278-322`): una revisione o è un nuovo segnale non collegato, o è
  scartata come duplicato. La fixture "revisioni fuori ordine" non è esprimibile senza cambiare
  contratto.
- La visibilità durevole non è verificata: `ACK` significa che il consumer ha decodificato, non che
  l'evento sia rileggibile dall'archivio dopo un restart.
- L'adapter di valutazione **imputa** i timestamp mancanti: `ts_ingest_ns = ts_triaged_ns =
  ts_published_ns`, `half_life_sec = 3600`, `expires_at_ns = published + 1h`, e ricostruisce il
  segnale con `model_construct` saltando la validazione
  (`scripts/eval_intel_shadow_markout.py:163-186`).

**Stato:** APERTO. `ts_received_ns` non prova la ricezione; revisioni e input futuri non sono
rappresentabili nel contratto attuale.

---

### AC-04 — Un ACK non è una decisione persistita

**Criterio.** `_append_decision` scrive su JSONL solo se configurato e intercetta gli errori;
`poll_once` può comunque fare ACK del messaggio decodificato. La deduplica in memoria non copre un
restart.

**Evidenza minima.** Deduplica durevole e registrazione della decisione (o del lavoro pendente)
nella **stessa transazione**. ACK solo dopo commit. Guasti iniettati:

- prima del commit → nessun ACK, nessun record, il messaggio viene riconsegnato;
- dopo il commit ma prima dell'ACK → riconsegna, il consumer trova il record durevole e fa ACK
  senza una seconda decisione;
- I/O del log d'appoggio fallito → errore ritentabile, non ACK;
- poison → quarantena durevole lato trading, poi termine; con traccia di causa e contatore;
- retention dichiarata superata → replay dell'archivio, ancora un solo record per
  `(event, revision)`;
- backpressure e NATS indisponibile → il risk loop non si blocca e non perde la propria cadenza.

**Cosa non conta.** Il contatore `log_errors`; il flush su file; l'ACK "perché il decode è andato";
la LRU in memoria; un `term()` immediato per poison.

**Rilievo nel tree attuale.**

- `_append_decision` è un no-op se `shadow_log_path` è `None`
  (`core/events/intel_shadow_runner.py:184-186`).
- Apre il file in append, scrive, fa `flush()` e **cattura ogni eccezione** incrementando
  `log_errors` (`core/events/intel_shadow_runner.py:187-197`). Non c'è `fsync`, non c'è
  transazione, non c'è commit.
- Il callback viene passato solo se il percorso è configurato
  (`core/events/intel_shadow_runner.py:258`).
- Subito dopo, per ogni esito non-poison, `poll_once` fa `message.ack()`
  (`core/events/intel_shadow_runner.py:266-270`): l'ACK non dipende dal successo della scrittura.
- Poison fa `message.term()` immediato, senza quarantena durevole
  (`core/events/intel_shadow_runner.py:267-269`).
- La deduplica è `OrderedDict` + TTL 24 h, capacity 4096, in memoria
  (`core/events/intel_bridge.py:283-322`); un restart la azzera.
- La retention dichiarata non esiste come parametro: non c'è un valore contro cui verificare
  "nessuna perdita entro la retention".

**Stato:** APERTO. Il percorso attuale può perdere una decisione e fare ACK; è accettabile solo
come soak osservativo dichiarato, non come trasporto di decisioni.

---

### AC-05 — Separare il t0 dello studio dal t0 eseguibile

**Criterio.** `core/events/intel_markout.py::compute_markouts` misura a partire dalla pubblicazione
o dalla prima quotazione successiva; non prova che il trader avesse già ricevuto il segnale o
potesse eseguirlo a quel prezzo. **La prima osservazione dopo l'orizzonte è un dato per
l'etichetta, mai una feature.**

Report distinti:

- **studio**: dalla pubblicazione;
- **misura**: dalla prima opportunità eseguibile dopo la decisione.

Registrare, per entrambi gli estremi, timestamp target ed effettivi, feed, calendario, costi e
ritardi massimi. Quote sintetiche, gap oltre soglia e barre non ancora disponibili **non** danno un
markout misurato. I `+5m` richiedono una specifica nuova: la serie attuale parte da 15m. Un markout
ex post non è P&L da fill.

**Evidenza minima.** Due tabelle/identità separate (`study`, `executable`) con:

- `t0_target`, `t0_effective`, `tn_target`, `tn_effective`;
- feed e venue per ciascun istante, calendario/sessione, stato barra (finale/provvisoria);
- costi per componente (spread, commissione, slippage) e versione del modello;
- `max_delay` per estremo, gap effettivo, causa;
- flag `synthetic_quote` per riga, non per batch;
- join punto-in-tempo: una feature al tempo `t` può usare solo osservazioni con
  `ts_effective <= t` **e** disponibilità dichiarata; il markout `tn` non entra mai nelle feature;
- specifica separata per `+5m`, con la stessa struttura e la sua preregistrazione; nessun
  backfill dei 15m come se fossero 5m.

Se manca uno dei campi o il gap supera la soglia: `measured=false`, `value=null`, `reason` esplicito.

**Cosa non conta.** `price_t0 = quote.mid`; `reanchor_t0_from_prices=True`; `_pick_price` al primo
punto dopo il target; un `+5m` ottenuto tagliando un `15m`; chiamare "eseguibile" una quotazione
sintetica; un markout ex post presentato come fill.

**Rilievo nel tree attuale.**

- Gli orizzonti preregistrati partono da 15m: `M15, H1, H4, D1, D5`
  (`core/events/intel_markout.py:60-76`). `5m` non esiste e aggiungerlo è dichiarato "contract
  change". Il BACKLOG BL-748 prometteva `1m/5m/1h/1d`, ma il suo stesso DONE registra
  `15m/1h/4h/1d/5d` (`BACKLOG.md:954-958`).
- `MarkoutRow` non ha `t0_target`, `t0_effective`, `tn_target`, `tn_effective`, feed, calendario,
  stato barra, gap, causa, flag sintetico: ha solo `price_t0`, `price_tn`, `gross/net`, `cost_bps`,
  `measured` (`core/events/intel_markout.py:93-111`). I dati richiesti non sono registrabili nel
  report.
- `PricePoint` ha solo ticker, timestamp, prezzo (`core/events/intel_markout.py:80-89`): nessuna
  provenienza, nessun feed, nessun flag sintetico, nessuna disponibilità.
- `decision_action` viene cancellato con `del` (`core/events/intel_markout.py:185`): il markout è
  dichiaratamente indipendente dal verdetto, ma non esiste alcun `decision_time` separato da
  `ts_published_ns`; il "t0 eseguibile dopo la decisione" non è calcolabile.
- `t0`: `quote.mid` se `executable`; con reanchor, primo prezzo PIT `>= published`, entro 5 minuti
  (`core/events/intel_markout.py:205-215`). È "prima quotazione successiva alla pubblicazione", non
  "prima opportunità eseguibile dopo la decisione".
- `tn`: primo prezzo PIT `>= target`, **senza limite di gap**, senza barra finale e senza
  timestamps effettivi (`core/events/intel_markout.py:134-148,228-241`). Un titolo che non quota per
  tre giorni misura comunque un `+4h`.
- L'adapter di valutazione ricostruisce le quote e le marca `executable=True`, `staleness_sec=0.0`,
  `session_state="RTH"`, `quote_ts_ns=published_ns`
  (`scripts/eval_intel_shadow_markout.py:141-152`): l'igiene originale è cancellata prima della
  misura. È accettabile solo come esperimento sintetico esplicitamente etichettato; non come markout
  osservato.
- Il report può dire `ok: true` con zero righe misurate
  (`scripts/eval_intel_shadow_markout.py:193-199`): "misurato" e "eseguito" non sono separati.

**Stato:** APERTO. Mancano i campi per soddisfare il criterio; la serie parte da 15m.

---

### AC-06 — Contare ciò che manca prima di stimare l'alpha

**Criterio.** `summarize_markouts` calcola le statistiche sulle sole righe misurate e restituisce
`0.0` per alcune statistiche senza osservazioni: **non va letto come rendimento nullo**.

Contare separatamente: eventi **osservati, emessi, ricevuti, eleggibili, misurabili**. Pubblicare
N, copertura e cause di assenza per fonte, asset, orizzonte e regime. `UNMEASURED → null`, mai zero.
Il confronto usa membership, identificativi, delisting e corporate action point-in-time. Se tale
storico non è disponibile, il risultato riguarda **solo il paniere osservato**: l'assenza di
survivorship bias resta **[ASSUNZIONE DA VERIFICARE]**.

**Evidenza minima.** Report con la catena dei conteggi per ogni cella:

```text
observed -> emitted -> received -> eligible -> measurable -> measured
                                  \-> absence_reason (per stage)
```

- ogni stadio ha un denominatore e un insieme di id, non solo un totale;
- `measured/eligible` è la copertura; `null` dove N=0, con causa;
- cause distinte: non pubblicato, pubblicato dopo `decision_time`, fonte non disponibile,
  non durevole, scaduto, quote non eseguibile, sintetico, gap oltre soglia, barra non finale,
  delisted, corporate action non gestita, duplicato, poison;
- membership point-in-time: universo alla data, non constituent correnti; delisting e corporate
  action applicati alla data;
- se lo storico non c'è, il report lo dichiara in intestazione e rifiuta il confronto con universi
  diversi.

**Cosa non conta.** `n` che conta anche le righe non misurate; una media calcolata su zero righe e
restituita `0.0`; `ok: true` con `measured_signals > 0` e zero misure; la copertura calcolata sui
soli segnali accettati.

**Rilievo nel tree attuale.**

- `summarize_markouts` restituisce `gross_mean=0.0`, `net_mean=0.0`, `hit_rate=0.0` quando la lista
  è vuota (`core/events/intel_markout.py:276-284`). I campi sono `float | int`, quindi `None` non è
  nemmeno rappresentabile nel tipo.
- I conteggi sono `n` (bucket) e `measured`; non ci sono osservati/emessi/ricevuti/eleggibili/
  misurabili né cause di assenza (`core/events/intel_markout.py:259-285`).
- L'adapter incrementa `measured_signals` per ogni decisione accettata **prima** di calcolare i
  markout (`scripts/eval_intel_shadow_markout.py:187-192`) e restituisce `ok: True` anche con zero
  righe misurate. Il nome del campo promette una misura che non è stata presa.
- Le decisioni `DEFERRED_QUOTE`, `REJECTED_EXPIRED`, `IGNORED_DOMAIN` sono escluse a monte
  (`scripts/eval_intel_shadow_markout.py:133-134`): il denominatore "emessi" non esiste e la
  copertura non può che essere sovrastimata.
- I test attuali fissano solo `entry["measured"] == 0`
  (`tests/unit/test_intel_markout.py:125`), non `null`: il difetto non è protetto da test.
- Nel tree non c'è uno storico membership/delisting/corporate-action point-in-time usato da questo
  report. Quindi vale la conclusione del criterio: il risultato riguarda il paniere osservato e
  l'assenza di survivorship bias resta **[ASSUNZIONE DA VERIFICARE]**, non un fatto.

**Stato:** APERTO. Il fallback a zero è attivo e il report può dichiararsi `ok` senza misure.

---

### AC-07 — Pre-registrare l'ablation; separare test alpha e test veto

**Criterio.** Con/senza Intel devono condividere timeline, budget di rischio, modello dei fill,
benchmark e costi; **non** necessariamente gli stessi trade. Il confronto è abbinato, netto, OOS,
con benchmark coerente col rischio assunto, intervalli con dipendenza per cluster/tempo, registro di
tutti i trial e DSR/PBO/CPCV secondo l'ADR applicabile. Holdout sigillato, stress a costi 2×, zero
violazioni hard.

Per un veto, test distinto: miglioramento minimo del drawdown e margine di non inferiorità sullo
Sharpe, **fissati prima del run**. Potenza insufficiente o copertura sotto soglia → `INCONCLUSIVE`,
non promozione.

**Evidenza minima.** Due preregistrazioni separate, entrambe con:

- ipotesi, metrica primaria, metriche secondarie, direzione attesa, soglia di successo e di
  fallimento, regola `INCONCLUSIVE`, dimensionamento/potenza, orizzonte;
- timeline, universo PIT, budget di rischio, modello di fill, costi (base e 2×), benchmark;
- schema di abbinamento (stesso giorno/regime/cluster, non necessariamente stesso trade), cluster di
  dipendenza (tempo, evento, asset correlati), metodo di intervallo;
- registro di **tutti** i trial, incluse le scelte fallite, con numerosità per DSR/PBO/CPCV;
- holdout: hash del freeze, custode, data di apertura, accessi registrati; una sola apertura;
- per il veto: ΔMaxDD minimo e margine di non inferiorità Sharpe fissati prima, potenza attesa,
  copertura minima.

**Cosa non conta.** Un unico test che fa sia alpha sia veto; l'ablation senza holdout sigillato; il
confronto con trade diversi e budget diversi; un intervallo i.i.d. su osservazioni sovrapposte; un
`p<0.05` scelto dopo aver visto il risultato; "il drawdown è migliorato" senza margine.

**Rilievo nel tree attuale.**

- Non esiste una preregistrazione dell'ablation Intel. I riferimenti ad "ablation" nel tree sono
  storici e riguardano M12 (debate) e M26 (execution), non il bridge Intel
  (`docs/plans/oracle-autopilot-atomic-backlog-v1.md:491,950`).
- ADR-017 definisce DSR/PBO/CPCV e le soglie, ma come qualificazione delle strategie; non c'è un
  collegamento a un registro di trial Intel né una potenza dichiarata per un test di veto.
- Esiste il draft EF-002 (Lane B) con pin del dataset; non è l'ablation Intel e non va usato come
  tale. Il suo holdout sarebbe contaminato da un uso promiscuo.
- Mancano entrambi i prereg: alpha e veto. Quindi lo stato corretto è `INCONCLUSIVE` per assenza di
  disegno, non "non significativo".

**Stato:** APERTO. Il [pacchetto Lean v4](evidence/ac/AC-07.md) aggiorna il rilievo
storico: due preregistrazioni `DRAFT_NOT_FROZEN` e harness su fixture sintetiche.
Nessun freeze, holdout aperto o trial di mercato. Revisore: PENDING_HUMAN_SIGN_OFF.

---

### AC-08 — Un marker non è prova che il gate sia stato eseguito

**Criterio.** La CI trading invoca `pytest tests/`; nel companion il processo `make test` esclude
esplicitamente `integration` e `slow`. Separare:

- suite **ermetica**;
- **integrazione** su servizi usa-e-getta;
- **soak**.

Registrare selezionati, eseguiti e saltati. Zero test raccolti o skip di un caso obbligatorio non
valgono come PASS. Per il replay: confrontare gli hash di **due processi indipendenti** sugli stessi
input congelati. Per il soak: fissare in anticipo durata, sessioni e numero minimo di
cicli/esecuzioni; distinguere l'assenza legittima di segnali dalla mancata verifica del percorso di
esecuzione.

**Evidenza minima.**

- Tre comandi/job distinti, con marker espliciti e `-rs` (o report JUnit) per l'elenco degli skip;
- un job che fallisce se un caso obbligatorio viene saltato o se la raccolta è zero;
- l'elenco dei nodeid selezionati è versionato e hash-addato;
- integrazione: servizio usa-e-getta creato dal job, DSN iniettato, distrutto a fine job; nessun
  "skip se DSN assente" nel job di integrazione (il DSN è un requisito del job);
- soak: durata, sessioni, minimo cicli/esecuzioni e minimo segnali per corsia scritti **prima**;
  contatori separati `signals_seen`, `signals_eligible`, `intents_emitted`, `orders_executed`,
  `fills`; se un contatore di percorso è zero, il soak è `NOT_RUN`, non `PASS`;
- replay: due processi in container/worktree separati, cache e DB separati, stesso freeze; hash
  dell'output identico; il secondo non legge l'output del primo.

**Cosa non conta.** Un unico `pytest tests/ -q`; lo skip per DSN mancante; "0 failed" con N skip;
`ok: true` di uno script; un soak senza esecuzioni; due replay nello stesso processo o con la stessa
cache.

**Rilievo nel tree attuale.**

- CI trading: un solo passo `uv run --frozen pytest tests/ -q --cov=core`
  (`.github/workflows/ci.yml:58-59`); non imposta `ORACLE_TEST_PAPER_DSN`; nessuna separazione
  ermetica/integrazione/soak; nessun controllo sui saltati obbligatori.
- `tests/integration/test_paper_execution_postgres.py` è marcato `integration` e ha
  `skipif(not _DSN, ...)` a livello di modulo (`tests/integration/test_paper_execution_postgres.py:33-37`).
  Senza DSN l'intera suite PostgreSQL — inclusa la prova di rollback e riavvio — è **saltata**, e la
  CI resta verde. Questo è esattamente "skip di un caso obbligatorio" travestito da PASS.
- Il processo del companion esclude integration e slow:
  `oracle-intel/Makefile:13-14` → `uv run pytest -q -m "not integration and not slow"`. Quindi il
  verde del companion non dice nulla su AC-01/AC-04.
- Correzione al presupposto del piano: **nel tree trading `make test` non esclude integration**.
  Esegue `pytest tests/ -v` (`Makefile:22-23`); solo `test-fast` esclude `slow` (`Makefile:36-37`), e
  `test-integration` è un target separato (`Makefile:42-43`). Se il piano usa `make test` come
  prova della suite ermetica, sta usando il comando sbagliato.
- Il test di integrazione del legacy `PostgresOMS` è saltato per "API mismatch"
  (`tests/integration/test_postgres_ledger_oms.py:107-115`): un marker che nasconde un percorso non
  verificato.
- Il runner always-on è smoke-only con `NoopSignalSource`
  (`docs/reports/production-roadmap-progress-2026-11-27.md`, §4): non
  prova il percorso di esecuzione. Un soak che non conta gli intenti eseguiti non distingue
  "nessun segnale" da "percorso mai esercitato".
- Non risultano, in questo tree, artefatti di replay a due processi con hash confrontati. Non
  risulta un soak **lato trading** con durata/sessioni/minimi predefiniti e contatori di percorso;
  un eventuale soak Intel del companion non prova `orders_executed` lato trading.

**Stato:** APERTO. La CI attuale può essere verde senza aver eseguito la prova PostgreSQL
obbligatoria.

---

### AC-09 — Rendere reversibile la promozione, non i fill

**Criterio.** L'approvazione umana deve riferirsi a un **manifest immutabile** di codice, dati,
policy e perimetro autorizzato; un flag non basta.

**Evidenza minima.** Manifest con, come minimo:

- commit/tree hash e hash del lockfile; immagine/artefatto eseguibile e suo digest;
- hash dei dataset e dei pin; versione e hash della policy/rule catalog;
- modalità, conto, broker, strumenti, limite di esposizione, finestra temporale, strategy id;
- identità dell'approvatore, timestamp, evidenze collegate (report e loro hash);
- piano di rollback e criteri di "riconciliazione pulita".

Il runtime rifiuta l'avvio se il manifest calcolato ≠ manifest approvato. Poi la prova di rollback
**con ordini pendenti e processo riavviato**:

1. fermare **solo** i nuovi intenti del challenger;
2. lasciare che la riconciliazione chiuda gli esiti in volo, senza risottomettere;
3. riattivare il champion precedente **solo** se ancora compatibile e autorizzato;
4. misurare separatamente **tempo al blocco** (nuovi intenti = 0) e **tempo alla ripresa sicura**
   (primo nuovo intento del champion dopo riconciliazione pulita);
5. zero riscritture del ledger, zero risottomissioni duplicate;
6. se la riconciliazione non è pulita: si resta in `PAUSED`, non si riattiva.

**Cosa non conta.** `ORACLE_MODE=funded`; una variabile d'ambiente; un flag in config; un
`--force`; un rollback che cancella o riscrive righe; riattivare il champion mentre esistono
`pending/unknown`.

**Rilievo nel tree attuale.**

- La promozione è oggi un **flag d'ambiente**: `ORACLE_MODE` più le credenziali di modo
  (`core/domain/guard.py:27-34,37-96`); il guard verifica solo il valore e le variabili richieste. Non
  esiste alcun manifest, hash di codice/dati/policy o record di approvazione: la ricerca
  `manifest|approval|authorized_by` in `core/ execution/ policy/ application/` non trova nulla di
  pertinente.
- Non esiste un percorso champion/challenger nel codice: nessun concetto di challenger da fermare
  e champion da riattivare.
- Il paper v1 non può avere ordini pendenti: la slice cash durevole accetta solo market full-fill e
  rifiuta il resto (`execution/application_service.py:165-220`); `cancel` e `kill` sono
  esplicitamente non implementati (`apps/cli/trade_commands.py:152-162`). La prova richiesta
  "rollback con ordini pendenti" **non è eseguibile** su questo strato finché non esiste un
  simulatore di ordini pendenti.
- `recover()` non risottomette (`core/paper_execution_repository.py:123-126`); la transazione
  registra ordine, fill, cassa, posizione e outbox e riconcilia prima del commit. Sono primitive
  utili, non una procedura di rollback provata.
- Non esiste un runbook di rollback con ordini in volo né una misura di `t_block` / `t_safe_resume`.

**Stato:** APERTO. Il [pacchetto Lean v4](evidence/ac/AC-09.md) aggiorna il rilievo
storico: verifica del manifest e rollback sul simulatore disposable, non su un
broker reale. Restano procedura operativa e approvazione umana.
Revisore: PENDING_HUMAN_SIGN_OFF.

---

## 2. Marcatori esistenti che non valgono come prova

Il BACKLOG contiene tre `[x]` i cui criteri di accettazione, letti alla lettera, non sono
soddisfatti. Non vanno citati come evidenza in nessun piano; vanno ri-scopati o riaperti.

| Ticket | AC testuale | Cosa c'è davvero | Perché non è prova |
|---|---|---|---|
| BL-747 | "il gate è policy nel risk path, non nel consumer" + T0 confermato oppure due `independence_group` concordi | Il DONE dichiara il risk path "esplicitamente FUORI scope"; `AdvisorySignal` non ha `independence_group`; `evaluate` non controlla `T0_PRIMARY`/`INSTITUTIONAL_CONFIRMED` e accetta anche un T1/T2 isolato | Il ticket shadow-only è chiuso, l'AC no. Il marker non copre AC-02: manca l'ammissione, non solo il collegamento al risk path. |
| BL-748 | markout `1m/5m/1h/1d` + report sull'archivio PIT | orizzonti `15m/1h/4h/1d/5d`; il DONE stesso rimanda il report "alla fase Risk Veto" | Il marker dichiara "DONE (misurazione)" per un set diverso dall'AC e senza report. Copre AC-05/06 solo in parte e non li chiude. |
| BL-750 | job periodico che verifica ogni segnale nell'archivio + coerenza DLQ + sospensione + runbook | il DONE stesso scrive che la verifica d'archivio e il runbook "restano per la fase Risk Veto" | L'AC principale non è implementato. Il watchdog è solo il primo pezzo. |

Fonte: `BACKLOG.md:938-987`.

## 3. Conseguenza sul piano

Un piano che proponga promozione live deve, come condizione di ammissibilità:

1. non citare AC-01..09 come superati finché non esistono gli artefatti del §0;
2. non citare i tre `[x]` del §2 come evidenza;
3. dichiarare la modalità dello stage e il perimetro esatto (paper, shadow, evaluation,
   funded) senza ereditare autorizzazioni da stage diversi (ADR-023);
4. trattare G5 e G6 come **REJECTED** finché non c'è un nuovo verdetto preregistrato e
   indipendente, non come "bloccanti da riabilitare con un rerun";
5. non usare il markout come P&L, né un backtest come prova eseguibile.

Questo documento non propone alcun gate e non ha un esito. Quando un AC verrà eseguito, l'esito
andrà in un report di evidenza separato, con l'artefatto del §0; qui si aggiornerà al massimo il
riferimento all'artefatto.
