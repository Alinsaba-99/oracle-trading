# Wave 5 — Preflight soak Intel — 2026-12-02

**Soak in attesa dell’operatore.** Il catalogo di `oracle-intel` a
`f23625e17de211a41619da85142373caa0f79ece` valida 10 fonti live su 15 totali.
La verifica dei metadati con `docker ps` (exit 0) mostra
`oracle-intel-ig0-nats-1` (`nats:2.11-alpine`) e
`oracle-intel-ig0-questdb-1` (`questdb/questdb:8.2.3`) come `healthy`, con porte
host solo su loopback (`4222/8222` e `9000/9009/8812`). Nessun container in
esecuzione con nome `oracle-intel-soak-pg` o binding host su `5433`. `stat`
(exit 1) ha rilevato che `~/.config/oracle` è assente. Le verifiche locali si
sono limitate a metadati Docker/filesystem, fonti versionate e comandi offline.

## 1. Dry-run e verifiche offline

Le due venv erano già presenti. Il primo `verify`,
senza `XDG_RUNTIME_DIR`, è uscito con codice 1. Con la directory runtime impostata
come sotto, entrambe le unità hanno superato la verifica statica (exit 0).

```bash
cd /home/alin/_repos/oracle-trading
env -i HOME="$HOME" PATH=/usr/bin:/bin UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 \
  bash -p ops/bootstrap_intel_soak.sh --dry-run

env -i HOME="$HOME" PATH=/usr/bin:/bin XDG_RUNTIME_DIR="/run/user/$(id -u)" \
  UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 \
  systemd-analyze --user --generators=no verify \
  /home/alin/_repos/oracle-intel/scripts/systemd/oracle-intel-runner.service \
  /home/alin/_repos/oracle-trading/ops/systemd/oracle-intel-shadow.service

cd /home/alin/_repos/oracle-intel
test "$(git rev-parse HEAD)" = 'f23625e17de211a41619da85142373caa0f79ece' &&
  git diff --quiet HEAD -- config src packages &&
  env -i UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 \
    .venv/bin/python -B -m oracle_intel config validate \
    --config config --now 2026-12-02T00:00:00Z
```

Il dry-run (exit 0) ha rilevato un listener su `5432`, ha pianificato il disposable
su `127.0.0.1:5433` e ha terminato con `services are NOT started`. La validazione
catalogo (exit 0) ha riportato `ok=true`, 10 `enabled_sources`, 10 `live_sources`,
54 entità e 8 regole. Il template producer è `oracle-intel-runner.service` con
extra `bus` e `parquet`, stato e archivio scrivibili in `.ig0/live`. Usare una
sola istanza producer. [Runbook Intel](../runbooks/intel-shadow.md)

## 2. PostgreSQL disposable

Solo dopo decisione esplicita dell’operatore, dalla root di `oracle-trading`.
`--apply` usa l’immagine locale `postgres:17-alpine` con `--pull=never` e crea o
riusa il container etichettato `oracle.fixture=intel-soak` su `127.0.0.1:5433`.
Applica lo schema e le migrazioni, inclusa `003`, verifica i checksum e configura
i ruoli fixture. Usare esclusivamente le credenziali del disposable su `5433`.
[Bootstrap](../../ops/bootstrap_intel_soak.sh)

```bash
env -i HOME="$HOME" PATH="$PATH" UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 \
  bash -p ops/bootstrap_intel_soak.sh --apply
docker ps --filter name=oracle-intel-soak-pg --format '{{.Names}}\t{{.Status}}\t{{.Ports}}'
stat -c '%A %U:%G %n' -- "$HOME/.config/oracle" \
  "$HOME/.config/oracle/intel-runner.env" "$HOME/.config/oracle/intel-shadow.env"
```

I template nuovi sono vuoti e `0600`. L’operatore configura `intel-shadow.env`
con `ORACLE_INTEL_SHADOW_DSN` e `ORACLE_NATS__URL`. Il producer può usare
`intel-runner.env` per `INTEL_NATS_URL`, `INTEL_QUESTDB_HOST`,
`INTEL_QUESTDB_PORT` ed eventuale `GITHUB_TOKEN`. Mantenere i segreti
nell’ambiente privato dei rispettivi processi.

| Identità | Privilegi |
|---|---|
| `oracle_intel_shadow_writer` / `ORACLE_INTEL_SHADOW_DSN` | `USAGE` schema `intel_shadow`, `SELECT, INSERT` su `decisions` e `quarantine`, `USAGE` sulla sequence quarantine. Il writer verifica i grant all’avvio e prima di ogni scrittura. |
| `oracle_reader` / `ORACLE_PAPER_READ_DSN` | `USAGE` schema e `SELECT` sulle due tabelle Intel e sulle proiezioni paper previste. Il reader verifica i grant in una transazione `REPEATABLE READ READ ONLY`. |
| `oracle_paper_writer` / `ORACLE_PAPER_POSTGRES_DSN` | Identità separata per il writer paper. Il tool di migrazione usa il nome di questa variabile solo nel proprio processo, con un DSN dell’owner disposable. |

