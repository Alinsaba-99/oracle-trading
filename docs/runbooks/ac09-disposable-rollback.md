# AC-09 — Disposable pending-order rollback

**AC-09: OPEN · Revisore: PENDING_HUMAN_SIGN_OFF.** This is a simulator protocol,
not a runbook for a live broker. No approval store, promotion restart, CLI order
entry, automatic unpause, or real broker adapter is wired to it. PAPER v1 remains
full-fill only; only an explicitly provisioned fixture account uses the rollout.

## Verify a manifest offline

`oracle manifest verify --manifest <sealed-json>` verifies the canonical seal and
reports the effective time window; it does not approve or authorize anything.
`--runtime` additionally measures the executable checkout. Runtime measurement
requires a clean Git root, commit/tree, a tracked `uv.lock`, and a canonical
source-tree-plus-lock digest. It hashes bytes of the independently configured
`DATASET_PATHS` (JSON array of repository-relative paths) and `POLICY_PATH`; no
manifest-provided paths, `.env` discovery or symbolic links are used. Effective
account, broker, instruments, exposure limits, time window and strategy come from
the mode-scoped environment (`ACCOUNT_ID`, `BROKER`, `INSTRUMENTS` JSON array,
`EXPOSURE_LIMITS` JSON map, `TIME_WINDOW` JSON object, `STRATEGY_ID`). Approval is
a separate trusted record tied to the full digest. Even on a match the startup
guard keeps the higher modes disabled.

## Run the proof

Run `bash -p ops/test_paper_postgres.sh full` or `marked`. The harness creates
PostgreSQL 17 and NATS 2.11 fixtures with random loopback ports. The test broker
is in-memory and cannot connect to a real venue.

1. Reserve each intent durably as `UNKNOWN` before it is handed to the fixture.
   A broker acknowledgement can turn `UNKNOWN` into `PENDING`.
2. Commit `DRAINING_CHALLENGER` under the same account lock used for admission.
   No new challenger intent can commit after that point. The inactive champion
   is not authorized during the drain. Existing fills are still reconcilable.
3. Reopen the controller with a new connection pool. Reconcile exact, account-
   scoped broker identities without any submission path. Append confirmed full
   fills to the PAPER journal; cancelled/rejected outcomes need no ledger entries.
4. Resume only if no orders remain unresolved, the PAPER ledger reconciles, and
   the previous champion's sealed manifest is current and independently approved
   for the measured runtime. A dirty result latches `PAUSED` for both roles.
5. The first newly committed champion intent records `resumed_at`. A transition
   to `CHAMPION_ONLY` without an admitted intent does not record a resume time.
6. Read `t_block_ms` and `t_safe_resume_ms` from the test's JUnit properties. Both
   start at the rollback call and stop, respectively, at the commit that blocks
   challenger admission and the commit of the first new champion intent. These
   are local measurements including fixture work, not a production SLA.

Real broker identity/partial-fill, authoritative reconciliation and recovery
procedures, and human approval of a production manifest remain open.
