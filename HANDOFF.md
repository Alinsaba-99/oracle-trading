# Handoff — Oracle Lean v4

**Scope:** technical AC-09 rollback proof on a disposable pending broker, two
unfrozen AC-07 designs with a synthetic-only harness, and reproducible local §0
packages. **All nine criteria remain OPEN**; reviewer **PENDING_HUMAN_SIGN_OFF**.
No real broker, live procedure, holdout or market trial was used.

| Wave | Source and evidence |
|---|---|
| 1 | Trading `020ef57`: immutable canonical manifest, fail-closed runtime, additive migration 004, durable rollback. Both disposable suites: 79 cases, zero skips. [Runbook](docs/runbooks/ac09-disposable-rollback.md). |
| 2 | Trading `c0a4eb5`: alpha and veto `DRAFT_NOT_FROZEN`, 26 synthetic tests, no holdout access. `oracle research ac07-verify-spec` validates both drafts. |
| 3 | Commit containing this handoff. [Run receipt](docs/evidence/ac/run.json) identifies the captured source index; [checksums](docs/evidence/ac/SHA256SUMS) and [health checkpoint](reports/health/latest.json) describe the pending delivery. The clean-tree gate and its Git identities are recorded separately in the delivery report. |

Trading branch: `refactor/oracle-lean-v2`. Intel branch:
`refactor/oracle-lean-v2-contracts` at `f23625e17de211a41619da85142373caa0f79ece`,
tree `666ada438d3f31a13892bf66aeca2c1a2a2231d2`. This is Trading CI's Intel pin.
For Trading's exact checkout identity: `git show -s --format='%H %T' HEAD`.

- [AC-09](docs/evidence/ac/AC-09.md): timings are disposable observations, not
  a service SLA. External broker reconciliation/partial fills, a reviewed live
  recovery procedure and a trusted human manifest approval remain open.
- [AC-07](docs/evidence/ac/AC-07.md): approve the two designs and power/quality
  gates, acquire and pin the PIT universe, appoint an independent custodian,
  reserve disjoint holdouts and obtain approval for independent OOS runs. No
  freeze or data opening in this delivery.
- Systemd, the real MCP stdio handshake, and hosted CI are separately verified
  operational steps, not implied by the repository checkpoint. The [MCP runbook](docs/runbooks/oracle-mcp.md)
  is for operator import; no Cherry Studio files are modified. No main merge.

**G5/G6 = REJECTED; Lane B = REJECTED_TREE_INTEGRITY; SHADOW, EVALUATION,
FUNDED and LIVE remain disabled; advisory_multiplier = 1.0.**

<details>
<summary>Lean v3 handoff (historical)</summary>

## Handoff — Oracle Lean v3

**Scope:** cross-repo wire revisions, passive Intel, simulated cash PAPER,
provenance, and reproducible local technical evidence. No remote publication,
unit activation, data migration against the user's services, or MCP registration.

| Wave | Local source | Observed gate |
|---|---|---|
| 1 | Trading `8d5e7bd` | 67 → 33 orphan candidates; 11 verified entrypoints; 9 core dependencies; 8/8 import contracts. |
| 2 | Trading `00d7f26`; Intel `f23625e` | Both disposable suites: 47/47, zero skips. Eight revision and settlement cases. |
| 3 | Trading `27e7c80` | Both disposable suites: 55/55, zero skips; six equal ledgers plus two asymmetric safety tests; 51 PIT and markout tests. |
| 4 | Trading `2c8ca1466229d6ff63ef4d09688f4cb3d21533b7` (tree `1cab7123f4ab72f3364ce83d3245ace1542b2c00`) | Offline 3509/3509 and disposable full/marked 64/64 each, all zero skips; seven pending §0 packages; 11 templates and 4 calendar expressions verified. |
| 5 | Trading commit containing this handoff; Intel `f23625e17de211a41619da85142373caa0f79ece` (tree `666ada438d3f31a13892bf66aeca2c1a2a2231d2`) | Compare against the post-commit local verification and clean-tree identities in the delivery report. Hosted jobs are not part of that evidence. |

