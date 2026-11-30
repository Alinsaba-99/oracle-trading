"""Deterministic inventory from versioned/eligible Python sources, not the machine's data."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import tomllib
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BUDGET = ROOT / "config/architecture_orphans.json"
MAX_CORE_DEPS = 10
MAX_SCRIPTS = 15
FORBIDDEN = frozenset({"intel_bridge", "desk_analysts"})
_EXCLUDED = frozenset({"tests", "archive", "trading-os", "__pycache__", "__pypackages__"})
_KERNEL = frozenset({"core", "application", "market", "execution", "policy", "alerting"})
_RESEARCH = frozenset({"analytics", "genetics"})
_DESK = frozenset({"desk_analysts", "agents", "apps"})
_CRITERIA = frozenset(f"AC-{n:02}" for n in range(1, 10))
_MATRIX = "docs/ACCEPTANCE_CRITERIA_LIVE_PROMOTION.md"


def _git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.DEVNULL)


def git_identity(root: Path) -> dict[str, str | bool]:
    return {
        "commit": _git(root, "rev-parse", "HEAD").decode().strip(),
        "tree": _git(root, "rev-parse", "HEAD^{tree}").decode().strip(),
        "dirty": bool(_git(root, "status", "--porcelain", "-z")),
    }


def active_paths(root: Path) -> tuple[Path, ...]:
    paths = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    return tuple(
        sorted(
            {
                path
                for name in paths.decode().split("\x00")
                if name
                and not _EXCLUDED.intersection((path := Path(name)).parts)
                and (root / path).is_file()
                and not any(
                    (root / Path(*path.parts[:i])).is_symlink()
                    for i in range(1, len(path.parts) + 1)
                )
            }
        )
    )


def read_project(root: Path) -> dict[str, Any]:
    return tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))


def _module(path: Path) -> tuple[str, bool]:
    parts = path.with_suffix("").parts
    if parts[:1] == ("src",):
        parts = parts[1:]
    elif parts[:3] == ("packages", "intel-contracts", "src"):
        parts = parts[3:]
    return (".".join(parts[:-1]), True) if parts[-1] == "__init__" else (".".join(parts), False)


def _plane(path: Path) -> str:
    top = path.parts[0]
    if top == "intel_bridge" or path.as_posix() in {
        "apps/api/routers/intel.py",
        "apps/api/routers/intelligence.py",
        "apps/api/services/intel_service.py",
        "core/events/intel_bridge.py",
        "core/events/intel_markout.py",
        "core/events/intel_shadow_runner.py",
        "scripts/eval_intel_shadow_markout.py",
    }:
        return "intel_bridge"
    if path.parts[:2] == ("analytics", "ai_analysts"):
        return "desk"
    if top in _KERNEL:
        return "kernel"
    if top in _RESEARCH:
        return "research"
    if top in _DESK:
        return "desk"
    return "other"


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    line: int


@dataclass(frozen=True)
class Module:
    path: str
    name: str
    loc: int
    package: bool
    marker: bool


def _imports(tree: ast.AST, name: str, package: bool) -> list[tuple[str, int, bool]]:
    out: list[tuple[str, int, bool]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend((alias.name, node.lineno, True) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            anchor = name.split(".") if package else name.split(".")[:-1]
            base = [] if not node.level else anchor[: len(anchor) - (node.level - 1)]
            stem = ".".join([*base, *([node.module] if node.module else [])])
            if stem:
                out.append((stem, node.lineno, True))
                out.extend((f"{stem}.{alias.name}", node.lineno, False) for alias in node.names)
        elif isinstance(node, ast.Call) and node.args:
            f = node.func
            dynamic = (isinstance(f, ast.Name) and f.id in {"__import__", "import_module"}) or (
                isinstance(f, ast.Attribute) and f.attr == "import_module"
            )
            first = node.args[0]
            if (
                dynamic
                and isinstance(first, ast.Constant)
                and isinstance(first.value, str)
                and not first.value.startswith(".")
            ):
                out.append((first.value, node.lineno, True))
    return out


def inspect_sources(root: Path) -> tuple[list[Module], list[Edge]]:
    modules: list[Module] = []
    edges: set[Edge] = set()
    parsed = []
    for path in active_paths(root):
        if path.suffix != ".py":
            continue
        name, package = _module(path)
        data = (root / path).read_bytes()
        tree = ast.parse(data, filename=str(path))
        parsed.append((tree, name, package))
        marker = package and all(
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            for node in tree.body
        )
        modules.append(Module(path.as_posix(), name, len(data.splitlines()), package, marker))
    names = {m.name for m in modules}
    for tree, name, package in parsed:
        edges.update(
            Edge(name, target, line)
            for target, line, exact in _imports(tree, name, package)
            if exact or target in names
        )
    return modules, sorted(edges, key=lambda e: (e.source, e.target, e.line))


def script_count(root: Path) -> int:
    return sum(len(p.parts) == 2 and p.parts[0] == "scripts" for p in active_paths(root))


def orphan_paths(modules: list[Module], edges: list[Edge], project: dict[str, Any]) -> list[str]:
    # Scripts can make genuine runtime references. Tests and the archive never can.
    entries = {v.split(":", 1)[0] for v in project["project"].get("scripts", {}).values()}
    incoming = {edge.target for edge in edges if edge.source != edge.target} | entries
    package_parents = {
        ".".join(name.split(".")[:i]) for name in incoming for i in range(1, len(name.split(".")))
    }
    return sorted(
        m.path
        for m in modules
        if not m.marker
        and m.path.split("/")[0] != "scripts"
        and m.name not in incoming
        and (not m.package or m.name not in package_parents)
    )


def _dependency_names(requirements: list[str]) -> list[str]:
    return sorted(
        {
            re.sub(r"[-_.]+", "-", re.split(r"[<=>~!\[; @]", req, maxsplit=1)[0].lower())
            for req in requirements
        }
    )


def budget_findings(root: Path, *, baseline: Path | None = None) -> dict[str, Any]:
    project = read_project(root)
    modules, edges = inspect_sources(root)
    core = project["project"]["dependencies"]
    scripts = script_count(root)
    orphans = orphan_paths(modules, edges, project)
    without_scripts = orphan_paths(
        modules,
        [edge for edge in edges if edge.source.split(".", 1)[0] not in {"scripts", "tests"}],
        project,
    )
    policy = json.loads((baseline or (root / BUDGET.relative_to(ROOT))).read_bytes())
    if not re.fullmatch(r"[a-f0-9]{40}", policy["baseline_commit"]) or not isinstance(
        policy["paths"], list
    ):
        raise ValueError("Invalid architecture orphan baseline")
    baseline_paths = set(policy["paths"])
    new_orphans = sorted(set(orphans) - baseline_paths)
    boundaries = sorted(
        {
            f"{e.source}:{e.line} imports {e.target}"
            for e in edges
            if e.source.split(".", 1)[0] in {"execution", "policy"}
            and e.target.split(".", 1)[0] in FORBIDDEN
        }
    )
    violations = [f"new unreferenced module: {path}" for path in new_orphans] + boundaries
    if len(core) > MAX_CORE_DEPS:
        violations.append(f"core: {len(core)} dependencies > {MAX_CORE_DEPS}")
    if scripts > MAX_SCRIPTS:
        violations.append(f"scripts/: {scripts} operational files > {MAX_SCRIPTS}")
    return {
        "core_dependencies": len(core),
        "scripts_top_level": scripts,
        "orphans": orphans,
        "unreferenced_outside_scripts_and_tests": without_scripts,
        "new_orphans": new_orphans,
        "violations": violations,
        "violation_count": len(violations),
        "orphan_baseline_commit": policy["baseline_commit"],
    }


def audit_open_gaps(budget: dict[str, Any]) -> list[dict[str, str]]:
    if not budget["orphans"]:
        return []
    return [
        {
            "id": "AUDIT-ORPHAN-BASELINE",
            "status": "OPEN",
            "source": "architecture.orphans",
            "rationale": "Review individually pinned orphan candidates.",
        }
    ]


def import_graph(root: Path) -> dict[str, Any]:
    modules, edges = inspect_sources(root)
    names = {m.name for m in modules}
    internal = sorted(
        {(e.source, e.target) for e in edges if e.target in names and e.source != e.target}
    )
    return {"modules": sorted(names), "edges": [{"from": a, "to": b} for a, b in internal]}


def inventory(root: Path, *, sibling: bool = False) -> dict[str, Any]:
    import sys
    from importlib.metadata import packages_distributions

    modules, edges = inspect_sources(root)
    groups: dict[str, Counter[str]] = defaultdict(Counter)
    for m in modules:
        counts = groups["oracle_intel" if sibling else _plane(Path(m.path))]
        counts.update(files=1, loc=m.loc)
    project = read_project(root)
    core = _dependency_names(project["project"]["dependencies"])
    extras = {
        group: _dependency_names(deps)
        for group, deps in sorted(project["project"].get("optional-dependencies", {}).items())
    }
    declared = set(core).union(*extras.values())
    first_party = {m.name.partition(".")[0] for m in modules}
    imported_roots = (
        {e.target.partition(".")[0] for e in edges} - first_party - sys.stdlib_module_names
    )
    mapping = packages_distributions()
    imported = {x: _dependency_names(mapping.get(x, [])) for x in sorted(imported_roots)}
    import_dists = set().union(*map(set, imported.values()))
    return {
        "identity": git_identity(root),
        "planes": dict(sorted(groups.items())),
        "total_python": len(modules),
        "total_loc": sum(m.loc for m in modules),
        "dependencies": {
            "core": core,
            "core_count": len(core),
            "extras": extras,
            "external_import_roots": imported,
            "declared_not_seen_in_ast": sorted(declared - import_dists),
            "mapped_imports_not_declared": sorted(import_dists - declared),
        },
        "import_contracts": len(
            project.get("tool", {}).get("importlinter", {}).get("contracts", [])
        ),
    }


def ac_matrix(root: Path) -> dict[str, Any]:
    matrix = (root / _MATRIX).read_text(encoding="utf-8")
    headings = list(re.finditer(r"^### (AC-0[1-9]) — .+$", matrix, re.MULTILINE))
    open_items = set()
    for i, heading in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(matrix)
        if re.search(r"^\*\*Stato:\*\* APERTO\b", matrix[heading.end() : end], re.MULTILINE):
            open_items.add(heading[1])
    evidence: dict[str, list[dict[str, str]]] = {key: [] for key in _CRITERIA}
    tracked = _git(root, "ls-files", "-z", "--", "docs/evidence/ac/").decode().split("\x00")
    for name in sorted(set(tracked) - {""}):
        path = root / name
        relative = Path(name)
        criterion = next(
            (
                cid
                for cid in _CRITERIA
                if any(re.match(rf"^{cid}(?:[_.-]|$)", part) for part in relative.parts[3:])
            ),
            None,
        )
        if (
            criterion
            and path.is_file()
            and not any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(root))
        ):
            evidence[criterion].append(
                {"path": name, "sha256": sha256(path.read_bytes()).hexdigest()}
            )
    return {
        "criteria_source": _MATRIX,
        "criteria": [
            {
                "id": key,
                "status": "OPEN",
                "verified_open_in_matrix": key in open_items,
                "artifacts": evidence[key],
                "evidence_status": "REVIEW_REQUIRED" if evidence[key] else "MISSING",
            }
            for key in sorted(_CRITERIA)
        ],
        "promotion": "DISABLED",
    }


_CONTRACTS_PROBE = """
import hashlib,json,sys
if sys.argv[1]: sys.path.insert(0,sys.argv[1])
import intel_contracts as wire
import msgspec
from pathlib import Path
package=Path(wire.__file__).parent
schemas=msgspec.json.schema_components((wire.ShockSignal,wire.QuoteSnapshot))
print(json.dumps({'schema_version':wire.SCHEMA_VERSION,
 'schema_sha256':hashlib.sha256(json.dumps(schemas,sort_keys=True,separators=(',',':')).encode()).hexdigest(),
 'source_sha256': {f.relative_to(package).as_posix():hashlib.sha256(f.read_bytes()).hexdigest()
   for f in sorted(package.rglob('*')) if f.is_file() and f.suffix in ('.py','.typed')}}))
