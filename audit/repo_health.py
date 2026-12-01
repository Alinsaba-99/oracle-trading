"""Deterministic inventory from versioned/eligible Python sources, not the machine's data."""

from __future__ import annotations

import ast
import importlib.metadata as metadata
import json
import re
import subprocess
import sys
import tomllib
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from audit.ac_evidence import EVIDENCE_DIR, check_packages, manual_review

ROOT = Path(__file__).resolve().parents[1]
BUDGET = ROOT / "config/architecture_orphans.json"
ENTRYPOINTS = Path("config/architecture_entrypoints.json")
MAX_CORE_DEPS = 10
MAX_SCRIPTS = 15
MAX_ORPHANS = 33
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


def inspect_sources(
    root: Path, *, include_imported_members: bool = False
) -> tuple[list[Module], list[Edge]]:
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
            if exact or target in names or include_imported_members
        )
    return modules, sorted(edges, key=lambda e: (e.source, e.target, e.line))


def script_count(root: Path) -> int:
    return sum(
        len(p.parts) == 2 and p.parts[0] == "scripts" and p.name != "__init__.py"
        for p in active_paths(root)
    )


def orphan_paths(
    modules: list[Module], edges: list[Edge], project: dict[str, Any], entry_paths: set[str]
) -> list[str]:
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
        and m.path not in entry_paths
        and m.path.split("/")[0] != "scripts"
        and m.name not in incoming
        and (not m.package or m.name not in package_parents)
    )


def _entrypoint_census(
    root: Path, modules: list[Module], project: dict[str, Any]
) -> tuple[dict[str, dict[str, str]], list[str]]:
    manifest = root / ENTRYPOINTS
    if not manifest.exists() and not manifest.is_symlink():
        return {}, []
    eligible = set(active_paths(root))
    try:
        if ENTRYPOINTS not in eligible:
            raise ValueError("manifest must be an eligible file")
        entries = json.loads(manifest.read_bytes())
        if not isinstance(entries, dict):
            raise ValueError("manifest must be an exact path map")
    except (OSError, ValueError) as exc:
        return {}, [f"invalid architecture entrypoints: {exc}"]
    by_path = {m.path: m.name for m in modules}
    kinds = {"asgi", "cli", "mcp", "daemon", "ops_tool"}
    valid = {}
    violations = []
    for path, spec in sorted(entries.items()):
        if (
            path not in by_path
            or not isinstance(spec, dict)
            or spec.keys() != {"kind", "reference", "target"}
            or any(not isinstance(v, str) or not v.strip() for v in spec.values())
            or spec["kind"] not in kinds
        ):
            violations.append(f"invalid architecture entrypoint: {path}")
            continue
        reference = Path(spec["reference"])
        target = spec["target"]
        if (
            reference not in eligible
            or reference.as_posix() == path
            or not (
                reference.suffix in {".md", ".toml", ".sh", ".service", ".py"}
                or reference.name == "Dockerfile"
            )
            or target not in (root / reference).read_text(encoding="utf-8")
        ):
            violations.append(f"missing launch reference for architecture entrypoint: {path}")
            continue
        module = by_path[path]
        tree = ast.parse((root / path).read_bytes(), filename=path)
        source_target, sep, attr = target.partition(":")
        if sep and source_target == module and spec["kind"] == "asgi":
            has_launch = any(
                isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == attr for t in node.targets)
                for node in tree.body
            )
        elif sep and source_target == module and spec["kind"] in {"cli", "mcp"}:
            has_launch = target in project["project"].get("scripts", {}).values() and any(
                isinstance(node, ast.FunctionDef) and node.name == attr for node in tree.body
            )
        else:
            # The __main__ case is the package invocation rather than its filename.
            aliases = {path, module.removesuffix(".__main__")}
            has_launch = target in aliases and any(
                isinstance(node, ast.If)
                and ast.unparse(node.test) == "__name__ == '__main__'"
                and any(
                    isinstance(child, ast.Call) for stmt in node.body for child in ast.walk(stmt)
                )
                for node in tree.body
            )
        if has_launch:
            valid[path] = spec
        else:
            violations.append(f"missing executable target for architecture entrypoint: {path}")
    return valid, violations


