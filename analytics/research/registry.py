"""One append-only SQLite registry for research evidence, not trade or risk state."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Literal

DEFAULT_REGISTRY = Path("experiments/research_registry.db")
type TestKind = Literal["alpha", "veto"]
type Metric = int | float | None
type RecordFamily = Literal["experiment", "thesis", "outcome", "r4_spec", "r4_fold"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS hypotheses (
    hypothesis_id TEXT PRIMARY KEY NOT NULL, statement TEXT NOT NULL, registered_at TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS preregs (
    prereg_sha256 TEXT PRIMARY KEY NOT NULL,
    hypothesis_id TEXT NOT NULL REFERENCES hypotheses(hypothesis_id),
    dataset_pin_sha256 TEXT NOT NULL, git_commit TEXT NOT NULL,
    test_kind TEXT NOT NULL CHECK (test_kind IN ('alpha','veto')),
    holdout_sha256 TEXT, manifest BLOB NOT NULL, registered_at TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS holdout_seals (
    prereg_sha256 TEXT PRIMARY KEY NOT NULL REFERENCES preregs(prereg_sha256),
    holdout_sha256 TEXT UNIQUE NOT NULL, sealed_at TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS trials (
    trial_id TEXT PRIMARY KEY NOT NULL,
    hypothesis_id TEXT NOT NULL REFERENCES hypotheses(hypothesis_id),
    prereg_sha256 TEXT NOT NULL REFERENCES preregs(prereg_sha256),
    dataset_pin_sha256 TEXT NOT NULL, git_commit TEXT NOT NULL,
    test_kind TEXT NOT NULL CHECK (test_kind IN ('alpha','veto')),
    n_trials_cumulative INTEGER NOT NULL CHECK (n_trials_cumulative > 0),
    metrics_json TEXT NOT NULL CHECK (json_valid(metrics_json)), verdict TEXT NOT NULL,
    recorded_at TEXT NOT NULL, UNIQUE (test_kind, n_trials_cumulative)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS trials_prereg ON trials(prereg_sha256);
-- Context/monitoring without a verified prereg and dataset cannot become a trial.
CREATE TABLE IF NOT EXISTS unqualified_records (
    family TEXT NOT NULL CHECK (family IN ('experiment','thesis','outcome','r4_spec','r4_fold')),
    record_id TEXT NOT NULL, parent_id TEXT, recorded_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    PRIMARY KEY (family, record_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS research_records_by_parent ON unqualified_records(family, parent_id);
"""
_KEYS = {
    "hypotheses": "hypothesis_id = NEW.hypothesis_id",
    "preregs": "prereg_sha256 = NEW.prereg_sha256",
    "holdout_seals": "prereg_sha256 = NEW.prereg_sha256 OR holdout_sha256 = NEW.holdout_sha256",
    "trials": "trial_id = NEW.trial_id OR (test_kind = NEW.test_kind AND "
    "n_trials_cumulative = NEW.n_trials_cumulative)",
    "unqualified_records": "family = NEW.family AND record_id = NEW.record_id",
}


class RegistryError(ValueError):
    """Incomplete, conflicting, or invalid research evidence."""


def _stamp() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _hex(value: str, length: int = 64) -> str:
    if not re.fullmatch(rf"[a-f0-9]{{{length}}}", value):
        raise RegistryError(f"Expected a lowercase {length}-hex identity")
    return value


def _label(value: str) -> str:
    if not value.strip() or len(value) > 4096 or "\x00" in value:
        raise RegistryError("Expected nonempty bounded text")
    return value


def _kind(value: TestKind) -> TestKind:
    if value not in ("alpha", "veto"):
        raise RegistryError("Test kind must be alpha or veto")
    return value


def _metrics(value: Mapping[str, Metric]) -> str:
    if any(
        not isinstance(key, str)
        or not key
        or (metric is not None and type(metric) not in (float, int))
        for key, metric in value.items()
    ):
        raise RegistryError("Metrics must be named real numbers or null")
    measured = value.get("measured")
    if "measured" in value:
        if measured is not None and (type(measured) is not int or measured < 0):
            raise RegistryError("measured must be a nonnegative integer or null")
        if not measured:
            for key, metric in value.items():
                if key == "measured":
                    continue
                if metric is None or (key.startswith("n_") and type(metric) is int and metric >= 0):
                    continue
                raise RegistryError("Metrics without observations must be null")
    return _canonical_json(dict(value))


@dataclass(frozen=True, slots=True)
class Trial:
    trial_id: str
    hypothesis_id: str
    prereg_sha256: str
    dataset_pin_sha256: str
    git_commit: str
    test_kind: TestKind
    n_trials_cumulative: int
    metrics_json: str
    verdict: str
    recorded_at: str


@dataclass(frozen=True, slots=True)
class UnqualifiedRecord:
    family: RecordFamily
    record_id: str
    parent_id: str | None
    recorded_at: str
    payload_json: str


