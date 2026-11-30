"""Fail the architecture gate on direct dependency growth or inward leakage."""

from __future__ import annotations

import ast
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_CORE_DEPS = 10
EXCLUDED = frozenset({"__pycache__"})
FORBIDDEN = frozenset({"intel_bridge", "desk_analysts"})


def boundary_violations(root: Path) -> list[str]:
    findings: list[str] = []
    for plane in ("execution", "policy"):
        for path in sorted((root / plane).rglob("*.py")):
            if EXCLUDED.intersection(path.parts):
                continue
            for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                    modules = [node.module]
                else:
                    continue
                for module in modules:
                    if module and module.split(".")[0] in FORBIDDEN:
                        findings.append(f"{path.relative_to(root)}:{node.lineno} imports {module}")
    return findings


def main() -> int:
    with (ROOT / "pyproject.toml").open("rb") as source:
        core = tomllib.load(source)["project"]["dependencies"]
    failures = boundary_violations(ROOT)
    if len(core) > MAX_CORE_DEPS:
        failures.append(f"core: {len(core)} dependencies > {MAX_CORE_DEPS}")
    print(f"Architecture budget: {len(core)}/{MAX_CORE_DEPS} core dependencies")
    for failure in failures:
        print(failure, file=sys.stderr)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