Trading remains on `refactor/oracle-lean-v2`; Intel on `refactor/oracle-lean-v2-contracts`.
Read the exact final Trading Git identity (the file cannot contain its own commit hash):

```bash
for repo in /home/alin/_repos/oracle-trading /home/alin/_repos/oracle-intel; do
  git -C "$repo" status --short --branch
  git -C "$repo" show -s --format='commit %H%ntree %T' HEAD
done
```

## Evidence and decisions

- The wire keeps schema `v1`, default `revision=1`, and legacy canonical bytes.
  A correction to a known signal is explicit; ordinary triage emissions start at
  revision 1 under their own IDs. JetStream deduplicates by signal, revision and
  asset. In PostgreSQL older late revisions remain audit-only, never current.
- Stage 1 uses a clean subprocess control with no Intel loaded. All six conditions
  produce four fills and the same two risk vetoes, with equal ordered receipts and
  ledger rows. Independent-account comparison normalizes only generated IDs and DB
  timestamps. Raw same-account financial rows show zero Intel-only delta.
- Yahoo `yfinance_intraday` is a bar feed with conservative observed availability,
  never an executable quote. The offline fixture proves the study path and null
  executable statistics, not market performance. See the [Intel runbook](docs/runbooks/intel-shadow.md).
- [§0 packages and checksums](docs/evidence/ac/SHA256SUMS): AC-01 through AC-06 and
  AC-08 with `PENDING_HUMAN_SIGN_OFF`. AC-01 is partial cash PAPER only. AC-07 alpha
  and veto are separate `DRAFT_NOT_FROZEN` designs; no holdout or trial use. AC-09
  still lacks a promotion manifest and pending-order rollback evidence.
- The Wave 4 receipt names the exact tested source index before the generated
  files were staged. [Verification instructions](docs/runbooks/ac-evidence.md)
  distinguish it from the later committed delivery. The two canonical replay
  outputs match; the diagnostic verdict is still `BLOCKED`.

## Operator handoff — not executed

1. Review the evidence and follow the [read token and ordered push runbook](docs/runbooks/lean-v2-ci.md).
2. Register the local [Cherry Studio stdio configuration](docs/runbooks/oracle-mcp.md)
   only by operator decision; begin with an empty `ORACLE_PAPER_READ_DSN`.
3. Run `ops/install_user_units.sh --dry-run` and resolve the diffs/prerequisites
   before choosing any changes. The script has no apply mode. Do not enable a
   timer, observer, broker backfill, or PAPER unit on the basis of this evidence.
   Existing operational DSNs are out of scope. Use distinct PAPER writer, Intel
   append writer, and SELECT-only reader roles in any authorized new environment.

**G5/G6 = `REJECTED`; Lane B = `REJECTED_TREE_INTEGRITY`; all ACs remain `OPEN`.
`SHADOW`, `EVALUATION`, `FUNDED`, `LIVE` are disabled. `advisory_multiplier` remains 1.0.**

</details>

<details>
<summary>Lean v2 handoff (historical)</summary>

# Handoff — Oracle Lean v2, 2026-11-30 UTC

**Scope:** Wave 2–5 technical refactor only; research, replay and bounded simulated
PAPER are separate from promotion. Trading `refactor/oracle-lean-v2`, Intel
`refactor/oracle-lean-v2-contracts`; no remote publication or activation.

