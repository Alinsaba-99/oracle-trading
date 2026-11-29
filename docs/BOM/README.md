# Canonical BOM manifest

`manifest.json` is the provenance-aware, machine-readable inventory for the
Oracle trading workspace and the two local `awesome-systematic-trading`
catalog snapshots. It supersedes neither source catalog nor the historical
BOMs; it reconciles them without silently upgrading uncertainty.

## Sources

- `trading-os/BOM.md`: complete catalog classification, fetched 2026-08-21.
- `trading-os/probe/awesome-systematic-trading-README.md`: supplied README
  snapshot.
- `trading-os/probe/awesome-systematic-trading-crypto_focus.md`: supplied
  crypto supplement.
- `trading-os/DISTILL-BOM.md`: local workspace inventory and disposition.
- `docs/knowledge-base/BOM-AWESOME-SYSTRADE-2026-08-21.md`: completed audit
  and Oracle ground truth.
- `docs/knowledge-base/AWESOME-SYSTRADE-AUDIT-2026-08-17.md`: prior audit and
  provenance links.

`items` contains reconciled, decision-relevant records. Catalog coverage is
retained as source evidence, including entries not yet promoted to a detailed
record. Missing fields are `null` or explicit `unknown`; they are not guesses.

## Status vocabulary

`adopted`, `candidate`, `reference`, `hold`, `excluded`, `dead_or_duplicate`,
`inventory_keep`, `inventory_distill`, `inventory_drop`, `unknown`.

`verification.status` is independent of adoption status: `verified_local`,
`catalog_read`, `audit_only`, `not_verified`, or `stale_or_uncertain`.

## Update rules

1. Add a source before adding an item claim.
2. Keep catalog claims separate from local verification.
3. Use `null` for unknown URL, license, cost, security, or path.
4. Record overlap by stable item ID, not prose-only aliases.
5. Update `last_verified` only when the cited evidence was actually rechecked.
6. Never treat marketing or catalog claims as security or performance proof.

The parent agent owns JSON/schema validation and future catalog expansion.