Verificare assenza di ownership, grant DDL o di scrittura indebiti sulle tabelle
paper, inclusa `account_snapshots`, anche via `PUBLIC` o membership. Le identità
Intel sono esplicite e senza fallback al writer paper.
[Grant fixture](../../ops/test_database_grants.sql) · [Migrazione 003](../../db/migrations/003_intel_shadow_state.sql)

Eseguire `--check` con un DSN owner già iniettato come `ORACLE_PAPER_POSTGRES_DSN`
nel solo processo di verifica, dopo aver confermato la destinazione `127.0.0.1:5433/oracle`.

```bash
UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 \
  .venv/bin/python -B scripts/migrate_postgres.py --check
```

In una sessione separata con i soli DSN Intel writer e reader del disposable
iniettati, verificare i grant senza scritture.

```bash
UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 .venv/bin/python -B - <<'PY'
import asyncio
import os
from intel_bridge.reader import reader_connection
from intel_bridge.repository import PostgresShadowRepository

async def main():
    writer = await PostgresShadowRepository.create(os.environ["ORACLE_INTEL_SHADOW_DSN"])
    await writer.close()
    async with reader_connection(os.environ["ORACLE_PAPER_READ_DSN"]):
        pass

try:
    asyncio.run(main())
except Exception as exc:
    raise SystemExit(f"Verifica ruoli Intel fallita ({type(exc).__name__})") from None
print("Ruoli Intel verificati")
PY
```

## 3. NATS e QuestDB sullo stack disposable approvato

Il producer invia raw e shock canonici a JetStream (`4222`, monitor `8222`).
L’observer verifica `INTEL_SIGNALS/trading` con filtro `intel.shock.*`, pull,
`deliver=ALL`, ACK esplicito, `ack_wait=60s`, `max_deliver=10`,
`max_ack_pending=4096`. La decisione o quarantena viene committata prima
che l’observer confermi o termini la consegna. `bus verify` deve restituire
`{"ok": true, "problems": []}`. La modalità pull e la policy ACK sono
controllate dall’observer all’avvio. Al commit Intel `f23625e` l’ID di deduplica
è `{signal_id}:r{revision}:{ticker}`. Il runner ordinario emette revisione 1.
Il runbook Trading descrive il precedente formato `{signal_id}:{ticker}`.
Il consumer deduplica su `(signal_id, revision)` anche quando JetStream vede
i due formati come distinti. [Runbook Intel](../runbooks/intel-shadow.md)

```bash
cd /home/alin/_repos/oracle-intel
UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 \
  .venv/bin/python -B -m oracle_intel bus verify --url nats://127.0.0.1:4222

# Verifica delle colonne QuestDB in sola lettura, senza estrarre righe
(
  set -euo pipefail
  for table in intel_signals intel_signal_assets; do
    curl -fsS --max-time 5 --get --data-urlencode "query=SELECT revision FROM $table WHERE 1=0" \
      http://127.0.0.1:9000/exec | jq -e '.columns | any(.name == "revision" and .type == "LONG")'
  done
)
```

Se serve provisioning, eseguire solo il comando pertinente sullo stack
approvato e ripetere la relativa verifica. `storage init` applica DDL idempotente
via HTTP `9000`. Le proiezioni signal e asset si uniscono su `signal_id` e
`coalesce(revision, 1)` per le righe storiche. Il runner scrive via ILP `9009`
e usa i campi `*_ns` per gli istanti esatti.

```bash
UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 \
  .venv/bin/python -B -m oracle_intel bus bootstrap --url nats://127.0.0.1:4222
UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 \
  .venv/bin/python -B -m oracle_intel storage init \
  --url http://127.0.0.1:9000 --ddl config/questdb/ddl.sql
```

## 4. Readiness delle 10 fonti

Nove istanze Python coprono 10 ID logici perché EDGAR espone due fonti. Il
catalogo usa `us_equity_rth` per EDGAR e `continuous_24_7` per le altre. Le
cadenze di catalogo alimentano il watchdog. Per `edgar:form4` sono 60 s a
catalogo e 30 s per il collector condiviso. Per `poly:clob` sono 5 s a catalogo
e 60 s nel collector, pari alla tolleranza minima del watchdog. Registrare
l’effetto di eventuali ritardi di polling sugli allarmi della fonte critica.

