# Intel passive observation

`intel_bridge` observes contract-validated signals from `oracle-intel`. It is not
Oracle's `SHADOW` trading mode. It cannot create orders or influence risk, sizing,
or account state. The stored advisory multiplier is always `1.0`. A green
technical test is not promotion evidence; see
[AC-02–AC-06](../ACCEPTANCE_CRITERIA_LIVE_PROMOTION.md).

## Storage and configuration

- `ORACLE_INTEL_SHADOW_DSN`: an Intel-only writer identity. Provision it on an
  explicitly approved database after applying `003_intel_shadow_state.sql` as a
  migration owner. It needs schema `USAGE`, `SELECT`/`INSERT` on
  `intel_shadow.decisions` and `intel_shadow.quarantine`, and `USAGE` on the
  quarantine identity sequence. The observer checks the role at startup and
  before each write transaction persists anything. It rejects ownership,
  broader reachable roles, non-append Intel privileges, and writes to paper
  tables in `public`, including `account_snapshots`. Revoke broader grants via
  role membership or `PUBLIC`, including schema `CREATE` where inherited; do
  not expose privileged write routines to these logins.
- `ORACLE_PAPER_READ_DSN`: a dedicated `SELECT`-only identity. Grant schema
  `USAGE` and table `SELECT` on the two Intel tables in addition to its required
  paper projections. Use this identity for the API and the markout reader, never
  the migration owner or a writer identity. The reader applies the same paper
  table protection, including `account_snapshots`, in a read-only transaction.
  A missing or unsafe reader is reported as unavailable, not as zero decisions.
- `ORACLE_PAPER_POSTGRES_DSN`: reserved for the paper writer. The Intel consumer
  and reader never fall back to it. Do not place a DSN on a command line or in
  a report; use an explicit service environment.

By default the observer binds the producer-provisioned `INTEL_SIGNALS/trading`
pull consumer: `intel.shock.*`, deliver `ALL`, explicit ACKs, a 60-second ACK
wait, 10 maximum deliveries, and 4096 maximum pending ACKs. An alternate
durable must be provisioned with the same settings. The observer pulls one
delivery at a time by default. Client reconnects are bounded, and the observer
allows five retries on consecutive failures, with backoff capped at 30 seconds.
Investigate exhausted retries before restarting; the observer never
reconfigures the broker or manually requeues deliveries.

The consumer commits a decision or quarantine record before acknowledging or
terminating the delivery. Duplicate JSON keys, including nested keys, are
quarantined rather than normalized. Retrying a committed `(signal_id, revision)`
does not produce another decision. Missing revision means `1`; out-of-order
revisions remain identifiable without acquiring authority. The current producer
emits revision 1. The current `Nats-Msg-Id` is `{signal_id}:{ticker}` in
`INTEL_SIGNALS` (stream-wide dedup window: 60 seconds), not revision-aware.
Two future revisions with the same key inside that window can collapse upstream;
this refactor does not change the publisher or prove delivery from it for revision >1.
A database failure is not an acknowledgement. Quarantine previews are
operational input, not verified facts; restrict access to the database and do
not feed previews to the desk.

## Interpreting markouts

The study clock starts at publication. The executable clock starts at the first
independently evidenced opportunity strictly after the recorded decision, not an
ordinary bar close, the original quote or the receipt time. Neither view is a fill
or a return from a trade. A synthetic producer quote cannot enable the executable
view; the study can still use **independent real prices**. Unknown price provenance,
non-final bars and excessive effective-time or availability lag are not measured.

Run `uv run --frozen python scripts/eval_intel_shadow_markout.py --prices-parquet <file>`
with the `research` extra and the reader identity. Use explicit receipt bounds with
`--since-ns` / `--as-of-ns` for a frozen cohort. The Parquet price input includes
independent ticker, effective epoch ns (`ts_ns`), price, feed, venue, venue track,
calendar, session, availability epoch ns, finality, and synthetic/executable flags.
The canonical columns are `ticker`, `ts_ns`, `price`, `feed`, `venue`,
`venue_track`, `calendar`, `session`, `availability_ns`, `bar_final`, `synthetic`,
and `executable`. Legacy `Date`/`Close` files or incomplete schemas cannot supply
these facts; they are never upgraded by inference.

`uv run --frozen python scripts/backfill_intel_intraday_yfinance.py` writes new
per-ticker/interval files under `data/ohlcv_intraday/pit-v1/`. Pick the relevant
Parquet file (or combine one resolution into a single PIT dataset for a basket).
It requests unadjusted Yahoo closes, calculates effective UTC close from the
intraday open label, and uses the sibling's covered US equity calendar with an
explicit extended-hours policy; supported crypto spot data is `CRYPTO_SPOT`, not a
proxy for `CRYPTO_PERP`. The venue denotes a Yahoo aggregate, not a verified
exchange quote. Availability is no earlier than actual fetch completion; the
first final observed price is preserved on refresh. This means a late historical
fetch usually cannot meet the max-lag windows and is **not** backdated into a
measure. Yahoo OHLCV always sets `synthetic=False` and **`executable=False`**;
it cannot produce an executable measurement. No remote Yahoo data is needed for
the fixture test; that test is not an independent market result.

The default output is `logs/intel_shadow/markout-report.json`; the API and
dashboard consume that precomputed report. The row's scalar provenance is for t0;
the `t0` and `tn` objects retain both endpoint observations. `total_measured` counts
rows across both views, not distinct signals or trades.
For a zero-observation cell, the mean and hit rate are `null`. A missing producer
population leaves upstream funnel counts unknown. The observed basket is not proof
of point-in-time membership, corporate-action coverage or absence of survivorship
bias.

Historical JSONL observation output is not a backup of PostgreSQL and cannot be
used to infer missing timestamps or a market session. Treat it as a labeled
read-only diagnostic. Recheck the migration, reader privileges and producer
contract parity before interpreting a new soak.


## Service templates (not installed)

- **Producer**: `oracle-intel/scripts/systemd/oracle-intel-runner.service`, for a user
  manager, requires the sibling locked `bus` and `parquet` extras, reviewed source
  configuration, writable `.ig0/live` for archive and state, and a provisioned NATS
  JetStream account and QuestDB ILP endpoint (port 9009 by default). Its private
  `~/.config/oracle/intel-runner.env` can set `INTEL_NATS_URL`, `INTEL_QUESTDB_HOST`,
  `INTEL_QUESTDB_PORT` and appropriate collector settings. Never supply broker or
  PAPER writer credentials. Continuous `--cycles 0 --pause 5` is a template only;
  no soak was run. Do not run the old instance template in parallel.
- **Observer**: `ops/systemd/oracle-intel-shadow.service` requires the pre-provisioned
  pull durable above plus the private `~/.config/oracle/intel-shadow.env` with
  `ORACLE_INTEL_SHADOW_DSN` and `ORACLE_NATS__URL`. Today the producer's quotes are
  synthetic; the invocation explicitly tags them. `ORACLE_MODE=research` is distinct
  from SHADOW trading and cannot be overridden to enable it.
- **Audit/radar**: `ops/systemd/oracle-audit-radar.timer` is Sunday **03:00 UTC**.
  It does nothing until both scripts exist; it requires a synced Trading venv and
  reviewed reports directories and GitHub-only connectivity for the radar. Audit
  itself makes no service connections. Review the unit and execute it manually in
  an isolated dry run before considering a scheduled install.

A reviewer can use `systemd-analyze --user verify` with the unit filenames and
`systemd-analyze calendar` with the calendar texts. No setup in this runbook
installs, enables, reloads or starts a service.
