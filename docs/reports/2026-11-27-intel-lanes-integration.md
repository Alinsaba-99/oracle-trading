# Integrazione corsie Oracle Intel — memo strategico (2026-11-27)

> Domanda: "integriamo queste 20 corsie così la combo oracle-intel +
> oracle-trading spacca il mercato e faccio davvero 5-10% al mese".
> Risposta onesta, in tre parti: cosa abbiamo fatto, cosa dicono i numeri,
> quale percorso realistico c'è verso quel target.

## 1. Cosa è stato integrato oggi

| File | Contenuto |
|---|---|
| `oracle-intel/docs/ROADMAP-IG.md` | Le 20 corsie mappate su fasi IG0-exit→IG5, tabella compatto/espandi, backlog atomico OI-BL-001..027 con criteri di accettazione meccanici, kill criteria. |
| `oracle-trading/BACKLOG.md` | Sezione "Oracle Intel Bridge (BL-746..750)": consumer `AdvisorySignal`, confluence gating come policy, markout per corsia, pesi per-regime lato consumo, watchdog di coerenza bridge. |
| `oracle-trading/ROADMAP.md` §16 | Direttive di integrazione: corsie = cambio di canale richiesto da S0, ordine per costo/rischio, contratto ponte invariato, protezioni già ADR. |

Nessun codice modificato, nessun collector acceso, nessun gate cambiato.

## 2. Cosa dicono i numeri (verificato oggi sui documenti)

- **Stato trading**: G5 REJECTED (median Sharpe -0.251, poi -2.51 con N onesto),
  G6 REJECTED (pass rate 0.35 < 0.90, mean DD 5.53% > 3%). L'autopsia S0.1/S0.2
  ha stabilito che l'edge daily era beta scambiato per alpha: ≈0 netto costi.
- **Stato intel**: skeleton IG0 con 88 test ermetici verdi ma **zero commit su
  main**, chaos test aperto, nessun collector live, nessun segnale promosso.
- **Il target 5-10%/mese**: le direttive Renaissance-parity (BL-737) lo
  hanno già ricollocato — è la **mediana del canale personale a vol 30% con
  MaxDD ~30%**, equivalente a Sharpe ≈ 1.8-2.2. Il canale funded opera a
  0.5-1.5%/mese envelope. Sharpe 2.0 lordo è il benchmark Medallion
  *documentato* (Cornell 2020), non il 7.5 leggendario.

Perché le corsie OSINT sono rilevanti: la letteratura e le tue stesse autopsie
dicono che il rendimento a Sharpe alto viene da **meccanismi non price-based**
(positioning, evento, flusso, struttura) — esattamente le famiglie richieste
dalle direttive §2. Le corsie sono il modo giusto di cercare l'edge che G5 non
ha trovato nel price-only.

## 3. Il percorso realistico (e il suo prezzo)

Sequenza, con la definizione di "fatto" che i tuoi stessi gate impongono:

1. **IG0-exit** (settimane, non giorni): chaos 500 msg/s, CI, primo commit,
   consumer durable. Senza questo non esiste nemmeno l'archivio su cui
   calibrare nulla.
2. **IG1** (4-6 settimane): EDGAR 8-K/Form 4 + status page live (già in
   catalogo, T0), poi AIS e ADS-B. Primi `ShockSignal` veri. Kill criteria:
   4 settimane senza heartbeat stabili → stop e analisi cause.
3. **IG2**: L1_TEXT, Polymarket/Kalshi, credibility calibration su ≥90 giorni
   di archivio. È il punto in cui le corsie possono *iniziare* a toccare il
   sizing — prima solo shadow.
4. **BL-746..750**: consumo lato trading con confluence gate e markout
   pre-registrato; ladder Shadow → Risk Veto → Alpha. Il veto è il primo
   valore economico misurabile: miglioramento DD senza degradare Sharpe.
5. **G5/G6 con le nuove famiglie**: le corsie alimentano la factory edge
   (pilastri non price-based), non bypassano mai la qualificazione
   DSR/PBO/CPCV. Solo un edge APPROVED riapre paper → shadow → evaluation.

**Il conto onesto**: a regime, il percorso compatibile con 5-10%/mese mediano
nel canale personale è Sharpe 1.8-2.2 con DD ~30% — e richiede più famili di
meccanismo indipendenti, ognuna con evidence PIT. Le corsie costruiscono le
famiglie; non c'è scorciatoia: la stessa disciplina che ha appena respinto
G5/G6 due volte è quella che renderà credibile il target quando (e se) un edge
event-signalato supererà i gate.

Cosa NON faremmo (coerente con ROADMAP §1 "obiettivi non validi"): promettere
il 5-10%/mese come output del sistema; attivare corsie in parallelo prima che
IG0 sia chiuso; contare le corsie attive come metrica di successo.

## 4. Prossima azione consigliata

OI-BL-001..004 (chiusura IG0-exit) — sono P0, atomici, e sbloccano tutto il
resto. Poi OI-BL-005/006 (EDGAR + status page live): massimo valore per unità
di lavoro, tier T0, meccanismo già in catalogo.