"""


def contracts_parity(sibling: Path) -> dict[str, Any]:
    import sys
    from importlib.metadata import version

    path = sibling / "packages/intel-contracts"
    try:
        sibling_version = read_project(path)["project"]["version"]
        installed_version = version("intel-contracts")
        results = [
            json.loads(
                subprocess.check_output(
                    [sys.executable, "-I", "-c", _CONTRACTS_PROBE, prefix],
                    env={"LANG": "C.UTF-8", "PYTHONHASHSEED": "1"},
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                )
            )
            for prefix in ("", str(path / "src"))
        ]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return {"match": None, "status": "UNAVAILABLE"}
    return {
        "match": installed_version == sibling_version and results[0] == results[1],
        "installed": {"version": installed_version, **results[0]},
        "sibling": {"version": sibling_version, **results[1]},
    }


def systemd_drift(root: Path, user_dir: Path) -> dict[str, Any]:
    def find(directory: Path) -> dict[str, str | None]:
        return {
            p.name: sha256(p.read_bytes()).hexdigest() if not p.is_symlink() else None
            for p in sorted(directory.iterdir())
            if re.fullmatch(r"(?:oracle-|intel-)[a-z0-9@_-]+\.(?:service|timer)", p.name)
            and (p.is_symlink() or p.is_file())
        }

    local = find(root / "ops/systemd")
    try:
        if user_dir.is_symlink():
            return {"status": "UNAVAILABLE", "templates": len(local), "installed": None}
        actual = find(user_dir)
    except FileNotFoundError:
        actual = {}
    except OSError:
        return {"status": "UNAVAILABLE", "templates": len(local), "installed": None}
    return {
        "status": "INSPECTED_READ_ONLY",
        "templates": len(local),
        "installed": len(actual),
        "units": [
            {
                "unit": name,
                "state": "SYMLINK_NOT_READ"
                if name in actual and actual[name] is None
                else "ABSENT"
                if name not in actual
                else "INSTALLED_ONLY"
                if name not in local
                else "MATCH"
                if local[name] == actual[name]
                else "DRIFT",
                "template_sha256": local.get(name),
                "installed_sha256": actual.get(name),
            }
            for name in sorted(local.keys() | actual.keys())
        ],
    }


def write_json(path: Path, document: object) -> None:
    """Publish a complete, stable serialization, never a partially written JSON report."""
    from tempfile import NamedTemporaryFile

    text = json.dumps(document, allow_nan=False, sort_keys=True, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(text)
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
