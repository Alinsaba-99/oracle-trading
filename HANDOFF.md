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
