# Architecture inventory and ratchet

`config/architecture_entrypoints.json` lists exact source paths, the launch
mechanism (`kind`), and a versioned launch reference and target. The scanner
checks those against the source and rejects an unknown path, missing reference,
missing callable/launch guard, or wildcard entry. Package-owned console scripts
are also recognized directly from `project.scripts`. Tests and archived modules
never count as production importers. `scripts/__init__.py` is a package marker,
not one of the 15 operational script slots.

Wave 1 reduces the historical 67-path orphan pin to 33 paths: 9 reclassified
launch targets and 25 removals from the active tree. Of the remaining exact
pins:

- `core/{audit,kill,reconciliation_worker}.py`, `execution/session_guards.py`,
  `execution/algos/protocol.py` and `genetics/evolution.py` retain security,
  recovery, or protocol behavior. Their presence is not evidence of wiring into
  the Stage 1 runtime. The reconciliation worker is not a broker integration.
- `core/data/{provenance,quality}.py`, `market/{data_sources,realtime,roll,sessions}.py`
  and `market/store/duckdb_query.py` retain data-quality, pinning, session,
  ingestion and historical read contracts with tests.
- `core/logging/telemetry.py` retains explicit opt-in observability; no service
  enables it by default.
- Lane B, cash preflight, and the research factory keep their narrow tested
  diagnostic and governance APIs. `factory/prereg.py` verifies frozen trees and
  delegates writes to `ResearchArtifactRegistry`; `factory/registry.py` models
  the versioned YAML hypothesis corpus, not a second trial database. Neither is
  replaced by removing its callers. No research status has been advanced.
- The remaining strategy/factor/stress, walk-forward and EDGAR pins retain focused
  diagnostic fixtures or historic methodology required by existing evidence. A
  pin is not approval for runtime or market access.

Redundant API DTOs, the unregistered IBKR REST adapter, dead macro/sentiment
wrappers, the unused analytics orchestrator and event indicator helper, and the
GA protocol forwarding shim were removed. Research prototypes with historical
value and their isolated tests moved to [the archive](../../archive/research-modules/README.md).
New and stale pins fail the ratchet. Do not refresh the baseline to suppress new
orphans: wire legitimate dependencies, remove dead code, or review an exact
entrypoint with an existing launch reference.

The audit reports PEP 503 distribution names. It uses installed package
metadata and editable checkout provenance, resolves shared namespaces by module,
and shows unmapped optional imports separately. Trading no longer declares
`rich` or `feedparser` (no active AST import), nor the transitive `python-dotenv`
(still required by `pydantic-settings` for explicit dotenv paths only). The wire
codec (`msgspec`) and Desk ASGI adapter (`starlette`) are now declared at their
actual use sites. Intel's package metadata accounts for the workspace wire
codec without inflating the application's two direct core dependencies.
