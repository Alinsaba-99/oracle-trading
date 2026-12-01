# Evidence §0: capture, publish and verify

These packages document observed fixture behavior for a named source tree. They do
not close an acceptance criterion, assign a reviewer or enable any trading mode.
`AC-01` and `AC-09` are `PARTIAL_SCOPE`. `AC-07` is
`DRAFT_HARNESS_VERIFIED_PENDING_FREEZE`: 0 holdouts and 0 market trials. The
other packages are `TECHNICAL_EVIDENCE_COLLECTED_PENDING_REVIEW`. Every
criterion stays `OPEN` with reviewer `PENDING_HUMAN_SIGN_OFF`.

## Reproduce locally

Use the authorized sibling checkouts in a clean, reviewed state, with the exact
Intel ref in the Trading workflow. Synchronize locked extras/groups before the run.
Install prerequisites separately: local Docker with the existing disposable image
tags, and Bubblewrap capable of creating a private network namespace. Capture does
not pull images or read account DSNs, dotenv files, or an operator's market cache.
If a prerequisite is missing, it fails instead of falling back to live services.

```bash
cd /home/alin/_repos/oracle-trading
export UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1
capture_root=$(mktemp -d /tmp/oracle-ac-review.XXXXXXXX)
uv run --frozen python scripts/generate_ac_evidence.py capture "$capture_root/run"
uv run --frozen python scripts/generate_ac_evidence.py check-capture "$capture_root/run"
```

- `capture` runs `full` and `marked` in separate disposable PostgreSQL/NATS
  stacks and the offline suite, PIT price assertions, AC-07 synthetic harness,
  replay and architecture audit. All suites reject empty, failed, or skipped
  cases. Disconnected tests have no host network and use fresh writable fixture
  mounts. Commands retain executable, arguments and environment flags, replacing
  only the printed PATH value with `<sanitized-venv-path>`.
- `publish` converts a complete capture into `docs/evidence/ac/`. It refuses an
  existing delivery unless `--replace-pending` is explicit and the old files
  are versioned, checksummed, pending and contain no independent review records.
  Git retains the previous delivery. Stage the generated files for `verify`.
- `capture --staged` is for an atomic source/evidence commit. It records both
  the actual `HEAD` commit/tree and the tested **index tree**; no unstaged or
  untracked source change is allowed. To reproduce the Lean v4 source identity,
  load the delivery tree into a temporary Git index, remove its generated
  `reports/health/latest.json` and restore `docs/evidence/ac/` in that index from
  the parent commit. `git write-tree` then identifies the tested source index.
  The subsequent clean-tree gate verifies the committed delivery independently.

## Check the delivered packages

```bash
UV_NO_ENV_FILE=1 uv run --frozen python scripts/generate_ac_evidence.py verify
(cd docs/evidence/ac && sha256sum --check SHA256SUMS)
```

The manifest lists the exact bytes of the versioned files. The nine JSON and
Markdown pairs link to a shared `run.json` receipt; the raw gzip files decompress
to exact captured bytes (SHA-256 in `run.json`). Each selected-node list can be
reconstructed from its JUnit XML including parameterized cases. The replay
hash compares canonical outputs, not raw report generation timestamps. It is
reproducibility evidence for a *blocked* replay, not validation of a strategy.

`audit_repo_health.py` treats a missing, malformed, unverifiable or unversioned
package as `MISSING`. Valid packages are `EVIDENCE_PENDING_HUMAN_REVIEW`, except
AC-07 (`DRAFT_PENDING_HUMAN_FREEZE`). Neither generator nor audit signs off,
changes matrix status or authorizes promotion. The checked-in health checkpoint
is generated against an empty systemd fixture and identifies its source
checkout. For a fresh local audit, the default writes `reports/health/local.json`
and a dated report; `--output /tmp/health-local-systemd.json` writes only the
specified file. Neither overwrites the checked-in checkpoint by default.
