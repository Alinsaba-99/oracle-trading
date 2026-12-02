# G5 Crypto DISCOVERY Sprint 3

Freeze del 2 dicembre 2026. Codice di allocazione e guardia causale in `ed6b9b02505bdb3e365a9c7439d5e419c6450c47`. La spec JSON adiacente è la configurazione eseguibile. Una sola esecuzione, `--no-ga`, dal commit del freeze e con verifica del tree. Il registro parte da 21 trial. Otto tentativi standalone contano sempre nel DSR cumulativo (`29` senza ensemble, `30` con ensemble). L’Holdout resta sigillato in ogni esito.

## Universo e varianti

Binance Vision `crypto-perp-v2`, dal 1º gennaio 2022 al 30 giugno 2025 UTC. Griglia regolare 4h, ribilanciamento giornaliero, IC forward su finestre non sovrapposte da 168h. Il top 32 usa 720h di controvalore scambiato fino alla barra precedente. Servono almeno 180 barre di storia contigua. Va applicata una banda pre-sizing `0,30 / N_active`, con volatilità target annuale 12%, gross cap 2,0 e cap netto 5% dopo il sizing.

| Famiglia | Varianti | Parametri principali | Costo 1× / 2× per lato |
|---|---|---|---:|
| M | S3-M1 / S3-M2 | Momentum relativo, 720h / 1080h | 8 / 16 bps |
| B | S3-B1 / S3-B2 | Range breakout, 720h / 1080h | 8 / 16 bps |
| I | S3-I1 / S3-I2 | Momentum residuo 720h / 1080h, beta BTC su 720h laggato | 8 / 16 bps |
| C | S3-C1 / S3-C2 | Carry 336h / 504h, veto long nel quartile peggiore del trend 720h | 3 / 6 bps, diagnostico taker 8 bps |

## Criteri congelati

- IC Pearson medio > 0, ICIR dopo haircut 30% > 0,05 e t > 2,5, con block bootstrap di otto finestre, 1.000 repliche e seed 42. Rank IC e price-only rank IC sono diagnostici.
- Sharpe netto 1× ≥ 0,50 e 2× ≥ 0,25, rendimento totale 2× > 0, MaxDD 1× < 15% in valore assoluto e almeno tre anni positivi su quattro. Il 2025 è H1. DSR ≥ 0,95 e PBO < 0,50 con le disuguaglianze di Sprint 2. Un superamento del cap di esposizione rende il candidato inammissibile.
- Il PBO usa CSCV a otto blocchi, allineato su tutte le varianti standalone passate allo Stage 2. Richiede almeno quattro serie non degeneri. Una matrice insufficiente o degenere produce `null` e preclude il passaggio del gate PBO. Si riporta la prima causa di rifiuto secondo l’ordine del gauntlet.
- `S3-ENS` aggiunge un solo trial se almeno due famiglie distinte hanno varianti che superano Stage 1, Sharpe 2× ≥ 0,25, rendimento 2× positivo e MaxDD 1× ≤ 15%. Si combinano tutte e sole le gambe ammesse, in parti uguali entro famiglia. Tra famiglie valgono inverse-vol trailing 30 giorni laggato di una barra e reset annuale. La selezione delle gambe è in-sample sull’intero DISCOVERY. L’ensemble eredita il PBO standalone e non entra nella matrice CSCV.

## Dati ed esecuzione

La guardia zombie è identica per tutti i simboli. A chiusura di una barra con volume base o quote nullo e BTCUSDT attivo, il contratto è escluso dalla barra seguente. La posizione esce al last valid mark con costo 8/16 bps per lato. I gap di prezzo terminano con la medesima convenzione dopo due barre, con rendimento del gap inosservato quando manca un mark d’uscita. Il funding è azzerato sulle barre senza prezzo valido o con volume base/quote nullo, sia nel segnale sia nel P&L. La banda agisce prima del sizing, quindi variazioni di leva a ribilanciamento possono generare scambi sotto soglia a livello eseguito.

Le anomalie upstream già segnalate comprendono il buco di 120h a febbraio/aprile 2022 su alcune altcoin e barre o rate fantasma per FTMUSDT, MATICUSDT, WAVESUSDT, EOSUSDT, OMGUSDT, RNDRUSDT, OCEANUSDT, AGIXUSDT e KLAYUSDT. Il rilevamento usa solo l’evidenza osservata a ogni barra. Il paniere curato conserva rischio di selezione e survivorship. Maker, taker e uscite a last mark sono ipotesi di simulazione.

```bash
UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m apps.cli.main research discovery-run \
  --spec docs/research/prereg/G5-CRYPTO-DISCOVERY-SPRINT3.spec.json \
  --pin docs/research/pins/crypto-perp-v2.pin.json --data-root data/crypto_perp_v2 \
  --no-ga --stem sprint3-discovery-2026-12-02
```
