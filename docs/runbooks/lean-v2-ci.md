# Cross-repo CI and operator handoff — Oracle Lean v3

The workflow checks both repositories out under the workspace as siblings. Its
Intel source pin is `Alinsaba-99/oracle-intel@f23625e17de211a41619da85142373caa0f79ece`.
The commit exists **locally**; make that exact object reachable on the authorized
remote before expecting GitHub Actions to pass checkout. The pin includes the
revision-aware publisher; the local editable package retains its v1 wire schema.
Private sibling access needs an approved contents-read token
(`ORACLE_INTEL_READ_TOKEN`); the default repository
`github.token` does not grant cross-repository access to a private sibling. On fork
PRs without credentials this will fail at checkout, not silently fall back or run
with elevated `pull_request_target` privileges. This refactor doesn't publish refs,
change secrets or run hosted jobs.

- `ci-hermetic`: sync pinned extras, then Ruff lint/format, strict mypy, import-linter,
  architecture budget and offline `pytest -m "not integration and not slow" -rs`.
  The budget enforces core dependencies, forbidden edges and the 33 individually pinned
  orphan paths. There are 11 exact, verified entrypoints in the separate census.
  Dashboard, secret scan, registry-dependency audit and SBOM are configured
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

A green check does not close an AC. [§0 capture and verification](ac-evidence.md) is
separate from approval. `SHADOW`, `EVALUATION`, `FUNDED` and `LIVE` remain disabled.
G5/G6 remain `REJECTED`; Lane B remains `REJECTED_TREE_INTEGRITY`.

## Operator-only publication, in order

These commands were not run by the agent. Confirm the repositories and the clean
local branches before use. Review the pin on the Intel branch first. Trading's
Wave 4 technical checkpoint is `2c8ca1466229d6ff63ef4d09688f4cb3d21533b7`; the
final Trading commit is the one containing this handoff (`git show` below).
The Intel commit is `f23625e17de211a41619da85142373caa0f79ece`, tree
`666ada438d3f31a13892bf66aeca2c1a2a2231d2`.

1. In GitHub, create a fine-grained PAT with access to **only** `Alinsaba-99/oracle-intel`
   and repository **Contents: read-only**. Set a short expiry. Use an account allowed to
   read that repository. In a terminal with authorized `gh` login, enter the PAT at the
   interactive prompt (no token on the command line, in an env file, or in Git):

   ```bash
   gh secret set ORACLE_INTEL_READ_TOKEN --app actions --repo Alinsaba-99/oracle-trading
   ```

2. Push the exact reviewed Intel ref first. Then verify the remote resolves to
   the CI pin before publishing the Trading branch. Do not force push.

   ```bash
   (
     set -euo pipefail
     intel=/home/alin/_repos/oracle-intel
     trading=/home/alin/_repos/oracle-trading
     pin=f23625e17de211a41619da85142373caa0f79ece
     intel_branch=refactor/oracle-lean-v2-contracts
     trading_branch=refactor/oracle-lean-v2
     test -z "$(git -C "$intel" status --porcelain)"
     test -z "$(git -C "$trading" status --porcelain)"
     test "$(git -C "$intel" branch --show-current)" = "$intel_branch"
     test "$(git -C "$trading" branch --show-current)" = "$trading_branch"
     test "$(git -C "$intel" rev-parse HEAD)" = "$pin"
     git -C "$trading" show -s --format='commit %H%ntree %T' HEAD
     git -C "$intel" push origin "HEAD:refs/heads/$intel_branch"
     test "$(git -C "$intel" ls-remote --exit-code origin "refs/heads/$intel_branch" | cut -f1)" = "$pin"
     git -C "$trading" push origin "HEAD:refs/heads/$trading_branch"
   )
   ```

   The Trading feature-branch push alone does not trigger the `main`/`develop` push
   workflow. Review the authorized PR to `main` or dispatch where GitHub allows it.
   Hosted check results, including private checkout, have not been measured locally.

3. Register [`oracle-mcp` in Cherry Studio](oracle-mcp.md#cherry-studio-configuration-stdio-preferred)
   using the stdio command, with `ORACLE_PAPER_READ_DSN` blank. Do not enable SSE or
   provide write credentials. The final verification uses a temporary stdio client,
   not a Cherry configuration change.

4. Review systemd drift and prerequisites first:

   ```bash
   cd /home/alin/_repos/oracle-trading
   ops/install_user_units.sh --dry-run
   ```

   The script deliberately has **no install mode**. It checks 10 Trading templates
   and the one canonical Intel runner. A green parse does not authorize activation.
   `intel-shadow.env` and `paper-smoke.env` are required by their respective units;
   a missing file is a blocker for starting that unit. Leave PAPER, IBKR, the Intel
   daemon/observer, and market refresh units disabled pending a separate decision on
   data stores, credentials, schedules, and egress. Do not apply an Intel DDL or a
   Trading migration to the user's databases as part of this procedure.

   If you separately approve aligning **only** the audit/radar templates, the commands
   below copy them without loading, enabling, or starting any units. Do not proceed
   with unresolved drift, drop-ins, or existing enablement. If already enabled, do
   not overwrite a scheduled service under this runbook.

   ```bash
   (
     set -euo pipefail
     cd /home/alin/_repos/oracle-trading
     spec=oracle-audit-radar
     units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
     ops/install_user_units.sh --dry-run
     (umask 077; mkdir -p -- "$units")
     for type in service timer; do
       test ! -e "$units/$spec.$type"
       test ! -L "$units/$spec.$type"
     done
     install -m 644 -- "ops/systemd/$spec.service" "ops/systemd/$spec.timer" "$units/"
     ops/install_user_units.sh --dry-run
   )
   ```

   Stop at this point. A later enable/start needs explicit operator approval:
   the audit/radar timer is `Persistent=true` (it can fire after a missed run) and
   the radar makes GitHub metadata requests. Review network/credential scope and
   timer enablement separately. No daemon reload or start was executed here.
