# Evidence §0: capture, publish and verify

These packages document observed fixture behavior for a named source tree. They do
not close an acceptance criterion, assign a reviewer or enable any trading mode.
`AC-01` is explicitly `PARTIAL_SCOPE`; all other generated packages are
`TECHNICAL_EVIDENCE_COLLECTED_PENDING_REVIEW`. `AC-07` and `AC-09` have no package.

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
  stacks and the offline suite, PIT price assertions, replay and architecture
  audit. The evidence records exact commands and versions; all suites reject
  empty, failed, or skipped cases. Disconnected tests see no host network and
  receive fresh writable fixture mounts instead of unversioned datasets or DBs.
- `publish` converts a complete capture into `docs/evidence/ac/` only if the
  target is empty; it refuses to replace any existing delivery. Leave the checked-in
  delivery intact when reviewing a new run. Publish after review in an authorized
  checkout without existing evidence, then stage the generated files for `verify`.
- The one-time `capture --staged` option is for an atomic source/evidence commit.
  It records both the actual `HEAD` commit/tree and the tested **index tree**;
  no unstaged or untracked input is allowed. It does not label that index tree as
  the tree attached to `HEAD`. To reconstruct the index tree from the Wave 4
  commit, use a **temporary Git index**: read that commit into it, remove only
  `docs/evidence/ac/`, and compare `git write-tree` with `git_tree` of the receipt.
  The evidence cannot contain the commit hash of the commit that contains it.

## Check the delivered packages

```bash
UV_NO_ENV_FILE=1 uv run --frozen python scripts/generate_ac_evidence.py verify
(cd docs/evidence/ac && sha256sum --check SHA256SUMS)
```

The manifest lists the exact bytes of the versioned files. The seven JSON and
Markdown pairs link to a shared `run.json` receipt; the raw gzip files decompress
to exact captured bytes (SHA-256 in `run.json`). Each selected-node list can be
reconstructed from its JUnit XML including parameterized cases. The replay
hash compares canonical outputs, not raw report generation timestamps. It is
reproducibility evidence for a *blocked* replay, not validation of a strategy.

`audit_repo_health.py` treats a missing, malformed, unverifiable or unversioned
package as `MISSING`. A valid pending package is `EVIDENCE_PENDING_HUMAN_REVIEW`.
`SIGNED_OFF` requires an explicit operator change to the criterion's matrix
status and a separately versioned `AC-xx.review.json` with `status`, `reviewer`,
`date_utc` and the exact `evidence_sha256` of the JSON package. Neither generator
nor audit writes a review or changes the matrix. The record is an operator
attestation, not a cryptographic signature or a promotion decision.
