# Oracle Lean v2 CI prerequisites

The workflow checks both repositories out under the workspace as siblings. Its
Intel source pin is `Alinsaba-99/oracle-intel@f23625e17de211a41619da85142373caa0f79ece`.
The commit exists **locally**; make that exact object reachable on the authorized
remote before expecting GitHub Actions to pass checkout. The pin includes the
revision-aware publisher; the local editable package retains its v1 wire schema.
Private sibling access needs an
approved contents-read token (`ORACLE_INTEL_READ_TOKEN`); the default repository
`github.token` does not grant cross-repository access to a private sibling. On fork
PRs without credentials this will fail at checkout, not silently fall back or run
with elevated `pull_request_target` privileges. This refactor doesn't publish refs,
change secrets or run hosted jobs.

- `ci-hermetic`: sync pinned extras, then Ruff lint/format, strict mypy, import-linter,
  architecture budget and offline `pytest -m "not integration and not slow" -rs`.
  The budget enforces core dependencies, forbidden edges and the individually pinned
  pre-Wave-5 orphan inventory (`config/architecture_orphans.json`), not a wildcard
  exemption. Dashboard, secret scan, registry-dependency audit and SBOM are configured
  in the same job. The vulnerability audit omits the editable Intel and Git-pinned
  deflated-sharpe sources from the registry scan; both remain in the complete SBOM.
  CI checkouts are fresh, without user data/credentials.
- `ci-integration-disposable`: Docker images `postgres:17-alpine` / `nats:2.11-alpine`,
  tmpfs storage and Docker-assigned ports bound only to IPv4 loopback, separate
  bootstrap/migration, PAPER writer, Intel append writer and `oracle_reader` logins.
  The harness independently checks JUnit selected/executed/skip/error counts. Locally,
  after pulling those two images and syncing locked extras, run
  `bash -p ops/test_paper_postgres.sh full` and `bash -p ops/test_paper_postgres.sh marked`.
  There is no supported arbitrary DSN substitution or fallback. These tests may
  intentionally simulate reconciliation damage in their own DB only. The revision
  suite uses the pinned sibling's real publisher and consumer configuration. It waits
  out JetStream's real 60 s ACK wait in each of two fault cases; do not shorten the
  production policy or simulate a retry to speed up the gate. Decision clocks in
  those scenarios are injected for exact boundaries; this is not a latency soak.
- `ci-replay-determinism`: `ops/replay-inputs.sha256` pins explicit checked-in input
  files. `ops/check_replay_determinism.sh` runs the same diagnostic twice in separate
  processes (`PYTHONHASHSEED=1` and `9999`) and compares SHA-256 of canonical replay
  results. It retains both raw JSON and Markdown; the comparison excludes only the
  report creation time and named wall-clock performance measurements, not financial
  results, risk decisions, coverage or verdicts. Identical SHA hashes are not approval.

A green check does not fulfill the evidence requirements of §0 for any acceptance
criterion. `SHADOW`, `EVALUATION`, `FUNDED` and `LIVE` remain disabled regardless of the manifest.