| Wave | Local revision | Verification |
|---|---|---|
| 0–1 (retained) | Trading `97692e1` / `f799573` / `35bee7b` / `e0a0b15` | Wave 1: 3,766 offline passed, 4 skipped, 6 deselected; not integration. |
| 2 | Trading `2151181`; Intel contracts `3c958fd` | `lint-imports` 6/6, strict mypy 110 files, 129 Intel tests with zero skips, 67 API/boundary tests, Ruff and dashboard build + 21 frontend tests. |
| 3 | Trading `53cae37`; Intel unit `21f0641` | PostgreSQL 17.12 + NATS 2.11.17 disposable: 39 selected / 39 executed / 0 skipped per gate; missing DSN fails before connecting. Replay canonical SHA equality and static unit verification. |
| 4 | Trading `ea855c6` | 3,561 passed, 4 skipped, 40 deselected; 12 frozen Desk fixtures, Ruff/mypy/import contracts. Historical DBs not migrated automatically. |
| 5 | Commit containing this handoff | See the delivery verification log/report and `reports/health/latest.json` for the exact commit/tree, final counts, SHA and drift. GitHub job configuration is not proof of a hosted run. |

For the delivered revision, validate the commit and tree with `git rev-parse HEAD
HEAD^{tree}` and use the audit JSON and disposable logs, not line references to
older versions. See [CI/run instructions](docs/runbooks/lean-v2-ci.md).

## Operations — prepared, not installed or executed

- **PostgreSQL:** use a new approved environment. Apply `db/schema.sql` then
  the checksum-versioned migrations through `scripts.migrate_postgres` with a
  distinct migration identity; verify with `--check`. `003_intel_shadow_state.sql`
  adds `(signal_id, revision)` decisions and quarantine in `intel_shadow`, not
  a writer mirror in PAPER. Use separate PAPER writer, Intel append writer and
  SELECT-only `oracle_reader`; no cross-role fallback. See the
  [PAPER](docs/runbooks/paper-trading.md) and [Intel](docs/runbooks/intel-shadow.md) runbooks.
- **Units:** Trading templates are only in `ops/systemd/`. IBKR `21:30 UTC`
  (paper gateway, read-only); audit/radar Sunday `03:00 UTC`; Intel observer
  binds pre-provisioned `INTEL_SIGNALS/trading` with an Intel-only DSN. The
  sibling runner template uses locked `bus`/`parquet`, writable archive and
  state, reviewed collectors, NATS JetStream and QuestDB. No soak, no timer
  activation. Do not install both a superseded and the canonical timer.
- **Research and Desk:** follow the [backup and read-only Desk runbook](docs/runbooks/research-desk.md).
  Legacy stored rows without qualifying provenance remain unqualified. Use only
  explicit bounded evidence with the selected gateway. No executable order path.
- **Audit and MCP:** run `uv run --frozen python scripts/audit_repo_health.py`.
  Review the exact named pre-Wave-5 orphan candidates; never refresh the list to
  silence a new violation. See [review-only Cherry JSON and prerequisites](docs/runbooks/oracle-mcp.md).
  No MCP entry was registered. The GitHub radar uses structural metadata only.
- **Publish prerequisite:** before expecting hosted CI, make the exact Intel
  contract commit reachable on the authorized remote and grant read access
  if required. This handoff does not publish any ref or provide credentials.

## Boundaries and next action

**G5/G6 = REJECTED; Lane B = REJECTED_TREE_INTEGRITY. SHADOW / EVALUATION / FUNDED /
LIVE = DISABLED. AC-01…AC-09 remain OPEN.** The §0 evidence artifacts, including
independent review, are not present. The consumer-side fixture integration does
not prove producer revisions >1 or live soak. A green check, equal replay SHA,
valid manifest, local template or synthetic quotes do not prove readiness or alpha.

Next: review the saved technical evidence and individual drift, reproduce the
checks in a fresh authorized/disposable environment, and gather the missing
§0 evidence for the applicable AC before discussing any future promotion.

</details>

<details>
<summary>Earlier handoff (historical snapshot, superseded above)</summary>

# Handoff — 2026-11-27

## Goal
Portare Oracle attraverso i sette passi della roadmap verso un sistema producibile, mantenendo live/funded bloccati finché i gate quantitativi e operativi non sono verdi.

