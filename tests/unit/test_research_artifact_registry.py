from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

import pytest

from analytics.research.factory import prereg
from analytics.research.registry import RegistryError, ResearchArtifactRegistry

_DATA = "d" * 64
_COMMIT = "c" * 40
_HOLDOUT = b"exact holdout observations"


def _manifest(kind: str, holdout: str | None = None) -> bytes:
    return json.dumps(
        {
            "bl_id": "BL-fixture",
            "variant_name": "v",
            "code_commit": _COMMIT,
            "parameters": {},
            "sample_window": {
                "qualification_start": "2020-01-01",
                "qualification_end": "2021-01-01",
            },
            "pre_registered_thresholds": {},
            "extra": {"dataset_pin_sha256": _DATA, "test_kind": kind, "holdout_sha256": holdout},
        }
    ).encode()


def test_registry_wal_counts_kind_in_isolation_and_serializes_null(tmp_path: Path) -> None:
    p = tmp_path / "registry.db"
    registry = ResearchArtifactRegistry(p)
    assert registry.list_trials("alpha") is None and not p.exists()
    registry.register_hypothesis("h", "pre-registered hypothesis")
    alpha = registry.register_prereg(
        "h", _manifest("alpha"), dataset_pin_sha256=_DATA, git_commit=_COMMIT, test_kind="alpha"
    )
    veto = registry.register_prereg(
        "h", _manifest("veto"), dataset_pin_sha256=_DATA, git_commit=_COMMIT, test_kind="veto"
    )
    assert registry.list_trials("veto") == ()

    def record(i: int) -> int:
        return registry.record_trial(
            f"a-{i}",
            hypothesis_id="h",
            prereg_sha256=alpha,
            dataset_pin_sha256=_DATA,
            git_commit=_COMMIT,
            test_kind="alpha",
            metrics={"measured": 0, "sharpe": None, "n_trades": 0},
            verdict="UNMEASURED",
        ).n_trials_cumulative

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sorted(pool.map(record, range(8))) == list(range(1, 9))
    v = registry.record_trial(
        "v1",
        hypothesis_id="h",
        prereg_sha256=veto,
        dataset_pin_sha256=_DATA,
        git_commit=_COMMIT,
        test_kind="veto",
        metrics={"measured": 1, "false_positive": 0.0},
        verdict="REJECTED",
    )
    assert v.n_trials_cumulative == 1
    alpha_rows = ResearchArtifactRegistry(p).list_trials("alpha", hypothesis_id="h", limit=2)
    assert alpha_rows and [row.n_trials_cumulative for row in alpha_rows] == [8, 7]
    assert all(row.test_kind == "alpha" and row.prereg_sha256 == alpha for row in alpha_rows)
    assert json.loads(alpha_rows[0].metrics_json) == {"measured": 0, "sharpe": None, "n_trades": 0}
    with sqlite3.connect(p) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        for table in ("hypotheses", "preregs", "trials"):
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                conn.execute(f"DELETE FROM {table}")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            conn.execute("INSERT OR REPLACE INTO hypotheses SELECT * FROM hypotheses")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            conn.execute("UPDATE trials SET verdict='APPROVED'")
    with pytest.raises(RegistryError, match="without observations"):
        registry.record_trial(
            "broken",
            hypothesis_id="h",
            prereg_sha256=alpha,
            dataset_pin_sha256=_DATA,
            git_commit=_COMMIT,
            test_kind="alpha",
            metrics={"measured": 0, "sharpe": 0.0},
            verdict="BROKEN",
        )
    with pytest.raises(RegistryError, match="does not match"):
        registry.record_trial(
            "cross",
            hypothesis_id="h",
            prereg_sha256=veto,
            dataset_pin_sha256=_DATA,
            git_commit=_COMMIT,
            test_kind="alpha",
            metrics={},
            verdict="BROKEN",
        )


def test_prereg_tree_check_and_exact_one_use_holdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg = ResearchArtifactRegistry(tmp_path / "registry.db")
    reg.register_hypothesis("h", "frozen")
    path = tmp_path / "prereg.json"
    digest = sha256(_HOLDOUT).hexdigest()
    path.write_bytes(_manifest("veto", digest))
    verified = []
    monkeypatch.setattr(
        prereg, "verify_prereg_commit", lambda commit, repo: verified.append((commit, repo))
    )
    with pytest.raises(prereg.PreregError, match="frozen manifest"):
        prereg.register_verified_prereg(
            reg,
            path,
            hypothesis_id="h",
            dataset_pin_sha256=_DATA,
            test_kind="alpha",
            holdout_sha256=digest,
            repo_root=tmp_path,
        )
    assert verified == []
    pin = prereg.register_verified_prereg(
        reg,
        path,
        hypothesis_id="h",
        dataset_pin_sha256=_DATA,
        test_kind="veto",
        holdout_sha256=digest,
        repo_root=tmp_path,
    )
    assert verified == [(_COMMIT, tmp_path)] and pin == sha256(path.read_bytes()).hexdigest()
    base = {
        "hypothesis_id": "h",
        "prereg_sha256": pin,
        "dataset_pin_sha256": _DATA,
        "git_commit": _COMMIT,
        "test_kind": "veto",
        "metrics": {"measured": 0, "precision": None},
        "verdict": "UNMEASURED",
    }
    with pytest.raises(RegistryError, match="sealed holdout"):
        reg.record_trial("t", **base, holdout=_HOLDOUT)
    with pytest.raises(RegistryError, match="do not match"):
        reg.seal_holdout(pin, b"different")
    assert reg.seal_holdout(pin, _HOLDOUT) == digest
    with pytest.raises(RegistryError, match="sealed holdout"):
        reg.record_trial("t", **base, holdout=b"different")
    assert reg.record_trial("t", **base, holdout=_HOLDOUT).n_trials_cumulative == 1
    with pytest.raises(RegistryError, match="cannot be rerun"):
        reg.record_trial("t-2", **base, holdout=_HOLDOUT)
    with (
        sqlite3.connect(reg.path) as conn,
        pytest.raises(sqlite3.IntegrityError, match="immutable"),
    ):
        conn.execute("DELETE FROM holdout_seals")


def test_historical_rows_copy_exactly_and_do_not_create_trials(tmp_path: Path) -> None:
    source = tmp_path / "backup.db"
    with sqlite3.connect(source) as old:
        old.execute("CREATE TABLE experiments(id, parent_id, data, created_at)")
        old.execute(
            "INSERT INTO experiments VALUES (?, ?, ?, ?)",
            ("original", None, '{ "tags": {} }', "2024-11-20"),
        )
    before = source.read_bytes()
    reg = ResearchArtifactRegistry(tmp_path / "registry.db")
    assert reg.import_legacy(source, "experiments") == 1
    assert reg.import_legacy(source, "experiments") == 0
    assert source.read_bytes() == before
    assert reg.records("experiment")[0].payload_json == '{ "tags": {} }'
    assert reg.list_trials("alpha") == reg.list_trials("veto") == ()