def _normalize_dist(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _dependency_names(requirements: list[str]) -> list[str]:
    return sorted(
        {
            _normalize_dist(re.split(r"[<=>~!\[; @]", req.strip(), maxsplit=1)[0])
            for req in requirements
        }
    )


def budget_findings(root: Path, *, baseline: Path | None = None) -> dict[str, Any]:
    project = read_project(root)
    modules, edges = inspect_sources(root)
    core = project["project"]["dependencies"]
    scripts = script_count(root)
    entrypoints, entry_violations = _entrypoint_census(root, modules, project)
    orphans = orphan_paths(modules, edges, project, set(entrypoints))
    without_scripts = orphan_paths(
        modules,
        [edge for edge in edges if edge.source.split(".", 1)[0] not in {"scripts", "tests"}],
        project,
        set(entrypoints),
    )
    policy = json.loads((baseline or (root / BUDGET.relative_to(ROOT))).read_bytes())
    paths = policy["paths"]
    if (
        not re.fullmatch(r"[a-f0-9]{40}", policy["baseline_commit"])
        or not isinstance(paths, list)
        or any(
            not isinstance(p, str) or not re.fullmatch(r"(?:[\w-]+/)*[\w-]+\.py", p) for p in paths
        )
        or paths != sorted(set(paths))
    ):
        raise ValueError("Invalid architecture orphan baseline: use sorted, unique, exact paths")
    baseline_paths = set(paths)
    new_orphans = sorted(set(orphans) - baseline_paths)
    stale_paths = sorted(baseline_paths - set(orphans))
    boundaries = sorted(
        {
            f"{e.source}:{e.line} imports {e.target}"
            for e in edges
            if e.source.split(".", 1)[0] in {"execution", "policy"}
            and e.target.split(".", 1)[0] in FORBIDDEN
        }
    )
    violations = (
        [f"new unreferenced module: {path}" for path in new_orphans]
        + [f"stale orphan pin: {path}" for path in stale_paths]
        + boundaries
        + entry_violations
    )
    if len(orphans) > MAX_ORPHANS:
        violations.append(f"orphans: {len(orphans)} candidates > {MAX_ORPHANS}")
    if len(core) > MAX_CORE_DEPS:
        violations.append(f"core: {len(core)} dependencies > {MAX_CORE_DEPS}")
    if scripts > MAX_SCRIPTS:
        violations.append(f"scripts/: {scripts} operational files > {MAX_SCRIPTS}")
    return {
        "core_dependencies": len(core),
        "scripts_top_level": scripts,
        "orphans": orphans,
        "entrypoints": entrypoints,
        "unreferenced_outside_scripts_and_tests": without_scripts,
        "new_orphans": new_orphans,
        "stale_orphan_pins": stale_paths,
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


def _external_imports(targets: set[str], declared: set[str]) -> dict[str, set[str]]:
    """Resolve imports without executing packages; editables may omit top_level.txt."""
    roots = {target.partition(".")[0] for target in targets}
    metadata_map = metadata.packages_distributions()
    candidates = {root: set(_dependency_names(metadata_map.get(root, []))) for root in roots}
    missing = {root for root, owners in candidates.items() if not owners}
    if missing:
        editables = {}
        for dist in sorted(declared):
            try:
                info = metadata.distribution(dist).read_text("direct_url.json")
            except metadata.PackageNotFoundError:
                continue
            if info:
                url = json.loads(info)
                location = urlsplit(url["url"])
                if url.get("dir_info", {}).get("editable") is True and location.scheme == "file":
                    editables[dist] = Path(unquote(location.path)).resolve()
        for root in missing:
            spec = find_spec(root)
            if spec and spec.origin and Path(spec.origin).is_absolute():
                origin = Path(spec.origin).resolve()
                # Most specific directory wins for a workspace nested in another editable.
                editable_owners = [
                    (len(p.parts), d) for d, p in editables.items() if origin.is_relative_to(p)
                ]
                if editable_owners:
                    deepest = max(editable_owners)[0]
                    candidates[root] = {d for depth, d in editable_owners if depth == deepest}

    shared = {root: owners for root, owners in candidates.items() if len(owners) > 1}
    prefixes: dict[str, set[str]] = defaultdict(set)
    for root, owners in shared.items():
        for owner in owners:
            for file in metadata.files(owner) or ():
                parts = file.parts
                if not parts or parts[0] != root or file.suffix not in {".py", ".so", ".pyd"}:
                    continue
                stem = (*parts[:-1], parts[-1].split(".", 1)[0])
                if stem[-1] == "__init__":
                    stem = stem[:-1]
                for i in range(2, len(stem) + 1):
                    prefixes[".".join(stem[:i])].add(owner)
    resolved = {
        root: owners.copy() if root not in shared else set() for root, owners in candidates.items()
    }
    for target in targets:
        segments = target.split(".")
        if segments[0] not in shared:
            continue
        for i in range(len(segments), 1, -1):
            matches = prefixes.get(".".join(segments[:i]), set())
            if matches:
                if len(matches) == 1:
                    resolved[segments[0]].update(matches)
                break
    return resolved


def inventory(root: Path, *, sibling: bool = False) -> dict[str, Any]:
    modules, edges = inspect_sources(root, include_imported_members=True)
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
    # Inventory the whole workspace, but resolve the editable wire package as a
    # dependency of oracle-intel, not as a module of the oracle_intel application.
    workspace_deps = set()
    workspace_contract = root / "packages/intel-contracts"
    has_workspace_contract = sibling and (workspace_contract / "pyproject.toml").is_file()
    if has_workspace_contract:
        workspace_deps.update(
            _dependency_names(read_project(workspace_contract)["project"]["dependencies"])
        )
    first_party = {
        m.name.partition(".")[0]
        for m in modules
        if not (has_workspace_contract and m.path.startswith("packages/intel-contracts/"))
    }
    imports = _external_imports(
        {
            e.target
            for e in edges
            if e.target.partition(".")[0] not in first_party | sys.stdlib_module_names
        },
        declared | workspace_deps,
    )
    imported = {name: sorted(owners) for name, owners in sorted(imports.items())}
    import_dists = set().union(*imports.values())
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
            "mapped_imports_not_declared": sorted(import_dists - declared - workspace_deps),
            "declared_by_workspace_packages": sorted(workspace_deps),
            "unmapped_import_roots": [name for name, owners in imported.items() if not owners],
        },
        "import_contracts": len(
            project.get("tool", {}).get("importlinter", {}).get("contracts", [])
        ),
    }


