"""GitHub metadata only: no clones, blobs, release bodies, patches, or code adoption."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import httpx
import yaml

from audit.repo_health import ac_matrix, audit_open_gaps, budget_findings

_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA = re.compile(r"^[a-f0-9]{40}$")
_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")
_STRUCTURE_NAMES = frozenset({"pyproject.toml", "package.json"})
_API = "https://api.github.com"
_MAX_BODY = 8 * 1024 * 1024
_ALLOWED_REPOS = frozenset(
    {
        "HKUDS/Vibe-Trading",
        "ZhuLinsen/daily_stock_analysis",
        "TauricResearch/TradingAgents",
        "nautechsystems/nautilus_trader",
        "wangzhe3224/awesome-systematic-trading",
    }
)


class RadarUnavailableError(RuntimeError):
    """GitHub metadata unavailable or incompatible; not evidence of no upstream change."""


@dataclass(frozen=True)
class Watch:
    repo: str
    primitive_name: str
    target_gap_id: str | None
    estimated_loc: int | None = None
    new_core_deps: int | None = None


@dataclass(frozen=True)
class DeltaCard:
    repo: str
    ref: str | None
    category: Literal["EXTRACT", "REFERENCE", "NO_ACTION"]
    primitive_name: str
    target_gap_id: str | None
    estimated_loc: int | None
    new_core_deps: int | None
    rationale: str


@dataclass(frozen=True)
class StructuralSnapshot:
    ref: str
    commit: str
    tree_sha: str
    folders: tuple[str, ...]
    manifests: dict[str, str]


class GitHubMetadata:
    def __init__(self, client: httpx.Client, cache: dict[str, Any]):
        self.client = client
        self.cache = cache

    def get(self, path: str, *, normalize: Any, missing: bool = False) -> Any:
        cached = self.cache.get(path)
        etag = cached.get("etag") if isinstance(cached, dict) else None
        headers = {"If-None-Match": etag} if isinstance(etag, str) else {}
        try:
            with self.client.stream("GET", _API + path, headers=headers) as response:
                if response.status_code == 304 and isinstance(cached, dict) and "data" in cached:
                    return cached["data"]
                if response.status_code == 404 and missing:
                    return None
                if response.status_code != 200:
                    raise RadarUnavailableError("GitHub metadata request not successful")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > _MAX_BODY:
                        raise RadarUnavailableError("GitHub metadata exceeds the read limit")
                data = normalize(json.loads(body))
                self.cache[path] = {"etag": response.headers.get("etag"), "data": data}
                return data
        except (httpx.HTTPError, TypeError, ValueError, KeyError, RecursionError):
            raise RadarUnavailableError("GitHub metadata unavailable or invalid") from None

    def snapshot(self, repo: str) -> StructuralSnapshot | None:
        if not _REPO.fullmatch(repo) or repo not in _ALLOWED_REPOS:
            raise RadarUnavailableError("Not a configured radar repository")
        base = f"/repos/{repo}"
        tag = self.get(
            f"{base}/releases/latest", normalize=lambda d: _ref(d["tag_name"]), missing=True
        )
        if tag is None:
            tag = self.get(
                f"{base}/tags?per_page=1", normalize=lambda d: _ref(d[0]["name"]) if d else None
            )
        if tag is None:
            return None
        ref_path = f"{base}/git/ref/tags/{quote(tag, safe='/')}"
        kind, commit = self.get(ref_path, normalize=_object_reference)
        for _ in range(3):
            if kind != "tag":
                break
            kind, commit = self.get(f"{base}/git/tags/{commit}", normalize=_object_reference)
        if kind != "commit":
            raise RadarUnavailableError("Published tag does not resolve to a commit")
        tree_sha = self.get(
            f"{base}/git/commits/{commit}", normalize=lambda data: _git_sha(data["tree"]["sha"])
        )
        tree = self.get(f"{base}/git/trees/{tree_sha}?recursive=1", normalize=_structure)
        return StructuralSnapshot(tag, commit, tree_sha, tuple(tree["folders"]), tree["manifests"])


def _object_reference(payload: dict[str, Any]) -> list[str]:
    reference = payload["object"]
    kind = reference["type"]
    if kind not in ("commit", "tag"):
        raise RadarUnavailableError("Tag target is not a commit or annotated tag")
    return [kind, _git_sha(reference["sha"])]


def _ref(value: str) -> str:
    if not _REF.fullmatch(value) or ".." in value.split("/"):
        raise RadarUnavailableError("Invalid release or tag reference")
    return value


def _git_sha(value: str) -> str:
    if not _SHA.fullmatch(value):
        raise RadarUnavailableError("Invalid Git object identity")
    return value


def _structure(data: dict[str, Any]) -> dict[str, Any]:
    if data["truncated"] is not False:
        raise RadarUnavailableError("Incomplete Git tree inventory")
    folders, manifests = [], {}
    for node in data["tree"]:
        path = node["path"]
        # Ignore unusual names, not raw input or file content: only narrow structural labels.
        if not _REF.fullmatch(path) or any(part.startswith(".") for part in path.split("/")):
            continue
        if node["type"] == "tree" and path.count("/") <= 1:
            folders.append(path)
        if node["type"] == "blob" and Path(path).name in _STRUCTURE_NAMES:
            manifests[path] = _git_sha(node["sha"])
    return {"folders": sorted(set(folders)), "manifests": dict(sorted(manifests.items()))}


def watchlist(path: Path) -> tuple[Watch, ...]:
    raw = yaml.safe_load(path.read_bytes())
    watches = tuple(Watch(**value) for value in raw["repositories"])
    if not watches or len({w.repo for w in watches}) != len(watches):
        raise ValueError("Radar watchlist must have unique repositories")
    if any(w.repo not in _ALLOWED_REPOS for w in watches):
        raise ValueError("Radar watchlist has unauthorized repositories")
    return watches


def is_verified_gap(root: Path, gap: str | None) -> bool:
    if gap == "AUDIT-ORPHAN-BASELINE":
        return any(item["id"] == gap for item in audit_open_gaps(budget_findings(root)))
    if gap is None or not re.fullmatch(r"AC-0[1-9]", gap):
        return False
    return any(
        row["id"] == gap and row["verified_open_in_matrix"] for row in ac_matrix(root)["criteria"]
    )


def run_radar(
    root: Path, client: httpx.Client, cache: dict[str, Any]
) -> tuple[dict[str, Any], bool]:
    cards = []
    deltas: dict[str, dict[str, list[str]] | None] = {}
    entry_cache = cache.setdefault("requests", {})
    snapshots = cache.setdefault("snapshots", {})
    api = GitHubMetadata(client, entry_cache)
    failed = False
    for watch in watchlist(root / "config/radar_watchlist.yaml"):
        category: Literal["EXTRACT", "REFERENCE", "NO_ACTION"]
        try:
            current = api.snapshot(watch.repo)
            if current is None:
                cards.append(
                    DeltaCard(
                        watch.repo,
                        None,
                        "NO_ACTION",
                        watch.primitive_name,
                        watch.target_gap_id,
                        None,
                        None,
                        "No published release or tag.",
                    )
                )
                deltas[watch.repo] = None
                continue
            previous = snapshots.get(watch.repo)
            snapshots[watch.repo] = asdict(current)
            changed: dict[str, list[str]] | None = None
            if previous is not None:
                old, new = previous["manifests"], current.manifests
                changed = {
                    "folders_added": sorted(set(current.folders) - set(previous["folders"])),
                    "folders_removed": sorted(set(previous["folders"]) - set(current.folders)),
                    "manifests_added": sorted(new.keys() - old.keys()),
                    "manifests_removed": sorted(old.keys() - new.keys()),
                    "manifests_changed": sorted(
                        path for path in old.keys() & new.keys() if old[path] != new[path]
                    ),
                }
            deltas[watch.repo] = changed
            if not is_verified_gap(root, watch.target_gap_id):
                category, rationale = "NO_ACTION", "No verifiable open target gap."
            elif changed is None:
                category, rationale = (
                    "NO_ACTION",
                    "Initial structural snapshot; no earlier comparison.",
                )
            elif not any(changed.values()):
                category, rationale = "NO_ACTION", "No watched structural delta."
            elif (
                type(watch.estimated_loc) is int
                and 0 < watch.estimated_loc <= 300
                and type(watch.new_core_deps) is int
                and watch.new_core_deps == 0
            ):
                category, rationale = (
                    "EXTRACT",
                    "Review candidate only; footprint is a watchlist estimate, not a measurement.",
                )
            else:
                category, rationale = (
                    "REFERENCE",
                    "Verified open gap and structural delta; relevance still unproven.",
                )
            cards.append(
                DeltaCard(
                    watch.repo,
                    current.ref,
                    category,
                    watch.primitive_name,
                    watch.target_gap_id,
                    watch.estimated_loc if category == "EXTRACT" else None,
                    watch.new_core_deps if category == "EXTRACT" else None,
                    rationale,
                )
            )
        except RadarUnavailableError as exc:
            failed = True
            cards.append(
                DeltaCard(
                    watch.repo,
                    None,
                    "NO_ACTION",
                    watch.primitive_name,
                    watch.target_gap_id,
                    None,
                    None,
                    str(exc),
                )
            )
            deltas[watch.repo] = None
    for repo, snapshot in snapshots.items():
        base = f"/repos/{repo}"
        ref_path = f"{base}/git/ref/tags/{quote(snapshot['ref'], safe='/')}"
        keep = {
            f"{base}/releases/latest",
            f"{base}/tags?per_page=1",
            ref_path,
            f"{base}/git/commits/{snapshot['commit']}",
            f"{base}/git/trees/{snapshot['tree_sha']}?recursive=1",
        }
        for _ in range(3):
            ref = entry_cache.get(ref_path)
            data = ref.get("data") if isinstance(ref, dict) else None
            if not data or data[0] != "tag":
                break
            ref_path = f"{base}/git/tags/{data[1]}"
            keep.add(ref_path)
        for key in list(entry_cache):
            if key.startswith(base + "/") and key not in keep:
                del entry_cache[key]
    return {
        "schema_version": "oracle.radar.v1",
        "cards": [asdict(card) for card in cards],
        "structural_deltas": deltas,
        "status": "DEGRADED" if failed else "OK",
    }, failed
