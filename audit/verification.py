"""Fixed verification commands shared by the audit and by the MCP surface."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypedDict


class Verification(StrEnum):
    RUFF = "ruff"
    MYPY = "mypy"
    IMPORTS = "lint-imports"
    PYTEST = "pytest"
    AUDIT = "audit_repo_health"


STRICT_PATHS = ("core/", "application/", "execution/", "policy/", "intel_bridge/", "desk_analysts/")
_COMMANDS = {
    Verification.RUFF: ("ruff", "check", "--no-cache", "."),
    Verification.MYPY: ("mypy", "--strict", *STRICT_PATHS),
    Verification.IMPORTS: ("lint-imports", "--no-cache"),
    Verification.PYTEST: ("pytest", "-m", "not integration", "-q", "-rs"),
    Verification.AUDIT: ("python", "scripts/audit_repo_health.py"),
}


class CheckResult(TypedDict):
    check: str
    exit_code: int | None
    status: str
    counts: dict[str, int]


def _counts(check: Verification, output: str) -> dict[str, int]:
    if check == Verification.IMPORTS:
        match = re.search(r"^Contracts: (\d+) kept, (\d+) broken", output, re.MULTILINE)
        return {"kept": int(match[1]), "broken": int(match[2])} if match else {}
    if check == Verification.MYPY:
        match = re.search(r"Success: no issues found in (\d+) source files", output)
        return {"files": int(match[1])} if match else {}
    if check == Verification.PYTEST:
        summary = next(
            (
                line
                for line in reversed(output.splitlines())
                if re.search(r"\bin \d+(?:\.\d+)?s\b", line)
            ),
            "",
        )
        return {
            label: int(n)
            for n, label in re.findall(
                r"(\d+) (passed|skipped|deselected|failed|errors?)\b", summary
            )
        }
    if check == Verification.AUDIT:
        match = re.search(r"Architecture violations: (\d+)", output)
        return {"violations": int(match[1])} if match else {}
    return {}


def run_check(root: Path, check: Verification, *, isolate: bool) -> CheckResult:
    """No caller-supplied argv, shell expansion, env overlay or raw diagnostic response."""
    if not isinstance(check, Verification):
        raise ValueError("Unknown verification")
    with TemporaryDirectory(prefix="oracle-verify-") as scratch:
        tmp = Path(scratch)
        python = Path(sys.executable)
        exe, *args = _COMMANDS[check]
        executable = python if exe == "python" else python.with_name(exe)
        argv = [str(executable), *args]
        if isolate:
            # A fixed script (not shell input) brings up only private loopback and masks env files.
            argv = [
                "/usr/bin/unshare",
                "-Urnm",
                "/bin/bash",
                "-p",
                str(root / "ops/verification_namespace.sh"),
                *argv,
            ]
        env = {
            "PATH": f"{python.parent}:/usr/local/bin:/usr/bin:/bin",
            "HOME": scratch,
            "TMPDIR": scratch,
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TZ": "UTC",
            "PYTHONHASHSEED": "1",
            "UV_NO_ENV_FILE": "1",
            "PYTHON_DOTENV_DISABLED": "1",
            "UV_OFFLINE": "1",
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
            "POLARS_MAX_THREADS": "4",
            "MYPY_CACHE_DIR": str(tmp / "mypy"),
            "PYTHONPYCACHEPREFIX": str(tmp / "pycache"),
            "PYTEST_ADDOPTS": f"-o cache_dir={tmp / 'pytest'}",
        }
        try:
            with (
                (tmp / "checks.log").open("w+b") as log,
                subprocess.Popen(
                    argv,
                    cwd=root,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                ) as child,
            ):
                try:
                    code = child.wait(timeout=600)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
                    raise
                log.seek(max(0, log.tell() - 65536))
                counts = _counts(check, log.read().decode(errors="replace"))
            return {
                "check": check.value,
                "exit_code": code,
                "counts": counts,
                "status": "PASS" if code == 0 else "FAILED",
            }
        except (OSError, subprocess.TimeoutExpired):
            return {"check": check.value, "exit_code": None, "counts": {}, "status": "UNAVAILABLE"}
