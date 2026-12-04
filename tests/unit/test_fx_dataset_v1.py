"""Synthetic contract fixtures; no real lake, registry, or sealed series access."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from polars.testing import assert_frame_equal
from pydantic import ValidationError

from analytics.qualification import prop_cli
from analytics.qualification.prop_profiles import ChallengeStep, load_prop_profile
from analytics.research import fx_dataset_v1 as fx

_H = timedelta(hours=1)
_D = datetime(2023, 12, 18, tzinfo=UTC)  # Monday
_SAT = _D + timedelta(days=5)
_PROFILES = Path(__file__).resolve().parents[2] / "config/qualification/prop_profiles"


@dataclass(frozen=True, slots=True)
class _Paths:
    lake: Path
    root: Path
    pin: Path
    holdout_pin: Path

    def build(self) -> fx.FxIngest:
        return fx.build_fx_dataset(
            lake_root=self.lake,
            root=self.root,
            pin_path=self.pin,
            holdout_pin_path=self.holdout_pin,
            generated=_D,
        )

    def load(self, **kwargs: Any) -> fx.FxDiscovery:
        return fx.load_fx_discovery(root=self.root, pin_path=self.pin, **kwargs)

    def discovery(self, symbol: str) -> Path:
        return self.root / "klines_1h" / f"{symbol}.discovery.parquet"

    def holdout(self, symbol: str) -> Path:
        return self.root / "holdout/klines_1h" / f"{symbol}.holdout.parquet"


@pytest.fixture
def lake(tmp_path: Path) -> _Paths:
    paths = _Paths(
        tmp_path / "lake",
        tmp_path / "fx",
        tmp_path / "fx.pin.json",
        tmp_path / "fx-holdout.pin.json",
    )
    (paths.lake / "metadata").mkdir(parents=True)
    (paths.lake / "curated").mkdir()
    coverage: dict[str, object] = {}
    lineage = {}
    for symbol in fx.SYMBOLS:
        # Unsorted, an exact repeat, an extreme but valid 1h candle, and two
        # different weekend rows of which only the flat zero-volume resample drops.
        observed = [
            (_D + 3 * _H, 3.0, 20.0, 2.0, 18.0, 1.0, "resample:1m"),
            (_D + 2 * _H, 2.0, 4.0, 1.0, 3.0, 1.0, "resample:1m"),
            (_D + 1 * _H, 1.0, 1.0, 1.0, 1.0, 0.0, "resample:1m"),
            (_D + 2 * _H, 2.0, 4.0, 1.0, 3.0, 1.0, "resample:1m"),
            (_D + 4 * _H, 99.0, 100.0, 98.0, 99.0, 1.0, "dukascopy"),
            (_SAT, 1.0, 1.0, 1.0, 1.0, 0.0, "resample:1m"),
            (_SAT + _H, 1.0, 1.0, 1.0, 1.0, 1.0, "resample:1m"),
            (_SAT + 2 * _H, 1.0, 1.0, 1.0, 1.0, 0.0, "dukascopy"),
            (fx.HOLDOUT_START - _H, 1.0, 1.0, 1.0, 1.0, 1.0, "dukascopy"),
            (fx.HOLDOUT_START, 10.0, 10.0, 10.0, 10.0, 1.0, "dukascopy"),
        ]
        if symbol != "XAGUSD":
            observed += [
                (_D, 1.0, 2.0, 1.0, 1.0, 1.0, "resample:1m"),
                (fx.DISCOVERY_START - _H, 1.0, 1.0, 1.0, 1.0, 1.0, "dukascopy"),
                (fx.HOLDOUT_END, 10.0, 10.0, 10.0, 10.0, 1.0, "dukascopy"),
                (fx.HOLDOUT_END + _H, 10.0, 10.0, 10.0, 10.0, 1.0, "dukascopy"),
            ]
        frame = pl.DataFrame(
            observed,
            schema=["timestamp", "open", "high", "low", "close", "volume", "source"],
            orient="row",
        ).with_columns(pl.lit(symbol).alias("symbol"), pl.lit("").alias("timeframe"))
        frame = frame.with_columns(
            pl.col("timestamp").dt.convert_time_zone("America/New_York")
            if symbol == "USDJPY"
            else pl.col("timestamp").dt.replace_time_zone(None)
        )
        frame.write_parquet(paths.lake / "curated" / f"{symbol}_1h.parquet")
        coverage[f"{symbol}|1h"] = {
            "earliest": min(row[0] for row in observed).isoformat(),
            "latest": max(row[0] for row in observed).isoformat(),
            "rows": len(observed),
            "sources": ["resample:1m", "dukascopy"],
        }
        coverage[f"{symbol}|1m"] = {"sources": ["dukascopy"]}
        coverage[f"{symbol}|1d"] = {"sources": ["yahoo"]}  # Must not enter the ETL.
        lineage[f"normalized/symbol={symbol}/tf=1m/year=2023/month=12.parquet"] = ["dukascopy"]
    (paths.lake / "metadata/coverage.json").write_text(json.dumps(coverage), encoding="utf-8")
    (paths.lake / "metadata/lineage.json").write_text(json.dumps(lineage), encoding="utf-8")
    return paths


@pytest.fixture
def sealed(lake: _Paths) -> _Paths:
    lake.build()
    return lake


def _json(path: Path) -> dict[str, Any]:
    value: dict[str, Any] = json.loads(path.read_bytes())
    return value


def _entries_sha(entries: object) -> str:
    return sha256(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _repin(path: Path, pin: dict[str, Any]) -> None:
    part = pin["discovery"]
    part["digest"] = _entries_sha(part["files"])
    path.write_text(json.dumps(pin), encoding="utf-8")


def test_etl_separates_and_seals_without_inventing_rows(lake: _Paths) -> None:
    audit = lake.build()
    discovery = _json(lake.pin)
    holdout = _json(lake.holdout_pin)
    assert "holdout" not in discovery and "holdout_end" not in discovery
    assert "discovery" not in holdout
    assert holdout["discovery_pin_sha256"] == sha256(lake.pin.read_bytes()).hexdigest()
    for section, pin, digest in [
        ("discovery", discovery, audit.discovery_digest),
        ("holdout", holdout, audit.holdout_digest),
    ]:
        files = pin[section]["files"]
        assert len(files) == len(fx.SYMBOLS) == 13
        assert pin[section]["digest"] == _entries_sha(files) == digest
        for file in files:
            assert sha256((lake.root / file["path"]).read_bytes()).hexdigest() == file["sha256"]
    for item in audit.symbols:
        assert item.discovery.duplicate_rows_removed == 1
        assert item.discovery.weekend_artifacts_removed == 1
        assert item.holdout.duplicate_rows_removed == item.holdout.weekend_artifacts_removed == 0
        assert item.discovery.anomalous_gaps and all(
            gap.missing_working_hours > 72 for gap in item.discovery.anomalous_gaps
        )
        assert item.holdout.file.start_utc == fx.HOLDOUT_START
        assert item.holdout.file.end_utc == (
            fx.HOLDOUT_START if item.symbol == "XAGUSD" else fx.HOLDOUT_END
        )
        assert item.trimmed_before_start == item.trimmed_after_end == (item.symbol != "XAGUSD")
        pane = pl.read_parquet(lake.discovery(item.symbol))
        assert pane["ts"].dtype == pl.Datetime("us", "UTC") and pane["ts"].is_sorted()
        last = datetime.fromisoformat(str(pane["ts"].max()))
        assert last == fx.HOLDOUT_START - _H
        assert pane.filter(pl.col("ts") == _D + 3 * _H)["high"].item() == 20.0
        assert pane.filter(pl.col("ts").is_between(_SAT, _SAT + 2 * _H)).height == 2
    with pytest.raises(fx.FxDatasetError, match="fresh"):
        lake.build()


@pytest.mark.parametrize("metadata", ["coverage.json", "lineage.json"])
def test_lake_rejects_mixed_provenance(lake: _Paths, metadata: str) -> None:
    path = lake.lake / "metadata" / metadata
    content = _json(path)
    if metadata == "coverage.json":
        content["EURUSD|1h"]["sources"].append("yahoo")
    else:
        content["normalized/symbol=EURUSD/tf=1m/year=2023/month=12.parquet"].append("yahoo")
    path.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(fx.FxDatasetError, match="mixed"):
        lake.build()
    assert not any(path.exists() for path in (lake.root, lake.pin, lake.holdout_pin))


def test_conflicting_duplicate_aborts_before_publish(lake: _Paths) -> None:
    path = lake.lake / "curated/EURUSD_1h.parquet"
    frame = pl.read_parquet(path).with_columns(
        pl.when(pl.int_range(pl.len()) == 1).then(3.5).otherwise(pl.col("close")).alias("close")
    )
    frame.write_parquet(path)
    with pytest.raises(fx.FxDatasetError, match="conflicting bars"):
        lake.build()
    assert not any(path.exists() for path in (lake.root, lake.pin, lake.holdout_pin))


def _forbid_decode(*_args: object, **_kwargs: object) -> pl.DataFrame:
    pytest.fail("attempted parquet decode before verification")


def test_all_discovery_shards_hashed_before_any_decode(
    sealed: _Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Corrupt the alphabetically last shard, outside the requested subset.
    with sealed.discovery("XAUUSD").open("ab") as handle:
        handle.write(b"corruption")
    monkeypatch.setattr(pl, "read_parquet", _forbid_decode)
    with pytest.raises(fx.FxDatasetError, match=r"SHA-256 mismatch.*XAUUSD"):
        sealed.load(symbols=("EURUSD",))


def test_pin_hash_and_aggregate_validated(sealed: _Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    reads = []
    original = fx._read_regular

    def only_pin(path: Path) -> bytes:
        assert path == sealed.pin
        reads.append(path)
        return original(path)

    monkeypatch.setattr(fx, "_read_regular", only_pin)
    with pytest.raises(fx.FxDatasetError, match="pin SHA-256 mismatch"):
        sealed.load(expected_pin_sha256="0" * 64)
    pin = _json(sealed.pin)
    pin["discovery"]["files"][0]["sha256"] = "0" * 64
    sealed.pin.write_text(json.dumps(pin), encoding="utf-8")
    with pytest.raises(fx.FxDatasetError, match="aggregate digest mismatch"):
        sealed.load()
    assert len(reads) == 2


def test_loader_never_opens_holdout_and_fails_before_sealed_path_io(
    sealed: _Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = os.open
    opened = []

    def observe(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        name = os.fsdecode(path)
        opened.append(name)
        assert "holdout" not in name.casefold()
        return original(path, flags, mode, dir_fd=dir_fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", observe)
        panel = sealed.load()
        assert panel.sealed_rows_seen == panel.holdout_files_opened == 0
        last = panel.bars["ts"].max()
        assert isinstance(last, datetime) and last < fx.HOLDOUT_START
        assert sum(name.endswith(".parquet") for name in opened) == 13
        with pytest.raises(fx.FxHoldoutAccessError):
            fx.load_fx_discovery(root=sealed.root, pin_path=sealed.holdout_pin)
        with pytest.raises(fx.FxHoldoutAccessError):
            fx.load_fx_discovery(root=sealed.root / "holdout", pin_path=sealed.pin)
        with pytest.raises(fx.FxHoldoutAccessError, match="as_of"):
            sealed.load(as_of=fx.HOLDOUT_START)
        pin = _json(sealed.pin)
        pin["discovery"]["files"][0]["path"] = "holdout/klines_1h/EURUSD.holdout.parquet"
        _repin(sealed.pin, pin)
        with pytest.raises(fx.FxHoldoutAccessError, match="sealed directory"):
            sealed.load()


@pytest.mark.parametrize("link_type", ["file", "dir", "hard"])
def test_discovery_paths_refuse_aliases_to_sealed_files(
    sealed: _Paths, link_type: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = sealed.discovery("AUDJPY")
    if link_type == "dir":
        path.parent.rename(sealed.root / "legit")
        path.parent.symlink_to(sealed.root / "holdout/klines_1h", target_is_directory=True)
    else:
        path.unlink()
        if link_type == "file":
            path.symlink_to(sealed.holdout("AUDJPY"))
        else:
            os.link(sealed.holdout("AUDJPY"), path)
    monkeypatch.setattr(pl, "read_parquet", _forbid_decode)
    with pytest.raises(fx.FxDatasetError, match=r"single-linked file|cannot safely read"):
        sealed.load()


def test_timestamp_guard_rejects_rehashed_sealed_row_before_price_decode(
    sealed: _Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = sealed.discovery("AUDJPY")
    pl.read_parquet(path).with_columns(
        pl.when(pl.col("ts") == fx.HOLDOUT_START - _H)
        .then(fx.HOLDOUT_START)
        .otherwise(pl.col("ts"))
        .alias("ts")
    ).write_parquet(path)
    pin = _json(sealed.pin)
    pin["discovery"]["files"][0]["sha256"] = sha256(path.read_bytes()).hexdigest()
    _repin(sealed.pin, pin)
    original = pl.read_parquet

    def timestamps_only(*args: Any, **kwargs: Any) -> pl.DataFrame:
        assert kwargs["columns"] == ["ts"]
        return original(*args, **kwargs)

    monkeypatch.setattr(pl, "read_parquet", timestamps_only)
    with pytest.raises(fx.FxHoldoutAccessError, match="sealed timestamp"):
        sealed.load(symbols=("USDJPY",))


@pytest.mark.parametrize(
    ("timeframe", "hours", "count", "high", "close"),
    [("1h", 1, 1, 2.0, 1.0), ("4h", 4, 4, 20.0, 18.0), ("1d", 24, 5, 100.0, 99.0)],
)
def test_resample_only_releases_closed_utc_windows(
    sealed: _Paths, timeframe: fx.Timeframe, hours: int, count: int, high: float, close: float
) -> None:
    edge = _D + hours * _H
    options = {"symbols": ("EURUSD",), "timeframe": timeframe}
    early = sealed.load(**options, as_of=edge - timedelta(microseconds=1))
    assert early.bars.is_empty()
    at_edge = sealed.load(**options, as_of=edge)
    assert at_edge.bars.select(
        "ts", "bucket_start", "source_hours", "open", "high", "low", "close", "volume"
    ).row(0) == (edge, _D, count, 1.0, high, 1.0, close, float(count if count == 1 else count - 1))
    full = sealed.load(**options)
    assert_frame_equal(full.bars.filter(pl.col("ts") <= edge), at_edge.bars)
    assert datetime.fromisoformat(str(full.bars["ts"].max())) < fx.HOLDOUT_START


def test_listing_and_activity_are_distinct_sparse_observations(sealed: _Paths) -> None:
    early = sealed.load(symbols=("XAGUSD", "EURUSD"), as_of=_D)
    assert early.listed_at(_D) == ()  # No close has yet made a first bar available.
    assert early.bars.is_empty()
    panel = sealed.load(symbols=("XAGUSD", "EURUSD"))
    assert panel.listed_at(_D - _H) == ()
    assert panel.listed_at(_D) == ()
    assert panel.listed_at(_D + _H) == ("EURUSD",)
    assert panel.listed_at(_D + 2 * _H) == ("EURUSD", "XAGUSD")
    assert panel.active_at(_D + _H) == ("EURUSD",)
    assert panel.active_at(_D + 2 * _H) == ()  # Both bars observed at zero volume.
    assert panel.active_at(_D + 3 * _H) == ("EURUSD", "XAGUSD")
    assert panel.active_at(_D + 6 * _H) == ()  # No forward fill.
    assert panel.bars["listed"].all()


@pytest.mark.parametrize(
    ("profile_id", "size", "fee", "ftmo"),
    [
        ("the5ers_high_stakes_5k", 5_000, 39, False),
        ("the5ers_high_stakes_25k", 25_000, 165, False),
        ("the5ers_high_stakes_100k", 100_000, 495, False),
        ("ftmo_2step_swing_10k", 10_000, 170, True),
        ("ftmo_2step_swing_100k", 100_000, 590, True),
    ],
)
def test_validate_fx_prop_baselines(profile_id: str, size: int, fee: int, ftmo: bool) -> None:
    profile = load_prop_profile(_PROFILES / f"{profile_id}.json")
    assert (profile.profile_id, profile.account_size_usd, profile.challenge_fee_usd) == (
        profile_id,
        size,
        fee,
    )
    assert "verify the signed rules" in profile.terms_note
    assert profile.payout_split == 0.8 and profile.min_order_notional_usd == 0
    assert (
        profile.funded.daily_dd_limit,
        profile.funded.max_dd_limit,
        profile.funded.max_dd_mode,
    ) == (0.05, 0.1, "static")
    assert tuple(step.profit_target for step in profile.steps) == ((0.10 if ftmo else 0.08), 0.05)
    for step in profile.steps:
        assert (step.daily_dd_limit, step.max_dd_limit, step.max_dd_mode) == (0.05, 0.1, "static")
        assert step.consistency_best_day_cap is None
        assert step.qualifying_min_notional_pct == step.qualifying_min_abs_pnl_on_notional == 0
        assert step.qualifying_days_required == (4 if ftmo else 3)
        assert step.qualifying_day_basis == ("trade_opened" if ftmo else "profitable_day")
        assert step.qualifying_min_daily_return_pct == (None if ftmo else 0.005)
    if ftmo:
        assert profile.allow_overnight_holding and profile.allow_weekend_holding
    else:
        assert profile.fee_refunded_on_first_payout and profile.min_payout_usd == 150
        assert profile.allow_overnight_holding is profile.allow_weekend_holding is None


def test_fx_metadata_does_not_change_frozen_hyro_cohort() -> None:
    profiles = prop_cli._profiles()  # Config validation only; no replay.
    assert len(profiles) == 5
    for profile in profiles:
        assert profile.profile_id.startswith("hyrotrader_")
        assert profile.model_dump(mode="json") == _json(_PROFILES / f"{profile.profile_id}.json")
    source_profiles = {name for name in prop_cli._source_hashes() if name.endswith(".json")}
    assert all(
        str((_PROFILES / f"{profile.profile_id}.json").relative_to(prop_cli._ROOT))
        in source_profiles
        for profile in profiles
    )
    assert not any("the5ers" in name or "ftmo" in name for name in source_profiles)


def test_profitable_day_requires_a_threshold() -> None:
    data = load_prop_profile(_PROFILES / "the5ers_high_stakes_5k.json").steps[0].model_dump()
    del data["qualifying_min_daily_return_pct"]
    with pytest.raises(ValidationError, match="profitable-day rules require"):
        ChallengeStep.model_validate(data)