def ac_matrix(root: Path) -> dict[str, Any]:
    matrix = (root / _MATRIX).read_text(encoding="utf-8")
    headings = list(re.finditer(r"^### (AC-0[1-9]) — .+$", matrix, re.MULTILINE))
    open_items, closed_items = set(), set()
    for i, heading in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(matrix)
        section = matrix[heading.end() : end]
        if re.search(r"^\*\*Stato:\*\* APERTO\b", section, re.MULTILINE):
            open_items.add(heading[1])
        if re.search(r"^\*\*Stato:\*\* CHIUSO\b", section, re.MULTILINE):
            closed_items.add(heading[1])
    tracked = set(_git(root, "ls-files", "-z", "--", str(EVIDENCE_DIR)).decode().split("\x00"))
    evidence = check_packages(root, tracked)
    rows = []
    for key in sorted(_CRITERIA):
        artifacts = evidence.get(key, [])
        review = None
        if artifacts and key in closed_items and key not in open_items:
            review = manual_review(root, key, artifacts[0]["sha256"], tracked)
        rows.append(
            {
                "id": key,
                "status": "OPEN" if not review else "CLOSED",
                "verified_open_in_matrix": key in open_items,
                "artifacts": artifacts,
                "evidence_status": (
                    "SIGNED_OFF"
                    if review
                    else "EVIDENCE_PENDING_HUMAN_REVIEW"
                    if artifacts
                    else "MISSING"
                ),
                "manual_review": review,
            }
        )
    return {"criteria_source": _MATRIX, "criteria": rows, "promotion": "DISABLED"}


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
