# Runbook — Paper Trading Stack (BL-729..737)

Canonical templates: `ops/systemd/oracle-paper.service` and
`ops/systemd/oracle-ibkr-backfill.{service,timer}`. `ops/systemd/` is the only
Trading unit directory; the former hourly timer and duplicate daily timer are superseded.

**Scope: local/staging simulated USD cash only.** The command-line submit path supports
full simulated market fills for SPY, QQQ, AAPL and MSFT. The worker entrypoint takes no
strategy signals and requires a finite `--max-cycles`. Do not schedule it as a continuous
trader or put real broker credentials in its environment. Shadow, evaluation and funded
modes are not enabled by this path.

## Setup on a dedicated staging account

1. In a separate migration process, set `ORACLE_PAPER_POSTGRES_DSN` to a migration identity
   targeting a **new dedicated staging database**. Run
   `uv run --frozen python -m scripts.migrate_postgres`, then repeat it with `--check`.
   Do not point these commands at an existing database to repair drift. Preinitialized but
   unversioned schemas require a reviewed adoption plan; the migration command refuses them.
2. Provision a new account UUID explicitly. In a separate provisioning environment, set
   `ORACLE_PAPER_ACCOUNT_ID` and `ORACLE_PAPER_POSTGRES_DSN` for the staging target and run
   `uv run --frozen python -m scripts.create_paper_account --initial-cash 100000`.
   Runtime never creates an account or resets its balance.
3. Use separate identities and scoped secret injection, not a shared `.env` between processes:
   - **Execution/CLI:** `ORACLE_MODE=paper`, `ORACLE_PAPER_API_KEY`,
     `ORACLE_PAPER_POSTGRES_DSN` (runtime writer, not migration admin), `ORACLE_PAPER_ACCOUNT_ID`.
   - **API:** `ORACLE_MODE=paper`, `ORACLE_DEBUG=false`, `ORACLE_PAPER_READ_DSN`,
     `ORACLE_PAPER_ACCOUNT_ID`, and a scoped HTTP key such as `ORACLE_API_KEY_ROLE_VIEWER=readonly`
     with `ORACLE_API_KEY_VIEWER` set through secret injection. Omit unused role pairs. The
     reader needs `USAGE` on the schema and `SELECT` on `schema_migrations`, `accounts`,
     `orders`, `fills`, `positions`, `paper_cash_entries` and `outbox`, with no ownership or
     inherited write/DDL rights. Use a dedicated database for this deployment; the API scope
     is one account, not a database-level multi-tenant policy. Do not give the API writer or
     broker secrets or give the browser the admin key. Keep the interface private and use TLS
     outside loopback; a production ingress is not supplied by this smoke setup.

`.env.example` documents variable names only; configuration uses the process environment.
`ORACLE_PAPER_READ_DSN` never falls back to the writer DSN. `ORACLE_INTEL_SHADOW_DSN` is
reserved for a separate Intel store and is not used by paper trading. Keep keys/DSNs out of
command arguments, logs and version control. PostgreSQL is authoritative. SQLite and JSONL
files are local diagnostic projections, not a backup or a source for the API.

## Bounded smoke and verification

In the configured paper execution environment:

```bash
uv run --frozen oracle trade reconcile
uv run --frozen python -m scripts.run_paper --config config/paper.yaml --max-cycles 1
```

The smoke uses `NoopSignalSource` and a database read-only transaction: success is not a feed
freshness test or an authorization to trade. For a manually requested simulated CLI order,
supply `--client-order-id` and a simulated `--reference-price`; on an uncertain response,
reconcile or retry with the **same** key. The current market-only path does not support
resting orders, cancellation, a persistent kill switch, or an external broker.

The optional `ops/systemd/oracle-paper.service` template is a one-shot check, not an
always-on unit. If adopted in staging, review the checkout path and use a private
`paper-smoke.env` with mode `0600`; start manually, without `enable` or a restart loop.
Nothing in this runbook installs, starts or restarts systemd units.

Run `bash -p ops/test_paper_postgres.sh` for isolated runtime tests and see the
[logical restore drill](paper-postgres-restore.md) for backup verification.

## IBKR 1m backfill timer (BL-731)

The smoke can read diagnostic prices from `data/lake/normalized`. The independent
`backfill_1m_ibkr_paper.py` market-data job has historically used the IBKR paper gateway
(port 4002, read-only). It is not part of the durable order path or required by the
PostgreSQL tests. The canonical timer is **21:30 UTC daily**. Before a separately
approved manual install, check that no former backfill timer runs in parallel, the
checkout and venv paths resolve, and the gateway uses a paper, read-only connection.
Optional overrides belong in the private `~/.config/oracle/backfill.env` file; the
service does not load `.env`. `Persistent=true` catches missed runs, and the script's
seven-day lookback makes retries idempotent. No unit has been installed or started.

## Configuration

`config/paper.yaml` configures diagnostic symbols, tick interval, projection path and
heartbeat cadence. A PAPER account's cash comes from the provisioned database, not YAML.

## Monitoring and incident response

- `GET /api/health` is process liveness. In paper mode `/api/ready` checks the reader's
  permissions, schema and reconciled account; `503` means take it out of service. Readiness
  says nothing about strategy approval, quotes or the broker.
- `/metrics` exposes process-local HTTP request and paper probe counters, without financial
  values. Metrics collection, multi-instance aggregation and external alert escalation are
  not deployed. Restrict probe/scrape access at the deployment boundary.
- The dashboard's **Conto paper** page (`/paper`) reads `/api/v1/paper/account` with a scoped
  key for one request. Research UI views are not account state. Never use a SQLite summary
  or checkpoint to reconstruct the authoritative account.
- On a reconciliation failure or an uncertain write, stop new simulated submissions and
  preserve the ledger and evidence. Confirm the DSN/identity, schema versions and account
  UUID. Do not clear the outbox, reset cash, repair the journal by hand or replay under a
  different key. Escalate mismatch/restore decisions before resuming.

## Promotion gate

The smoke source deliberately emits no intents. G5 and G6 remain rejected; the Lane B
adapter is not certified. A reviewable [CASH candidate draft](../research/prereg/EF-002-spy-cash-draft.md)
exists, but is not preregistered or approved. A qualified strategy, a causal feed, replay/paper
parity, sustained paper evidence and tested incident controls are prerequisites to any rollout.
