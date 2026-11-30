# Lean v3 research-module archive

Historical experiments and reference implementations, not an active runner or an
installed Python package. Test sources here document old behavior; they are not
part of the current suite. To reproduce them, use the original revision and
frozen inputs in an isolated environment, not the current worktree or any
operational account. Some older `archive/research-scripts` imports likewise need
the original revision.

- `experiments/scripts/`: MAS and legacy GA entry scripts; no current CI, runtime
  caller or active test. The active research store is `ResearchArtifactRegistry`.
- `analytics/`: legacy CV/robustness and sizing helpers, standalone regime labeling
  and Alphalens diagnostics, Lane B turnaround monitoring,
  adaptive GA and Lane D VRP prototypes. No financial execution code was moved.
- `genetics/`: the legacy GA config, fitness interfaces, factor precompute cache and standalone weight-search
  prototype. The strategy evolution safety gates remain in the active tree.

Historical reports, manifests, and their checked-in input hashes are unchanged.
