"""Import a reviewed SQLite snapshot as unqualified research evidence."""

from __future__ import annotations

import argparse
from pathlib import Path

from analytics.research.registry import DEFAULT_REGISTRY, ResearchArtifactRegistry


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("family", choices=("experiments", "trial_ledger", "r4_search"))
    parser.add_argument(
        "backup", type=Path, help="A private, consistent SQLite backup, not a live DB"
    )
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    args = parser.parse_args()
    count = ResearchArtifactRegistry(args.registry).import_legacy(args.backup, args.family)
    print(f"Imported {count} unqualified records; no trial or promotion evidence was created.")


if __name__ == "__main__":
    main()
