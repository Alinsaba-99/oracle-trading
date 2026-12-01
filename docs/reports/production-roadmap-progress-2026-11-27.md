# Production roadmap progress — 2026-11-27

## Current decision

Oracle is **not production-ready** and no live, shadow, evaluation, or funded trading is enabled by this work. Strategy promotion remains blocked by the committed pre-registration and current gate verdicts: G5 research truth REJECTED, G6 paper REJECTED, Lane B qualification `REJECTED_TREE_INTEGRITY`; G7–G9 remain unstarted. Do not interpret this report as a qualification verdict.

All previously present working-tree modifications were preserved. No commit was created. Tests were run against a disposable PostgreSQL 18 cluster on a private Unix socket in a temporary directory; it was stopped and removed after the test run. The user's default PostgreSQL service and credentials were not used.

## Seven-step status

| Step | Status | Evidence or remaining gate |
|---|---|---|
| 1. Freeze a truthful baseline | **Done as a snapshot** | `docs/reports/baseline-2026-11-27.md` records original HEAD, dirty-tree counts and baseline checks. It explicitly labels the original G5/G6 verdicts and does not claim a release baseline. |
| 2. Unify paper execution | **Implemented, verified narrowly** | `PaperExecutionApplicationService` is the shared risk → simulated market fill → persistence path. CLI submission and the runner now use this service. PostgreSQL requests require a stable client order ID; transient failures tell the caller to reuse it. The runner accepts an injectable service and caps its smoke run. Research/replay-only simulation remains in-memory. |
| 3. PostgreSQL, recovery, reconciliation | **Paper cash-account slice implemented and tested; deployment still pending** | `PaperExecutionRepository` uses the canonical accounts/orders/fills/positions/outbox tables plus a dedicated paper cash journal. Its transaction locks the account, records order/fill/journal/balance/position/outbox together, and verifies cash/fill/position/outbox invariants before commit. Database startup checks migration version and account type/mode/status. A real PostgreSQL test covers close/reopen retry idempotency, concurrent same-key submission, cross-account visibility, and rollback on injected post-write failure. This is not the legacy futures OMS adapter and does not enable other modes. |
| 4. Qualified strategy and paper parity | **Blocked by strategy evidence** | The always-on runner is deliberately smoke-only with `NoopSignalSource`. The existing Lane B adapter is not qualification evidence. G5/Lane B are rejected; wiring the candidate into an operational account would bypass the promotion gate. A distinct strategy needs fresh preregistration, correct dataset lineage, and an approved qualification before a real paper-session run. |
| 5. API/readiness/metrics | **Implemented for the paper read surface; broader API remains research/dev** | Added `/api/v1/paper/account` from reconciled PostgreSQL state, a dedicated SELECT-only reader DSN check, paper-mode readiness against DB/account invariants, scoped API roles, no-store responses, process-local request/readiness counters, and a dashboard paper page that does not persist the key. Research endpoints remain checkpoint/SQLite read models; metrics are not fleet-wide and TLS/ingress are external gates. |
| 6. G5/G6 | **Not closed; intentionally blocked** | The recorded rejected results were not rerun on a clean, pinned qualification tree, and no thresholds were changed. The BL-726 runner stops at `HEAD_MISMATCH` on this branch; bypassing that gate was not authorized or used. |
| 7. Release/security/operations | **Partial, production gate remains open** | The paper service has explicit mode/account scope and rejects missing DB state; live/funded remains denied. A checksum-versioned migration, explicit account provisioning, disposable PostgreSQL runtime test, logical dump/restore drill and one-shot staging smoke service are available. The restore proof is local synthetic only; off-host backup retention/PITR, TLS/ingress, secret manager, deployment rollback, incident drill and broker certification remain open. |

## Implementation and proof boundary

The new durable paper path is intentionally limited to SPY, QQQ, AAPL, and MSFT USD cash market orders with full fills. It rejects unsupported instruments/order types, fractional or invalid prices that cannot be represented by the canonical numeric schema, short exposure, insufficient cash, and inconsistent persisted state. Account provisioning is explicit; runtime does not auto-create accounts. Read paths use a repeatable-read, read-only transaction. The paper broker used for the cash accounting slice is ephemeral and deterministic; PostgreSQL is authoritative and is reconciled before new order entry.

The paper route requires a scoped HTTP principal with `paper_account:read`; intelligence-only keys cannot read account data. The read DSN is required to be a dedicated SELECT-only identity. Metrics are per-process, not aggregated. These controls are not evidence of G9 operations.

## Fresh verification

- `uv run --frozen pytest tests/integration/test_paper_execution_postgres.py -q --tb=short` with a temporary PostgreSQL 18 cluster: **3 passed**. This includes migration/bootstrap, account provisioning, order/fill/cash/position/outbox consistency, concurrent duplicate key, process/service restart, and transaction rollback after injected reconciliation failure.
- `uv run --frozen pytest tests/integration/test_paper_execution_postgres.py tests/api/test_paper_surface.py -q --tb=short` with disposable PostgreSQL 18: **9 passed, 1 warning**; this includes reader-role/readiness/account drift checks.
- `uv run --frozen pytest tests/api tests/unit/test_auth.py tests/unit/test_environment_crossing.py tests/unit/test_deps_alive.py tests/execution/test_paper_application_service.py -q --tb=short`: **37 passed, 1 warning** after the scoped auth changes.
- `cd apps/dashboard && bun run test && bun run tsc --noEmit && bun run vite build --outDir <temporary-dir>`: **4 files / 17 frontend tests passed; TypeScript and production build passed**. Build warns about a large Plotly chunk and future Vite `__dirname` config behavior.
- `uv run --frozen mypy --strict` on the modified API/paper/execution perimeter: **passed**; `uv run --frozen lint-imports`: **401 files, 4 configured contracts kept, 0 broken**.
- `uv run --frozen ruff check .`: **fails with 8 repository findings** (unused Protocol/import ordering/unused test parameters); `ruff format --check .` still reports 14 existing or newly touched files. This is a release blocker and is not hidden.
- `./scripts/verify_paper_restore.sh`: recorded disposable PostgreSQL 18.6 restore proof exited 0; `bash -n scripts/test_paper_postgres.sh scripts/verify_paper_restore.sh` passes. A fresh full-repository suite and Docker image build have not been run after the final API/dashboard edits.

## Required next gates

1. Run full unit/API/integration, Ruff, format, mypy and import-boundary checks on a clean candidate commit.
2. Run the whole migration and paper integration suite on a disposable PostgreSQL service in CI, retaining the no-fallback behavior.
3. Reconcile the original locked qualification tree and study manifest provenance; do not bypass the existing pin/tree-integrity gate.
4. Select and preregister a new strategy hypothesis; only if the unchanged statistical gate passes, connect it to the always-on runner with durable intent IDs and record an operational paper sample.
5. Finish API RBAC, authentication-key separation, shared metrics/alert delivery, static UI use of the account read model, database backup/restore, schema upgrade rollback and incident/kill drills.
6. Keep funded/live disabled until G5, G6, a broker-specific G7 certification and continuous-operations gates all pass.
