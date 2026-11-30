"""Constrain writes to review-only directories and enforce the weekly proposal quota."""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


class DraftRefusedError(ValueError):
    """A review draft could not be recorded safely."""


@contextmanager
def _directory(root: Path, parts: tuple[str, ...], *, create: bool) -> Iterator[int]:
    directory = os.open(root, _DIR_FLAGS)
    try:
        for part in parts:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, mode=0o700, dir_fd=directory)
            child = os.open(part, _DIR_FLAGS, dir_fd=directory)
            os.close(directory)
            directory = child
        yield directory
    finally:
        os.close(directory)


def read_snapshot(root: Path, relative: str) -> object:
    parts = Path(relative).parts
    if not parts or any(part in {"/", ".."} for part in parts):
        raise DraftRefusedError("Unsupported report path")
    limit = 32 * 1024 * 1024
    with _directory(root, parts[:-1], create=False) as directory:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        with os.fdopen(os.open(parts[-1], flags, dir_fd=directory), "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise DraftRefusedError("Not a bounded regular report")
            payload = source.read(limit + 1)
    if len(payload) > limit:
        raise DraftRefusedError("Report exceeds the read limit")
    return json.loads(payload)


def _contains_credential(value: str, secrets: tuple[str, ...]) -> bool:
    return any(secret and secret in value for secret in secrets) or bool(
        re.search(
            r"(?i)(?:\b[a-z][a-z0-9+.-]*://[^/\s]*@|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
            r"\b(?:api[_-]?key|password|token|secret)\s*[:=]\s*\S|\bBearer\s+\S|"
            r"\b(?:ghp_|github_pat_|sk-)[A-Za-z0-9_-]{8,})",
            value,
        )
    )


def _write(directory: int, name: str, value: str) -> None:
    tmp = f".oracle-{uuid4().hex}.tmp"
    # A hard link publishes complete bytes without replacing existing files or following symlinks.
    with os.fdopen(
        os.open(tmp, _FILE_FLAGS, 0o600, dir_fd=directory), "w", encoding="utf-8"
    ) as out:
        try:
            out.write(value)
            out.flush()
            os.fsync(out.fileno())
            os.link(tmp, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            os.fsync(directory)
        finally:
            os.unlink(tmp, dir_fd=directory)


def save_draft(
    root: Path, slug: str, *, proposal: bool, text: str, secrets: tuple[str, ...]
) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", slug) or _contains_credential(text, secrets):
        raise DraftRefusedError("Draft contains disallowed data or an invalid name")
    parts = ("reports", "proposals") if proposal else ("docs", "ADR", "drafts")
    now = datetime.now(UTC)
    iso_year, iso_week, _ = now.isocalendar()
    prefix = f"{iso_year}-W{iso_week:02}-"
    name = f"{prefix if proposal else ''}{slug}{'.json' if proposal else '.md'}"
    try:
        with _directory(root, parts, create=True) as directory:
            if proposal:
                fd = os.open(
                    ".quota.lock",
                    os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                    0o600,
                    dir_fd=directory,
                )
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise DraftRefusedError("Unsafe proposal quota file")
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    if (
                        sum(
                            f.startswith(prefix) and f.endswith(".json")
                            for f in os.listdir(directory)
                        )
                        >= 3
                    ):
                        raise DraftRefusedError("Weekly proposal quota exhausted")
                    document = {
                        **json.loads(text),
                        "status": "DRAFT_REVIEW_REQUIRED",
                        "created_date_utc": now.date().isoformat(),
                    }
                    _write(directory, name, json.dumps(document, indent=2, sort_keys=True) + "\n")
                finally:
                    os.close(fd)
            else:
                _write(directory, name, text)
    except OSError:
        raise DraftRefusedError("Draft storage unavailable, unsafe, or already exists") from None
    return "/".join((*parts, name))