| Fonte | Cadenza catalogo | Critica |
|---|---:|:---:|
| `edgar:8k` | 30 s | sì |
| `edgar:form4` | 60 s | |
| `statuspage:major` | 60 s | sì |
| `poly:clob` | 5 s | sì |
| `adsb:jets` | 300 s | |
| `nvd:cve` | 3600 s | |
| `usaspend:contracts` | 3600 s | |
| `kalshi:markets` | 300 s | |
| `github:velocity` | 3600 s | |
| `btc:mempool` | 600 s | |

I client HTTP dei collector inviano il `User-Agent` comune definito in
`collectors/live.py`. Per EDGAR (`edgar:8k` e `edgar:form4`), far verificare
all’operatore il contatto SEC prima del soak. A `f23625e` il contatto nel
`User-Agent` è un indirizzo `@localhost`, fissato nel codice del runner
standard. Il client EDGAR usa una pausa di almeno 1,05 s tra richieste.

Solo `github:velocity` legge una credenziale, il `GITHUB_TOKEN` opzionale
iniettato nell’ambiente del producer. Il client invia `Accept: application/vnd.github+json`,
aggiunge `Authorization: Bearer` quando il token è presente e usa `If-None-Match`
quando ha un ETag. Gli altri feed usano endpoint pubblici nel runner standard.
USASpending invia `Content-Type: application/json` sul POST. NVD usa la quota
anonima. `adsb:jets` usa adsb.lol in forma anonima con obbligo di attribuzione.

Dopo l’approvazione di un test con egress sui feed, eseguire un singolo ciclo
sul broker e sul QuestDB disposable già verificati. Il runner può provisionare
risorse NATS, scrive dati su entrambi i servizi e usa percorsi separati per il test.

```bash
cd /home/alin/_repos/oracle-intel
smoke=$(mktemp -d)
UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 \
  .venv/bin/python -B -m oracle_intel.runner --config config --once \
  --nats-url nats://127.0.0.1:4222 --questdb --questdb-host 127.0.0.1 --questdb-port 9009 \
  --archive-root "$smoke/archive" --state-file "$smoke/runner-state.json"
```

Attesi `polled=9`, `heartbeats=10`, nessun errore publish/ILP né incremento dei
contatori di errore publish/archive/QuestDB. Con dati disponibili, verificare
anche ingest e staging dell’archivio. Il runner può emettere heartbeat dopo un
poll fallito e il DDL definisce `collector_health` senza che il runner la
popoli. Per ogni ID serve quindi evidenza indipendente di risposta valida del
feed o di poll riuscito senza eventi, con calendario e timestamp. Registrare
le lacune come `null` e verificare la continuità durante il soak.

## 5. Avvio manuale del soak in due terminali

Solo per l’operatore, dopo le verifiche precedenti sullo stack disposable.
Nel primo terminale avviare il producer in foreground. Il token GitHub, se
usato, va già iniettato nell’ambiente del producer.

```bash
cd /home/alin/_repos/oracle-intel
UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 \
  .venv/bin/python -B -m oracle_intel.runner --config config --cycles 0 --pause 5 \
  --nats-url nats://127.0.0.1:4222 --questdb --questdb-host 127.0.0.1 --questdb-port 9009 \
  --archive-root .ig0/live/archive --state-file .ig0/live/runner-state.json
```

Dopo il primo ciclo senza errori di pubblicazione o ILP, avviare l’observer nel
secondo terminale. Predisporre nell’ambiente `ORACLE_INTEL_SHADOW_DSN` per il writer
Intel su `5433` e `ORACLE_NATS__URL` per lo stesso broker del producer.

```bash
cd /home/alin/_repos/oracle-trading
ORACLE_MODE=research UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 \
  .venv/bin/python -B -m intel_bridge.shadow_runner --durable trading --synthetic-quotes
```

Per fermare il soak, premere `Ctrl+C` nel terminale del producer e poi in
quello dell’observer.

## 6. Invariante passivo e criteri di accettazione

L’observer usa `ORACLE_MODE=research`, il durable `trading` e marca le quote
sintetiche con `--synthetic-quotes`. Intel resta in osservazione passiva, senza
autorità su ordini, rischio, sizing o account state.

`advisory_multiplier` resta **`1.0` anche in failure o degradazione**, con
vincolo PostgreSQL sulle decisioni. Qualsiasi altro valore impone lo stop.
Monitorare freschezza di ricezione, quarantena e degrado durante il periodo
previsto di 4–8 settimane. Il quickstart indica un allarme per ricezione ferma
oltre 5 minuti in orario di mercato o quarantena in crescita per 3 giorni.
Le modalità `SHADOW`, `EVALUATION`, `FUNDED`, `LIVE` sono disabilitate. La
chiusura di AC-07 e degli altri AC richiede l’artefatto §0, la review indipendente
e la firma umana. I comandi con connessioni applicative sono riservati
all’operatore. [Quickstart](../OPERATOR_QUICKSTART.md) · [Criteri di accettazione](../ACCEPTANCE_CRITERIA_LIVE_PROMOTION.md)
