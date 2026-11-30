"""Fail on new unreferenced source, excess core dependencies or forbidden imports."""

from __future__ import annotations

import sys

from audit.repo_health import MAX_CORE_DEPS, MAX_ORPHANS, MAX_SCRIPTS, ROOT, budget_findings


def main() -> int:
    result = budget_findings(ROOT)
    print(
        f"Architecture budget: {result['core_dependencies']}/{MAX_CORE_DEPS} core dependencies; "
        f"{result['scripts_top_level']}/{MAX_SCRIPTS} scripts; "
        f"{len(result['orphans'])}/{MAX_ORPHANS} unreferenced candidates; "
        f"{len(result['entrypoints'])} verified entrypoints"
    )
    for reason in result["violations"]:
        print(reason, file=sys.stderr)
    return int(bool(result["violation_count"]))


if __name__ == "__main__":
    raise SystemExit(main())