class ResearchArtifactRegistry:
    """File-backed SQLite WAL; each write is isolated, reads never create a file."""

    def __init__(self, path: str | Path = DEFAULT_REGISTRY) -> None:
        self.path = Path(path).absolute()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA recursive_triggers=ON")
            if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise RegistryError("Research registry requires SQLite WAL")
            conn.execute("PRAGMA synchronous=FULL")
            conn.executescript(_SCHEMA)
            for table, key_predicate in _KEYS.items():
                for operation in ("UPDATE", "DELETE"):
                    conn.execute(f"""
                        CREATE TRIGGER IF NOT EXISTS {table}_no_{operation}
                        BEFORE {operation} ON {table}
                        BEGIN SELECT RAISE(ABORT, 'immutable research evidence'); END
                    """)
                # Also block REPLACE when an external connection has recursive triggers off.
                conn.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS {table}_no_replace BEFORE INSERT ON {table}
                    WHEN EXISTS (SELECT 1 FROM {table} WHERE {key_predicate})
                    BEGIN SELECT RAISE(ABORT, 'immutable research evidence'); END
                """)
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                yield conn

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection | None]:
        if not self.path.is_file():
            yield None
            return
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            yield conn

    def register_hypothesis(self, hypothesis_id: str, statement: str) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT INTO hypotheses VALUES (?, ?, ?)",
                (_label(hypothesis_id), _label(statement), _stamp()),
            )

    def register_prereg(
        self,
        hypothesis_id: str,
        manifest: bytes,
        *,
        dataset_pin_sha256: str,
        git_commit: str,
        test_kind: TestKind,
        holdout_sha256: str | None = None,
    ) -> str:
        """Store exact bytes after the caller has verified the manifest and tree."""
        if not manifest:
            raise RegistryError("A prereg must have frozen input bytes")
        digest = sha256(manifest).hexdigest()
        with self._write() as conn:
            conn.execute(
                "INSERT INTO preregs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    digest,
                    _label(hypothesis_id),
                    _hex(dataset_pin_sha256),
                    _hex(git_commit, 40),
                    _kind(test_kind),
                    _hex(holdout_sha256) if holdout_sha256 is not None else None,
                    manifest,
                    _stamp(),
                ),
            )
        return digest

    @staticmethod
    def _prereg(conn: sqlite3.Connection, prereg_sha256: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM preregs WHERE prereg_sha256 = ?", (_hex(prereg_sha256),)
        ).fetchone()
        if not isinstance(row, sqlite3.Row) or sha256(row["manifest"]).hexdigest() != prereg_sha256:
            raise RegistryError("Preregistration is missing or its frozen bytes do not match")
        return row

    def seal_holdout(self, prereg_sha256: str, holdout: bytes) -> str:
        digest = sha256(holdout).hexdigest()
        with self._write() as conn:
            pin = self._prereg(conn, prereg_sha256)
            if not holdout or pin["holdout_sha256"] != digest:
                raise RegistryError("Holdout bytes do not match the preregistered pin")
            conn.execute(
                "INSERT INTO holdout_seals VALUES (?, ?, ?)", (prereg_sha256, digest, _stamp())
            )
        return digest

    def record_trial(
        self,
        trial_id: str,
        *,
        hypothesis_id: str,
        prereg_sha256: str,
        dataset_pin_sha256: str,
        git_commit: str,
        test_kind: TestKind,
        metrics: Mapping[str, Metric],
        verdict: str,
        holdout: bytes | None = None,
    ) -> Trial:
        expected = (
            _label(hypothesis_id),
            _hex(dataset_pin_sha256),
            _hex(git_commit, 40),
            _kind(test_kind),
        )
        payload = _metrics(metrics)
        with self._write() as conn:
            pin = self._prereg(conn, prereg_sha256)
            fields = ("hypothesis_id", "dataset_pin_sha256", "git_commit", "test_kind")
            if tuple(pin[field] for field in fields) != expected:
                raise RegistryError("Trial does not match its preregistration")
            if pin["holdout_sha256"] is not None:
                seal = conn.execute(
                    "SELECT holdout_sha256 FROM holdout_seals WHERE prereg_sha256=?",
                    (prereg_sha256,),
                ).fetchone()
                if (
                    seal is None
                    or holdout is None
                    or seal[0] != sha256(holdout).hexdigest()
                    or seal[0] != pin["holdout_sha256"]
                ):
                    raise RegistryError("This trial requires the exact sealed holdout")
                if conn.execute(
                    "SELECT 1 FROM trials WHERE prereg_sha256=? LIMIT 1", (prereg_sha256,)
                ).fetchone():
                    raise RegistryError("A sealed holdout trial cannot be rerun")
            elif holdout is not None:
                raise RegistryError("Holdout usage must be preregistered")
            n = int(
                conn.execute(
                    "SELECT coalesce(max(n_trials_cumulative),0)+1 FROM trials WHERE test_kind=?",
                    (test_kind,),
                ).fetchone()[0]
            )
            stamp = _stamp()
            trial = Trial(
                _label(trial_id),
                hypothesis_id,
                prereg_sha256,
                dataset_pin_sha256,
                git_commit,
                test_kind,
                n,
                payload,
                _label(verdict),
                stamp,
            )
            conn.execute(
                "INSERT INTO trials VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    trial.trial_id,
                    hypothesis_id,
                    prereg_sha256,
                    dataset_pin_sha256,
                    git_commit,
                    test_kind,
                    n,
                    payload,
                    verdict,
                    stamp,
                ),
            )
        return trial

    def list_trials(
        self, test_kind: TestKind, *, hypothesis_id: str | None = None, limit: int = 100
    ) -> tuple[Trial, ...] | None:
        """Bound and isolate the query by test kind; None means no registry available."""
        if type(limit) is not int or not 1 <= limit <= 200:
            raise RegistryError("Trial query limit must be in 1..200")
        with self._read() as conn:
            if conn is None:
                return None
            rows = conn.execute(
                """SELECT * FROM trials WHERE test_kind=?
                AND (? IS NULL OR hypothesis_id=?) ORDER BY n_trials_cumulative DESC LIMIT ?""",
                (_kind(test_kind), hypothesis_id, hypothesis_id, limit),
            )
            return tuple(Trial(**dict(row)) for row in rows)

    def append_record(
        self,
        family: RecordFamily,
        record_id: str,
        *,
        recorded_at: str,
        payload: object,
        parent_id: str | None = None,
    ) -> None:
        """Preserve evidence that has no demonstrated prereg, without counting it as a trial."""
        with self._write() as conn:
            conn.execute(
                "INSERT INTO unqualified_records VALUES (?, ?, ?, ?, ?)",
                (
                    family,
                    _label(record_id),
                    parent_id,
                    _label(recorded_at),
                    _canonical_json(payload),
                ),
            )

    def records(
        self, family: RecordFamily, *, record_id: str | None = None
    ) -> list[UnqualifiedRecord]:
        with self._read() as conn:
            if conn is None:
                return []
            rows = conn.execute(
                """SELECT * FROM unqualified_records WHERE family=?
                AND (? IS NULL OR record_id=?) ORDER BY recorded_at, record_id""",
                (family, record_id, record_id),
            )
            return [UnqualifiedRecord(**dict(row)) for row in rows]

    def import_legacy(
        self, backup: Path, source: Literal["experiments", "trial_ledger", "r4_search"]
    ) -> int:
        """Copy a legacy SQLite snapshot, atomically; never upgrade it into qualified evidence."""
        source_path = backup.resolve(strict=True)
        if source_path == self.path.resolve() or not source_path.is_file():
            raise RegistryError("Specify a separate, regular SQLite backup")
        inserted = 0
        with (
            closing(sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)) as old,
            self._write() as new,
        ):
            old.row_factory = sqlite3.Row
            old.execute("PRAGMA query_only=ON")
            old.execute("BEGIN")
            for record in _legacy_rows(old, source):
                current = new.execute(
                    "SELECT * FROM unqualified_records WHERE family=? AND record_id=?",
                    (record.family, record.record_id),
                ).fetchone()
                if current is not None:
                    if UnqualifiedRecord(**dict(current)) != record:
                        raise RegistryError(
                            "Historical identity already exists with different evidence"
                        )
                    continue
                new.execute(
                    "INSERT INTO unqualified_records VALUES (?, ?, ?, ?, ?)",
                    (
                        record.family,
                        record.record_id,
                        record.parent_id,
                        record.recorded_at,
                        record.payload_json,
                    ),
                )
                inserted += 1
        return inserted


def _legacy_rows(conn: sqlite3.Connection, source: str) -> Iterator[UnqualifiedRecord]:
    if source == "experiments":
        for row in conn.execute(
            "SELECT id, parent_id, data, created_at FROM experiments ORDER BY id"
        ):
            yield UnqualifiedRecord(
                "experiment", row["id"], row["parent_id"], row["created_at"], row["data"]
            )
    elif source == "trial_ledger":
        for row in conn.execute("SELECT * FROM theses ORDER BY id"):
            yield UnqualifiedRecord(
                "thesis", row["thesis_id"], None, row["registered_at"], _canonical_json(dict(row))
            )
        for row in conn.execute("SELECT * FROM outcomes ORDER BY id"):
            payload = _canonical_json(dict(row))
            identity = sha256(payload.encode()).hexdigest()
            yield UnqualifiedRecord(
                "outcome", identity, row["thesis_id"], row["closed_at"], payload
            )
    elif source == "r4_search":
        stamps: dict[str, str] = {}
        for row in conn.execute("SELECT * FROM specs ORDER BY id"):
            stamp = datetime.fromtimestamp(row["created_at"], UTC).isoformat(
                timespec="microseconds"
            )
            stamps[row["id"]] = stamp
            yield UnqualifiedRecord("r4_spec", row["id"], None, stamp, _canonical_json(dict(row)))
        for row in conn.execute("SELECT * FROM wf_folds ORDER BY id"):
            spec, fold = row["spec_id"], row["fold_idx"]
            yield UnqualifiedRecord(
                "r4_fold", f"{spec}:{fold}", spec, stamps[spec], _canonical_json(dict(row))
            )
    else:
        raise RegistryError("Unknown historical source")