## State
- Done: baseline fotografata; paper cash PostgreSQL slice; CLI/runner service path; retry/restart/rollback/account-scope tests; paper API read model; scoped roles; dashboard paper page; CASH candidate preflight + prereg draft; disposable PostgreSQL restore drill.
- In progress: final verification and evidence update in `docs/reports/production-roadmap-progress-2026-11-27.md`.
- Blocked: G5/G6/Lane B rejected; BL-726 qualification runner stops on HEAD_MISMATCH; no strategy can be promoted yet.
- Acceptance criteria: `docs/ACCEPTANCE_CRITERIA_LIVE_PROMOTION.md` (AC-01..AC-09). None has been executed; none is gate evidence. They are the definition of "done" for any promotion plan, not a result.

## Decisions
- PostgreSQL canonical paper slice is separate from legacy `PostgresOMS`/`PostgresLedger`, whose schema/API are incompatible with `db/schema.sql`.
- Paper v1 accepts only full-fill USD cash market orders for SPY/QQQ/AAPL/MSFT and requires stable client order IDs.
- API reads use a dedicated read-only DSN and reject paper mode without scoped HTTP principals.
- Historical `oracle paper run --spec` is diagnostic replay only and cannot write the operational account or emit approval.
- No .env was read or printed; no real account/database/broker was used.
- The nine ACs are criteria, not results. G5/G6 remain REJECTED; no proposed gate authorises live or funded trading, nor a promotion to SHADOW/EVALUATION modes. A green suite or a BACKLOG `[x]` does not close an AC.

## Verification
- Disposable PostgreSQL 18 cluster: `tests/integration/test_paper_execution_postgres.py`: 5 passed in final run; restore drill recorded 0 exit.
- API/auth focused: 37 passed, 1 warning.
- Dashboard: 4 Vitest files / 17 tests passed; TypeScript noEmit and Vite build passed.
- Mypy strict modified perimeter: passed.
- Import-linter: 401 files, 4 contracts kept, 0 broken.
- Full Ruff: fails with 8 findings in pre-existing/changed files; full format check reports 14 files. Must fix before release candidate.
- Full repository suite and Docker build not rerun after latest final API/dashboard edits.
- This session was documentation-only: the suite was not rerun to prove the nine ACs. The code readings in the new register are observations, not measurements.

## Next move
0. Treat AC-01..AC-09 as the definition of "done": no promotion plan can claim a gate green without the evidence artifact defined in `docs/ACCEPTANCE_CRITERIA_LIVE_PROMOTION.md` §0 (rev. 1). Do not cite the BL-747/748/750 markers.
1. Run `uv run --frozen pytest tests/ -q` with a long timeout against the final tree and record exact result.
2. Fix Ruff findings with smallest scoped changes, then rerun Ruff, format, targeted tests, full tests, mypy and import-linter.
3. Fix or explicitly isolate the stale legacy integration test that references `localhost:5432`; do not silently use a real DB.
4. Review API reader-role test with an actual disposable SELECT-only database role; keep paper write identity out of API.
5. Decide whether to continue EF-002 seasonal only after review of its draft; do not access holdout or create a new prereg manifest without a human/research review.
6. Keep G5/G6/G7/G8/G9 and live/funded disabled.

## Do not
- Do not present AC-01..AC-09 as executed, passing, or as a gate verdict. They are not test results and not independent measurements.
- Do not enable live/funded trading or promote to SHADOW/EVALUATION on the strength of a proposed gate, a green suite, a BACKLOG `[x]`, or a JSONL soak log.
- Do not run a production migration against the user's existing PostgreSQL.
- Do not use `--allow-head-mismatch` for BL-726 as a qualification claim.
- Do not wire Lane B or EF-002 into the paper runner as a promoted strategy.
- Do not start the systemd template as an always-on trader; it is now a bounded staging smoke unit.

</details>
