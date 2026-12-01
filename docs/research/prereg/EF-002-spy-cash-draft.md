# EF-002@10-seasonal — SPY turn-of-month in CASH paper (BOZZA)

**Solo proposta da sottoporre a review. Non è una preregistrazione, un manifest,
un'approvazione o un'evidenza G5/G6.** Nessun run di strategia, accesso al
holdout o cambio del registry è stato fatto per questa bozza.

## Ipotesi e specifica candidata

[`EF-002@10-seasonal`](../../knowledge-base/edge-factory/registry/10-seasonal.yaml)
è `da_amplificare` (BL-KB-76). L'ipotesi è che i flussi di fine/inizio mese
concentrino rendimenti SPY, anche dopo costi. Stagionalità pubblica e potenzialmente
decaduta: non si assume edge. Si propone **solo la variante 2+4 del registry**,
non la diversa finestra 4+3 della capability map.

- Universo fisso SPY/USD. Una quota intera, long/flat, nessuna leva o short.
  Entrata all'apertura regolare della penultima seduta del mese; uscita
  all'apertura della quinta seduta del mese seguente. Si è long nelle ultime
  due sedute e nelle prime quattro. Non fare sweep su giorni, asset o sizing.
- Decisione di calendario cinque minuti prima delle due aperture, in base alla
  versione pubblicata e disponibile del calendario cash NYSE Arca (`ARCX`, date
  `America/New_York`). Il prezzo d'apertura è un dato di esito, non un input
  della decisione. Non ricavare gli ultimi giorni dalle righe future dei prezzi
  o da un calendario corretto a posteriori. Fissare prima del test il
  trattamento di chiusure inattese, quote mancanti e ordini non eseguibili:
  nessun fill sintetizzato o esclusione silenziosa.

## Dati, esecuzione simulata e benchmark

Il footer di `data/lake/curated/SPY_1d.parquet` dà 6.718 barre Yahoo,
2000-01-03–2026-09-25. È una cache non pinnata, non una fonte di esecuzione:
[`YFinance.fetch_range`](../../../market/ingestion/sources.py) usa
`auto_adjust=True`; coverage/lineage non fissano il contenuto né il vintage.
L'OHLCV versionato `data/pinned/ES_1d_m31.parquet` non riguarda CASH.

**Aggiornamento 2026-11-28 (BL-PIN-SPY)**: tre pin CASH ora esistono e sono
verificati (`data/pinned/`, schema `oracle-dataset-pin-v1`, report
`docs/reports/spy-cash-dataset-pin-2026-11-28.md`):

- `SPY_1d_cash_raw.parquet` — 8.516 barre daily **grezze** 1993-01-29 →
  2026-11-27 con `adj_close` (sha256 `ca22f783aef7…`): riferimento fill
  simulato e prezzi di valutazione coerenti con le quote.
- `SPY_corporate_actions.parquet` — 136 dividendi con ex-date, 0 split
  (sha256 `480a6be50a3c…`): base NAV PIT; availability all'ex-date
  (payment date non disponibile dalla fonte, non inventato).
- `SPY_1d_curated_adj.parquet` — byte-pin della curated aggiustata
  (sha256 `39fa771805d0…`): solo diagnostico, mai prezzo d'ordine.

Cross-check fail-closed del pin: 136 cambi del ratio `close/adj_close` =
136 ex-dividendo, corrispondenza esatta. Restano aperti per la
preregistrazione: calendario operativo ARCX vintage (requisito runner,
non dataset), treatment chiusure inattese/quote mancanti, e la decisione
sul test binario/PBO descritta sotto.

- Separare **apertura grezza non aggiustata** e timestamp di mercato (riferimento
  per il fill simulato) dal **total return** (valutazione/benchmark). L'opening
  print non garantisce un fill. Il NAV deve usare prezzi coerenti con le quote
  detenute e registrare split e dividendi su dati PIT (diritto ex-date,
  disponibilità di cassa al pagamento), senza contare due volte azioni o
  dividendi. Un eventuale indice total-return aggiustato è solo diagnostico,
  non un prezzo d'ordine o uno strumento per il sizing. Nessuna assunzione
  `available_at = timestamp` per prezzi o corporate action.
- **Costi proposti, non stima di mercato:** per ogni lato 5 bps di mezzo spread
  + 5 bps di slippage avverso; buy/sell a `open_raw × (1 ± 0,0010)`, più
  0,50 USD/ordine. Stress separato: 20 bps per lato a commissione invariata;
  non selezionare il modello ex post. Cash inattivo a rendimento zero nella
  simulazione, uguale per tutti. Verificare pre-trade il cash disponibile da
  dati già noti e non presumere che l'ordine venga sempre accettato.
