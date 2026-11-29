# Paper PostgreSQL restore drill

**Scope:** roadmap step 7, local logical backup and recovery of synthetic paper execution state. This is not a production restore procedure, and a passing drill does not authorize deployment or live trading.

## Run the drill

From the repository root, as a non-root Linux user with the project's `.venv` ready and matching PostgreSQL server/client tools (`initdb`, `pg_ctl`, `psql`, `pg_dump`, `pg_restore`):

```bash
./scripts/verify_paper_restore.sh
```

No arguments, `sudo`, `.env`, DSN configuration, or real credentials are needed. The script starts its own cluster under `/tmp/oracle-paper-restore.*` with TCP disabled, peer authentication, and a private `0700` Unix socket directory and socket. PostgreSQL and application subprocesses use a clean environment and a temporary home. The only paper API key is a dummy value for the mode guard; prices are synthetic and the broker is simulated.

The drill applies the canonical schema to a fresh source database and submits a single synthetic buy through `PaperExecutionApplicationService` backed by `PaperExecutionRepository`. It takes a `pg_dump -Fc` archive, restores it via `pg_restore` into a **separate empty database in the same disposable cluster**, and runs `python -m scripts.migrate_postgres --check` on the restored database before opening the application. The restore does not apply migrations to repair missing or mismatched history.

A pass requires the restored service to reconcile cash, positions, fills, the cash journal, and the outbox before retrying. Submitting the same client order key at a different reference price must replay the original order and fill receipt, leave account state unchanged, and leave exactly one order, one fill, two cash journal entries, and one outbox event.

Any failed step exits nonzero and identifies the stage. An exit trap stops the cluster and removes its data, log, and archive on success, error, or a handled signal. If shutdown itself fails, the script exits nonzero and reports the disposable directory it could not remove. Investigate only that directory; do not run the drill against an existing database.

## Recorded evidence

On 2026-11-27, PostgreSQL 18.6, the drill exited `0`. The restore verified `1:schema.sql:verified` and `2:002_paper_execution_state.sql:verified`; the reconciled account recovered USD `99799.90000000` and `2` SPY shares. The same-key retry returned the original receipt without increasing the order, fill, cash journal, or outbox counts. The disposable cluster and archive were removed.

## Production gates still open

This proves the logical restore and retry behavior for the synthetic paper account only. It does not prove production backup scheduling, retention, encryption, off-host retrieval, roles and grants, point-in-time recovery, or RPO/RTO. Before production use, rehearse recovery and cutover on a separate staging cluster with the intended access controls and backup storage, measure RPO/RTO, and exercise upgrade rollback, service recovery, and incident alerting. Release/deployment, TLS, secret management, and RBAC remain separate gates.
