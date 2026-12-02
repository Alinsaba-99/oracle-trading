"""Causality tests for the G5 crypto dataset (Binance Vision).

Three properties are mechanical here, not stylistic:

(a) no sealed row reaches ``load_discovery_panel`` -- not through a pin that
    points at a holdout file, not through a tampered discovery file, and the
    loader is asserted never to open the sealed path at all;
(b) a funding settlement is invisible before its own timestamp, and
    perturbing the future cannot move the past;
(c) no asset exists before its listing floor -- the point-in-time basket
    excludes it, and a file that contradicts its floor is refused.

The fixtures are synthetic ZIPs served by a fake ``fetch``, so these tests need
no network and no ``data/`` directory: the real sync path is what runs.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from analytics.research.crypto_dataset import (
    FUNDING_SCHEMA,
    HOLDOUT_START,
    KLINE_SCHEMA,
    DatasetError,
    DatasetIntegrityError,
    HoldoutAccessError,
    build_pin,
    build_v2_dataset,
    funding_asof,
    funding_charged,
    funding_url,
    klines_url,
    load_discovery_panel,
    load_pin,
    partition_frame,
    resample_klines,
    sync_dataset,
)

JUNE = date(2025, 6, 1)
JULY = date(2025, 7, 1)
BAR = "BTCUSDT"


def _bars_frame(month: date) -> pl.DataFrame:
    """Six hourly bars inside ``month``, deterministic and positive."""
    start = datetime(month.year, month.month, 1, tzinfo=UTC)
    stamps = [int((start + timedelta(hours=step)).timestamp() * 1000) for step in range(6)]
    return pl.DataFrame(
        {
            "open_time": stamps,
            "open": [100.0 + step for step in range(6)],
            "high": [101.0 + step for step in range(6)],
            "low": [99.0 + step for step in range(6)],
            "close": [100.5 + step for step in range(6)],
            "volume": [10.0] * 6,
            "close_time": [value + 3_599_999 for value in stamps],
            "quote_volume": [1000.0] * 6,
            "count": [5] * 6,
            "taker_buy_volume": [4.0] * 6,
            "taker_buy_quote_volume": [900.0] * 6,
            "ignore": [0] * 6,
        }
    )


def _funding_frame(month: date) -> pl.DataFrame:
    """Three settlements a day at 00/08/16 UTC, the Binance 8h cadence."""
    start = datetime(month.year, month.month, 1, tzinfo=UTC)
    stamps = [int((start + timedelta(hours=8 * step)).timestamp() * 1000) for step in range(3)]
    return pl.DataFrame(
        {
            "calc_time": stamps,
            "funding_interval_hours": [8, 8, 8],
            "last_funding_rate": [0.0001, 0.0002, 0.0003],
        }
    )


def _zip_of(csv_text: str, member: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(member, csv_text)
    return buffer.getvalue()


def _fetch_for(months: dict[str, tuple[date, ...]]) -> Callable[[str], bytes | None]:
    """Fake S3: known symbol-months answer, everything else is a 404."""
    payloads: dict[str, bytes] = {}
    for symbol, wanted in months.items():
        for month in wanted:
            stamp = f"{month.year:04d}-{month.month:02d}"
            payloads[klines_url(symbol, month)] = _zip_of(
                _bars_frame(month).write_csv(), f"{symbol}-1h-{stamp}.csv"
            )
            payloads[funding_url(symbol, month)] = _zip_of(
                _funding_frame(month).write_csv(), f"{symbol}-fundingRate-{stamp}.csv"
            )

    def fetch(url: str) -> bytes | None:
        return payloads.get(url)

    return fetch


@pytest.fixture()
def synced(tmp_path: Path) -> tuple[Path, Path, dict[str, object]]:
    """A real sync+build_pin over two months and three assets, held in tmp_path."""
    root = tmp_path / "crypto_perp_v1"
    months = {"BTCUSDT": (JUNE, JULY), "ETHUSDT": (JUNE,), "ARBUSDT": (JULY,)}
    sync_dataset(
        root=root,
        symbols=tuple(months),
        start=JUNE,
        now=datetime(2025, 8, 15, tzinfo=UTC),
        fetch=_fetch_for(months),
        workers=2,
    )
    pin_path = tmp_path / "crypto-perp-v1.pin.json"
    build_pin(root=root, pin_path=pin_path, generated=datetime(2025, 8, 15, tzinfo=UTC))
    return root, pin_path, load_pin(pin_path=pin_path)


def test_sealed_partition_exists_but_the_loader_never_opens_it(
    synced: tuple[Path, Path, dict[str, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, pin_path, pin = synced
    holdout = pin["holdout"]
    assert isinstance(holdout, dict) and holdout["files"]
    opened: list[str] = []
    original = os.open

    def record(path: str, *args: int, dir_fd: int | None = None) -> int:
        opened.append(str(path))
        return original(path, *args, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", record)
    panel = load_discovery_panel(root=root, pin_path=pin_path)

    assert opened, "the loader must have opened something"
    assert [path for path in opened if "holdout" in path] == []
    assert panel.bars.height
    for frame in (panel.bars, panel.funding):
        last = frame["ts"].max()
        assert isinstance(last, datetime) and last < HOLDOUT_START
    discovery = pin["discovery"]
    assert isinstance(discovery, dict) and panel.discovery_digest == discovery["digest"]


def test_v2_build_pins_missing_months_and_refuses_rebuild(tmp_path: Path) -> None:
    root = tmp_path / "v2"
    pin_path = tmp_path / "v2.pin.json"
    pin = build_v2_dataset(
        root=root,
        pin_path=pin_path,
        symbols=(BAR, "GONEUSDT"),
        start=JUNE,
        now=datetime(2025, 9, 1, tzinfo=UTC),
        fetch=_fetch_for({BAR: (JUNE, JULY)}),
        workers=2,
    )
    assert pin["missing_symbols"] == ["GONEUSDT"]
    gaps = pin["gaps"]
    assert isinstance(gaps, list) and "GONEUSDT:klines:1h:2025-08" in gaps
    panel = load_discovery_panel(root=root, pin_path=pin_path)
    assert panel.dataset == "crypto-perp-v2" and panel.symbols() == (BAR,)
    with pytest.raises(DatasetError, match="requires fresh"):
        build_v2_dataset(root=root, pin_path=pin_path)


def test_discovery_block_of_the_pin_names_no_sealed_file(
    synced: tuple[Path, Path, dict[str, object]],
) -> None:
    _, _, pin = synced
    discovery = pin["discovery"]
    assert isinstance(discovery, dict)
    names = [str(entry["path"]) for entry in discovery["files"]]
    assert names
    assert not [name for name in names if "holdout" in name or "sealed" in name]


def test_pin_naming_a_sealed_file_is_refused_before_any_read(
    synced: tuple[Path, Path, dict[str, object]], tmp_path: Path
) -> None:
    root, pin_path, _ = synced
    payload = json.loads(pin_path.read_text(encoding="utf-8"))
    sealed_entry = dict(payload["holdout"]["files"][0])
    payload["discovery"]["files"] = [*payload["discovery"]["files"], sealed_entry]
    forged = tmp_path / "forged.pin.json"
    forged.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(HoldoutAccessError, match="sealed"):
        load_discovery_panel(root=root, pin_path=forged)


@pytest.mark.parametrize("hardlink", [False, True])
def test_discovery_alias_to_seal_is_refused(
    synced: tuple[Path, Path, dict[str, object]], hardlink: bool
) -> None:
    root, pin_path, _ = synced
    discovery = root / "klines_1h/BTCUSDT.discovery.parquet"
    sealed = root / "klines_1h/BTCUSDT.holdout.parquet"
    assert sealed.exists()
    discovery.unlink()
    if hardlink:
        discovery.hardlink_to(sealed)
    else:
        discovery.symlink_to(sealed)
    with pytest.raises(DatasetIntegrityError):
        load_discovery_panel(root=root, pin_path=pin_path)


def test_pin_with_a_moved_boundary_is_refused(
    synced: tuple[Path, Path, dict[str, object]], tmp_path: Path
) -> None:
    root, pin_path, _ = synced
    payload = json.loads(pin_path.read_text(encoding="utf-8"))
    payload["partition"]["holdout_start"] = "2025-06-01T00:00:00+00:00"
    forged = tmp_path / "moved.pin.json"
    forged.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(DatasetIntegrityError, match="not the pinned"):
        load_discovery_panel(root=root, pin_path=forged)


def test_sealed_row_inside_a_discovery_file_is_refused(
    synced: tuple[Path, Path, dict[str, object]], tmp_path: Path
) -> None:
    root, pin_path, _ = synced
    target = root / "klines_1h" / "BTCUSDT.discovery.parquet"
    frame = pl.read_parquet(target)
    intruder = frame.head(1).with_columns(
        pl.lit(HOLDOUT_START).cast(frame.schema["ts"]).alias("ts")
    )
    pl.concat([frame, intruder], how="vertical").write_parquet(target)
    payload = json.loads(pin_path.read_text(encoding="utf-8"))
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    for entry in payload["discovery"]["files"]:
        if str(entry["path"]) == "klines_1h/BTCUSDT.discovery.parquet":
            entry["sha256"] = digest
    forged = tmp_path / "tampered.pin.json"
    forged.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(HoldoutAccessError, match="sealed rows"):
        load_discovery_panel(root=root, pin_path=forged)


def test_bar_before_the_declared_listing_floor_is_refused(
    synced: tuple[Path, Path, dict[str, object]], tmp_path: Path
) -> None:
    root, pin_path, _ = synced
    payload = json.loads(pin_path.read_text(encoding="utf-8"))
    for record in payload["symbols"]:
        if record["symbol"] == "BTCUSDT":
            record["first_bar_utc"] = "2025-06-01T04:00:00+00:00"
    forged = tmp_path / "late-listing.pin.json"
    forged.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(DatasetIntegrityError, match="before"):
        load_discovery_panel(root=root, pin_path=forged)


def test_point_in_time_basket_starts_at_the_listing_floor(
    synced: tuple[Path, Path, dict[str, object]],
) -> None:
    root, pin_path, _ = synced
    panel = load_discovery_panel(root=root, pin_path=pin_path)

    assert panel.assets_at(datetime(2025, 6, 1, tzinfo=UTC)) == ("BTCUSDT", "ETHUSDT")
    assert "ARBUSDT" not in panel.listings
    assert "ARBUSDT" not in panel.bars["symbol"].unique().to_list()


def test_partition_splits_exactly_on_the_sealed_boundary() -> None:
    stamps = [
        HOLDOUT_START - timedelta(seconds=1),
        HOLDOUT_START,
        HOLDOUT_START + timedelta(hours=8),
    ]
    frame = pl.DataFrame(
        {"ts": stamps, "symbol": "BTCUSDT", "rate": 0.0, "interval_hours": 8}, schema=FUNDING_SCHEMA
    )
    visible, sealed = partition_frame(frame, label="fixture")

    assert visible.height == 1
    assert sealed.height == 2
    last = visible["ts"].max()
    assert isinstance(last, datetime) and last < HOLDOUT_START
    assert sealed["ts"].min() == HOLDOUT_START


def _two_settlements() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "ts": [datetime(2025, 6, 1, 0, tzinfo=UTC), datetime(2025, 6, 1, 8, tzinfo=UTC)],
            "symbol": ["BTCUSDT", "BTCUSDT"],
            "rate": [0.0001, 0.0003],
            "interval_hours": [8, 8],
        },
        schema=FUNDING_SCHEMA,
    )


def test_funding_settlement_is_invisible_before_its_timestamp() -> None:
    frame = _two_settlements()
    first = frame["ts"][0]
    second = frame["ts"][1]

    assert funding_asof(frame, moment=first - timedelta(microseconds=1)).height == 0
    assert funding_asof(frame, moment=first).height == 1
    assert funding_asof(frame, moment=second - timedelta(minutes=1)).height == 1
    assert funding_asof(frame, moment=second).height == 2

    charged = funding_charged(frame, after=first, upto=second)
    assert charged.height == 1
    assert charged["rate"].to_list() == [0.0003]
    assert funding_charged(frame, after=first, upto=first).height == 0


def test_perturbing_the_future_leaves_the_past_bit_identical() -> None:
    frame = _two_settlements()
    first = frame["ts"][0]
    future = frame.with_columns(
        pl.when(pl.col("ts") == first).then(pl.col("rate")).otherwise(pl.lit(-0.5)).alias("rate")
    )

    assert not funding_asof(frame, moment=first).equals(funding_asof(future, moment=frame["ts"][1]))
    assert funding_asof(frame, moment=first).equals(funding_asof(future, moment=first))
    assert funding_asof(frame, moment=first).row(0) == (first, "BTCUSDT", 0.0001, 8)


def _hourly(count: int) -> pl.DataFrame:
    start = datetime(2025, 6, 1, tzinfo=UTC)
    return pl.DataFrame(
        {
            "ts": [start + timedelta(hours=step) for step in range(count)],
            "symbol": ["BTCUSDT"] * count,
            "open": [100.0 + step for step in range(count)],
            "high": [101.0 + step for step in range(count)],
            "low": [99.0 + step for step in range(count)],
            "close": [100.5 + step for step in range(count)],
            "volume": [1.0] * count,
            "quote_volume": [10.0] * count,
            "trades": [2.0] * count,
            "taker_buy_volume": [0.5] * count,
        },
        schema=KLINE_SCHEMA,
    )


def test_resample_drops_the_partial_bucket() -> None:
    bars = _hourly(9)
    four = resample_klines(bars, hours=4)

    assert four.height == 2
    assert four["ts"].to_list() == [bars["ts"][0], bars["ts"][4]]
    last, source_last = four["ts"].max(), bars["ts"].max()
    assert isinstance(last, datetime) and isinstance(source_last, datetime) and last < source_last


def test_resample_cannot_see_the_future_of_its_own_bucket() -> None:
    bars = _hourly(8)
    closes = bars["close"].to_list()
    shocked_closes = [value * 3.0 if step >= 4 else value for step, value in enumerate(closes)]
    shocked = bars.with_columns(pl.Series("close", shocked_closes, dtype=pl.Float64))

    clean = resample_klines(bars, hours=4)
    dirty = resample_klines(shocked, hours=4)

    assert clean.row(0) == dirty.row(0)
    assert clean.row(1) != dirty.row(1)
