# Research script archive

This directory holds historical sprint runners, probes, smoke tests, reporting and
backfill experiments, the original [showcase](showcase.py), and the earlier
[legacy](legacy/README.md) and [crew](crew/README.md) tools. A historical command
shown as `scripts/<name>` generally maps to `archive/research-scripts/<name>`;
the original `legacy/` and `crew/` subdirectories are preserved. Evidence
reports and preregistrations retain their historical commands and results.

The archive is not an operator runbook. Older scripts may use retired APIs,
optional dependencies, non-versioned datasets or external services. Use the
original revision and an isolated environment to reproduce historical results;
do not run archived broker, data-refresh or smoke tools against operational
accounts. Tests that still exercise research logic load the archived source
from the checkout, not from the installed package.

## Current entrypoints

| Path (from repository root) | Role |
| --- | --- |
| `scripts/run_paper.py` | Bounded paper runtime smoke; use the [paper runbook](../../docs/runbooks/paper-trading.md). |
| `scripts/migrate_postgres.py`, `scripts/create_paper_account.py` | Reviewed schema migration and explicit paper account provisioning. |
| `scripts/verify_paper_restore.sh` | Disposable PostgreSQL logical restore drill. |
| `scripts/run_replay_qualification.py`, `scripts/run_g6_wp2_paper_sessions.py` | Historical replay qualification and the in-memory session harness used by `oracle paper run --spec`. |
| `scripts/eval_intel_shadow_markout.py` | Offline markout evaluation of Intel shadow evidence. |
| `scripts/backfill_intel_intraday_yfinance.py` | Scheduled refresh of inputs for markouts. |
| `scripts/refresh_lake.py` | Scheduled lake refresh and curation. |
| `scripts/backfill_1m_ibkr_paper.py`, `scripts/start_ibkr_gateway.sh` | Read-only market-data backfill and its operator gateway helper. |
| `ops/test_paper_postgres.sh`, `ops/check_credentials.sh` | Isolated paper runtime tests and a manual credential-rotation check, respectively. |

The refresh invokes `market.ingestion.resample_lake`,
`market.ingestion.build_curated_contracts` and `market.ingestion.audit_lake_metadata`
as Python modules. Coverage is available via `python -m market.ingestion.cli status`.
