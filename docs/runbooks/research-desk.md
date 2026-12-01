# Research registry and Desk (Wave 4)

`analytics.research.registry.ResearchArtifactRegistry` is the single writable research
store (default `experiments/research_registry.db`, SQLite WAL, durable transactions).
Create a hypothesis, freeze a manifest and use `register_verified_prereg` in
`analytics.research.factory.prereg`. Include `extra.dataset_pin_sha256`,
`extra.test_kind` (`alpha` or `veto`), and `extra.holdout_sha256` if applicable. The
existing watched-tree check remains authoritative. Seal the exact preregistered
holdout before use; recording a holdout trial verifies the same bytes and rejects
re-use. Keep the holdout contents and their access controls outside the registry;
this seal records identity, not confidentiality. Counters are serialized per test
kind and do not aggregate alpha with veto. No result changes promotion status.

Experiment contexts, turnaround monitoring and old R4 specs/folds without verified
provenance are **unqualified** records, never counted as trials. Existing local DBs
have not been opened or changed in production. Before cutover, make private,
consistent SQLite backups of the appropriate legacy stores, independently record
their SHA-256, and import each into a separate copy of the new registry for review:

```bash
uv run --frozen python -m ops.import_research_backup experiments /path/to/experiments-backup.db
uv run --frozen python -m ops.import_research_backup trial_ledger /path/to/ledger-backup.db
uv run --frozen python -m ops.import_research_backup r4_search /path/to/r4-backup.db
```

Review the row counts, identity and provenance; a conflicting re-import fails
atomically. Keep the original backups. The legacy MAS and R4 store code remains
recoverable in Git at `53cae37`; it is not installed or called from this refactor.

**Desk:** use the `desk` extra. Set `LLM_BASE` and `LLM_MODEL` explicitly; inject
`LLM_KEY` separately if the selected gateway requires it. Supported OpenAI-compatible
configurations include OmniRoute `http://127.0.0.1:20128/v1` and Headroom
`http://127.0.0.1:8787/v1`. `uv run --frozen oracle desk status` checks configuration
only. `uv run --frozen oracle desk run --evidence evidence.json` returns JSON using
only the provided evidence (`instrument` plus optional `fundamental`, `macro`,
`sentiment`, `technical`, `lateral` text). `oracle agent run` is a CLI alias; the old
`debate`/portfolio workflow is removed. Put only material approved for the selected
gateway in an evidence document. No implicit market fetch, model fallback, tool calls,
or credentials-file discovery. Test fixtures use MockTransport, not these services.

`POST /api/v1/desk/report` under a research or admin API key returns the same read-only
report. This is not available on the PAPER API. No report or research question has a
broker, target size, order intent, or execution permission. An unavailable perspective
preserves null findings and confidence; a text finding is a model interpretation,
not independently authenticated market data. Do not use it as financial evidence.