- **Benchmark primario comparabile:** buy-and-hold SPY + cash, stesso NAV
  iniziale e periodo. Alla prima apertura del campione comprare una frazione
  di quota pari alla frazione di sedute long **ricavata dal calendario di
  sviluppo** (≈6 su 21, non calcolata sull'holdout), lasciare il residuo in
  cash, non ribilanciare, liquidare all'ultima apertura d'audit comune. È un
  controllo analitico, non una proposta d'ordine frazionario; riportare anche
  il buy-and-hold a una quota. Usare le stesse regole di valutazione,
  corporate action, cash e costi alle transazioni effettive. Mostrare turnover,
  esposizione realizzata e differenziale netto: Sharpe positivo non è alpha.

## Separazione campioni e validazione

SPY 2023–2025 è già apparso in [discovery](../../reports/edge-factory/multi-strategy-5pct-discovery.md);
la coda 2026 della cache non ha attestazione di non osservazione e non è
un holdout confermativo. La finestra finale proposta è **prospettica, non
ancora osservata né aperta**: dal primo ciclo completo la cui decisione
precede l'entrata ma segue la futura preregistrazione approvata. Definire
prima le date, un minimo di cicli e potenza attesa (da sviluppo, non dal
holdout), il custode dello snapshot e un solo esame finale al cutoff. Come
pavimento da discutere: 36 finestre mensili complete, non una garanzia di
potenza. Non fermarsi al primo esito favorevole o supplire con mesi già visti.

- **Test binario da approvare.** Il flag long/flat ha due soli valori:
  [`BL-706`](../../../analytics/research/factory/ic_screen.py) scarta finestre
  con meno di tre valori distinti; non fargli passare un IC fittizio, né
  modificarne le soglie. Proposta separata: differenziali di rendimento netto
  contro SPY+cash, appaiati per cicli mensili non sovrapposti (dalla decisione
  d'entrata alla decisione d'entrata successiva). Test unilaterale contro
  media ≤ 0, con bootstrap dei differenziali centrati a blocchi di mesi per
  la dipendenza seriale (proposta: blocchi di tre cicli, 10.000 repliche,
  seed 42, α=0,05). Contare blocchi/cicli utili, non sedute o quote come
  repliche indipendenti. Protocollo e criteri devono essere approvati ex ante.
- **ADR-017** ([DSR/PBO/CPCV](../../ADR/ADR-017-backtest-overfitting-validation-upgrade.md)):
  DSR/PSR ≥0,95 e PBO <0,50 se stimabile. DSR/PSR sono misurabili con una
  serie netta finita, non degenere e sufficiente; tracciare tutti i trial
  effettivi, anche gli scartati. Se il solo vero trial è la regola fissa,
  DSR non offre correzione addizionale rispetto a PSR. **PBO non stimabile**
  per una sola riga: una CSCV richiede almeno due trial effettivi su periodi
  allineati e split validi. Non inventare varianti o dichiarare un PASS PBO;
  senza decisione esplicita sulla non applicabilità, bloccare la qualifica.
- **CPCV**: sul campione di sviluppo serve storia sufficiente per fold
  non degeneri, con timestamp veri di decisione e fine label, purge per
  sovrapposizioni e embargo fissato prima del test; prestazioni di fold
  descrittive per la regola fissa, non una nuova conferma indipendente.
  Non usare `lane_b.cpcv_oos_sharpes` come prova PIT: usa tempi sintetici
  coincidenti e non imposta purge/embargo. La [spec Factory §6](../../plans/2026-08-21-edge-research-factory-design.md)
  propone PBO <0,10, CPCV OOS Sharpe ≥0,50 e bear 2022 separato: decidere
  esplicitamente i criteri applicabili, non scegliere il più comodo a posteriori.
  Con [ADR-021](../../ADR/ADR-021-canonical-performance-metrics.md), delegare
  a `analytics/metrics/canonical.py`: 252 per rendimenti daily, 12 per
  mensili. Mancanza di dati o statistica non finita non equivalgono a PASS.

## Tranche offline e prerequisiti dopo review

[`cash_seasonal_preflight.py`](../../../analytics/research/factory/cash_seasonal_preflight.py)
accetta solo byte JSON forniti dal chiamante: pin indipendenti SHA-256 per
calendario e aperture, due mesi locali completi con giorni chiusi espliciti,
vintage del calendario già disponibile prima della prima decisione, una
quotazione SPY/USD grezza per seduta con `event_at`, `published_at`,
`available_at` e cutoff di audit esplicito. Il controllo non legge file, non
calcola rendimenti, non costruisce ordini e non autentica le dichiarazioni
sulla fonte: confronta i pin e verifica coerenza interna. Le fixture del
[test dedicato](../../../tests/unit/test_cash_seasonal_preflight.py) sono
sintetiche. La forma JSON per calendario/quote è un confine sperimentale,
non un importer del lake né un feed di trading.

Prima di qualsiasi qualifica: review e decisione esplicita sul test binario,
PBO, costi/stress, benchmark, potenza, date, missing-data policy e soglie;
identificare e versionare fonti e calendario, quote e corporate action PIT;
fissare gli hash degli input (holdout sigillato dal custode al cutoff), commit
pulito del codice, parametri, seed, finestre e ledger trial in una **nuova**
preregistrazione immutabile. Tenere discovery separata dalla qualifica
([ADR-011](../../ADR/ADR-011-backtest-discovery-qualification.md)). Solo dopo
G5 approvato raccogliere evidenza G6 di parità paper, ordini simulati con
intent durevoli e riconciliazione. Il replay event-driven, con costi e rischio
coerenti, è parte della qualifica, non un sostituto del paper; nessun cablaggio
del runner in questa tranche.
