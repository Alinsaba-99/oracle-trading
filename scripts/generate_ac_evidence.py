#!/usr/bin/env python3
"""Capture, publish and verify local §0 evidence. Never approve or activate anything."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from audit.ac_evidence import (
    AC07_DRAFTS,
    AC_IDS,
    ARTIFACTS,
    EVIDENCE_DIR,
    IMAGES,
    MANIFEST,
    RECEIPT_VERSION,
    REVIEWER,
    SUITES,
    cases_from_junit,
    check_packages,
    docker_versions,
    git,
    hash_manifest,
    json_bytes,
    nodeids_bytes,
    package_documents,
    receipt_command,
    render_markdown,
    safe_bytes,
    sha,
    storage_path,
    tracked,
)

ROOT = Path(__file__).resolve().parents[1]
INTEL = ROOT.parent / "oracle-intel"
_INPUTS = {
    "oracle-trading": (
        "uv.lock",
        "pyproject.toml",
        ".gitleaks.toml",
        "ops/replay-inputs.sha256",
        "db/schema.sql",
        "db/migrations/002_paper_execution_state.sql",
        "db/migrations/003_intel_shadow_state.sql",
        "db/migrations/004_promotion_rollback_state.sql",
        "ops/test_database_roles.sql",
        "ops/test_database_grants.sql",
        "tests/fixtures/bridge_snapshots.json",
        "tests/integration/test_intel_e2e_faults.py",
        "tests/integration/test_intel_stage1_equivalence.py",
        "tests/integration/test_paper_execution_postgres.py",
        "tests/unit/test_intel_intraday_refresh.py",
        "tests/unit/test_intel_markout.py",
        "analytics/research/ablation_harness.py",
        "analytics/research/registry.py",
        "tests/unit/test_ac07_ablation_harness.py",
        "tests/integration/test_ac09_promotion_rollback.py",
        "execution/rollback_controller.py",
        "core/domain/guard.py",
        "core/domain/promotion_manifest.py",
        "core/paper_execution_repository.py",
        "apps/cli/research_commands.py",
        *AC07_DRAFTS.values(),
    ),
    "oracle-intel": (
        "uv.lock",
        "tests/fixtures/bridge_snapshots.json",
        "tests/fixtures/shocksignal.golden.json",
        "tests/fixtures/shocksignal.revision2.golden.json",
        "config/calendars/sessions.yaml",
    ),
}


def _text(root: Path, *args: str) -> str:
    return git(root, *args).decode().strip()


def _identity(root: Path, *, staged: bool = False) -> dict[str, str]:
    if Path(_text(root, "rev-parse", "--show-toplevel")) != root or root.is_symlink():
        raise ValueError(f"expected the actual checkout: {root.name}")
    commit = _text(root, "rev-parse", "HEAD")
    head_tree = _text(root, "rev-parse", "HEAD^{tree}")
    # Staged capture is deliberate: the evidence and the commit carrying it
    # cannot describe their own SHA. The source tree contains exactly the
    # staged bytes, with no unstaged/untracked input. A clean capture is preferred.
    if staged:
        if _text(root, "diff", "--name-only") or _text(
            root, "ls-files", "--others", "--exclude-standard"
        ):
            raise ValueError("staged capture requires every source change in the index")
    elif _text(root, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError(f"capture requires a clean {root.name} checkout")
    tree = _text(root, "write-tree") if staged else head_tree
    return {
        "git_commit": commit,
        "git_tree": tree,
        "head_tree": head_tree,
        "source_state": "CLEAN_HEAD" if tree == head_tree else "STAGED_INDEX",
    }


def _frozen_inputs() -> dict[str, str]:
    hashes = {}
    for root in (ROOT, INTEL):
        for name in _INPUTS[root.name]:
            if name not in tracked(root, Path(name)):
                raise ValueError(f"input is not versioned: {root.name}/{name}")
            hashes[f"{root.name}/{name}"] = sha(safe_bytes(root, name))
    for line in safe_bytes(ROOT, "ops/replay-inputs.sha256").decode().splitlines():
        expected, name = line.split(maxsplit=1)
        if name not in tracked(ROOT, Path(name)) or sha(safe_bytes(ROOT, name)) != expected:
            raise ValueError(f"replay pin mismatch: {name}")
        hashes[f"{ROOT.name}/{name}"] = expected
    return hashes


def capture(directory: Path, *, staged: bool) -> Path:
    if directory == Path("/tmp") or not directory.is_relative_to(Path("/tmp")):
        raise ValueError("capture must use a new private directory under /tmp")
    directory.mkdir(mode=0o700)
    (directory / "unit-fixture").mkdir(mode=0o700)
    identities = {
        root.name: _identity(root, staged=staged and root == ROOT) for root in (ROOT, INTEL)
    }
    workflow = safe_bytes(ROOT, ".github/workflows/ci.yml").decode()
    if f"ref: {identities[INTEL.name]['git_commit']}" not in workflow:
        raise ValueError("Intel must match the pinned CI revision")
    hashes = _frozen_inputs()
    env_base = {
        "PATH": os.environ["PATH"],
        "HOME": str(directory),
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "UV_NO_ENV_FILE": "1",
        "PYTHON_DOTENV_DISABLED": "1",
        "UV_OFFLINE": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_CACHE_DIR": str(directory / "uv-cache"),
        "GIT_OPTIONAL_LOCKS": "0",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "POLARS_MAX_THREADS": "4",
    }
    jobs = {
        "full": (
            ["bash", "-p", "ops/test_paper_postgres.sh", "full"],
            {"ORACLE_TEST_JUNIT": str(directory / "full.xml")},
        ),
        "marked": (
            ["bash", "-p", "ops/test_paper_postgres.sh", "marked"],
            {"ORACLE_TEST_JUNIT": str(directory / "marked.xml")},
        ),
        "audit": (
            [
                "uv",
                "run",
                "--frozen",
                "python",
                "scripts/audit_repo_health.py",
                "--output",
                str(directory / "audit.json"),
            ],
            {"ORACLE_AUDIT_SYSTEMD_USER_DIR": str(directory / "unit-fixture")},
        ),
    }
    for key, args in {
        "offline": [
            "uv",
            "run",
            "--frozen",
            "pytest",
            "tests/",
            "-q",
            "-m",
            "not integration and not slow",
            "-rs",
        ],
        "prices": [
            "uv",
            "run",
            "--frozen",
            "pytest",
            "tests/unit/test_intel_intraday_refresh.py",
            "tests/unit/test_intel_markout.py",
            "-v",
        ],
        "ablation": [
            "uv",
            "run",
            "--frozen",
            "pytest",
            "tests/unit/test_ac07_ablation_harness.py",
            "-q",
        ],
        "replay": ["bash", "-p", "ops/check_replay_determinism.sh", str(directory / "replay")],
    }.items():
        if key != "replay":
            args += ["-o", "junit_family=xunit1", "--junitxml", str(directory / f"{key}.xml")]
        jobs[key] = (["bash", "-p", "ops/evidence_offline.sh", str(directory), *args], {})

    def run(label: str) -> dict[str, str | int]:
        argv, extra = jobs[label]
        # The venv must already be synced; these commands use frozen, offline dependencies.
        env = {**env_base, **extra}
        with (directory / f"{label}.log").open("wb") as log:
            result = subprocess.run(
                argv,
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=900,
                check=False,
            )
        print(f"{label}: exit {result.returncode}", flush=True)
        return {"command": receipt_command(env, argv), "exit_code": result.returncode}

    # The offline jobs share a sandbox and run in order; the Docker suites
    # have independent containers, ports, DB roles and temporary paths.
    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = {label: pool.submit(run, label) for label in ("full", "marked")}
        commands = {
            label: run(label) for label in ("audit", "prices", "replay", "offline", "ablation")
        }
        commands.update({label: future.result() for label, future in pending.items()})
    if any(command["exit_code"] != 0 for command in commands.values()):
        raise ValueError(f"capture failed; see logs in {directory}")
    counts = {}
    for suite in SUITES:
        n, cases = cases_from_junit(safe_bytes(directory, f"{suite}.xml"))
        counts[suite] = n
        (directory / f"{suite}.nodeids.txt").write_bytes(nodeids_bytes(cases))
    outputs = {name: safe_bytes(directory, name) for name in ARTIFACTS}
    if (
        identities != {r.name: _identity(r, staged=staged and r == ROOT) for r in (ROOT, INTEL)}
        or hashes != _frozen_inputs()
    ):
        raise ValueError("source identity changed during capture")
    receipt = {
        "schema_version": RECEIPT_VERSION,
        "date_utc": datetime.now(UTC).date().isoformat(),
        "repositories": identities,
        "inputs": hashes,
        "commands": commands,
        "counts": counts,
        "outputs": {name: sha(data) for name, data in outputs.items()},
        "environment": {
            "docker_images": IMAGES,
            "versions": docker_versions(outputs["full.log"].decode()),
            "mode": "PAPER_DISPOSABLE_AND_OFFLINE_REPLAY",
            "dsn": "DISPOSABLE_LOOPBACK_ONLY",
        },
        "replay_sha256": sha(outputs["replay/replay-1.json"]),
    }
    package_documents(receipt, outputs)  # No receipt for an incomplete capture.
    (directory / "run.json").write_bytes(json_bytes(receipt))
    return directory


def _validate_pending_replacement(dest: Path, expected: set[str]) -> None:
    """Only replace the previous checksummed, versioned, unsigned delivery."""
    existing = set()
    for path in dest.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("unsafe existing delivery")
        if path.is_file():
            existing.add(path.relative_to(dest).as_posix())
    if (
        not existing <= expected
        or not {MANIFEST, "run.json"} <= existing
        or not {f"{EVIDENCE_DIR}/{name}" for name in existing} <= tracked(ROOT, EVIDENCE_DIR)
    ):
        raise ValueError("existing delivery contains unversioned or unrecognized paths")
    baseline = {name: safe_bytes(dest, name) for name in existing - {MANIFEST}}
    if safe_bytes(dest, MANIFEST) != hash_manifest(baseline):
        raise ValueError("existing delivery bytes do not match its checksum manifest")
    for cid in AC_IDS:
        if f"{cid}.json" not in baseline:
            continue
        doc = json.loads(baseline[f"{cid}.json"])
        if (
            doc["criterion"] != cid
            or doc["reviewer"] != REVIEWER
            or doc.get("status", "OPEN") != "OPEN"
        ):
            raise ValueError("refusing to replace non-pending evidence")


def publish(directory: Path, *, check_only: bool = False, replace_pending: bool = False) -> None:
    receipt = json.loads(safe_bytes(directory, "run.json"))
    outputs = {name: safe_bytes(directory, name) for name in ARTIFACTS}
    docs = package_documents(receipt, outputs)
    expected = {
        "run.json": json_bytes(receipt),
        **{
            storage_path(name): gzip.compress(data, compresslevel=6, mtime=0)
            for name, data in outputs.items()
        },
    }
    for criterion, doc in docs.items():
        expected[f"{criterion}.json"] = json_bytes(doc)
        expected[f"{criterion}.md"] = render_markdown(doc)
    if check_only:
        return
    dest = ROOT / EVIDENCE_DIR
    if any(p.is_symlink() for p in (dest, dest.parent, dest.parent.parent)):
        raise ValueError("unsafe evidence directory")
    expected[MANIFEST] = hash_manifest(expected)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".ac-packages-", dir=dest.parent) as scratch:
        tmp = Path(scratch) / "ac"
        for path, data in expected.items():
            target = tmp / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        old = Path(scratch) / "previous"
        if dest.exists():
            if any(dest.iterdir()):
                if not replace_pending:
                    raise ValueError("evidence already exists; no implicit replacement")
                _validate_pending_replacement(dest, set(expected))
            dest.replace(old)
        try:
            tmp.replace(dest)
        except OSError:
            if old.exists():
                old.replace(dest)
            raise
    print(f"{len(docs)} pending review packages: {EVIDENCE_DIR}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    collect = actions.add_parser("capture", help="run disposable, offline, replay and audit gates")
    collect.add_argument("directory", type=Path, help="new private scratch directory under /tmp")
    collect.add_argument(
        "--staged",
        action="store_true",
        help="capture an exact staged source tree, not an unstaged tree",
    )
    deliver = actions.add_parser("publish")
    deliver.add_argument("directory", type=Path)
    deliver.add_argument("--replace-pending", action="store_true")
    actions.add_parser("check-capture").add_argument("directory", type=Path)
    actions.add_parser("verify", help="verify committed/staged package bytes and evidence")
    args = parser.parse_args()
    try:
        if args.action == "capture":
            capture(args.directory.resolve(), staged=args.staged)
        elif args.action in {"publish", "check-capture"}:
            publish(
                args.directory.resolve(),
                check_only=args.action == "check-capture",
                replace_pending=getattr(args, "replace_pending", False),
            )
        else:
            packages = check_packages(ROOT, tracked(ROOT, EVIDENCE_DIR))
            if packages.keys() != set(AC_IDS):
                raise ValueError("missing or invalid versioned §0 packages")
            for group in packages.values():
                for item in group:
                    print(f"{item['sha256']}  {item['path']}")
    except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        print(f"§0 evidence unavailable: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
