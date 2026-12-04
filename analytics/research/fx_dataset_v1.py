"""Local Dukascopy 1h ETL and a separate, fail-closed FX DISCOVERY loader.

Parquet ``ts`` is the hourly *open* in UTC. The loader instead labels ``ts``
with the close (availability), and keeps the bucket's left edge in ``bucket_start``.
Only the builder handles Holdout rows for partitioning, cleanup and sealing.
There is no Holdout loader, network client, fill, or price-based outlier policy.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Final, Literal, cast
from zoneinfo import ZoneInfo

import polars as pl
from pydantic import BaseModel, ConfigDict, Field, ValidationError

DATASET: Final = "fx-gold-v1"
LAKE_ROOT: Final = Path("data/lake")
DATA_ROOT: Final = Path("data/fx_gold_v1")
PIN_PATH: Final = Path("docs/research/pins/fx-gold-v1.pin.json")
HOLDOUT_PIN_PATH: Final = Path("docs/research/pins/fx-gold-v1-holdout.pin.json")
DISCOVERY_START: Final = datetime(2004, 1, 1, tzinfo=UTC)
HOLDOUT_START: Final = datetime(2024, 1, 1, tzinfo=UTC)
HOLDOUT_END: Final = datetime(2026, 8, 31, 23, tzinfo=UTC)
SYMBOLS: Final = (
    "EURUSD",
    "GBPUSD",
    "USDJPY",
    "AUDUSD",
    "USDCAD",
    "USDCHF",
    "NZDUSD",
    "EURJPY",
    "GBPJPY",
    "EURGBP",
    "AUDJPY",
    "XAUUSD",
    "XAGUSD",
)

_HOUR: Final = timedelta(hours=1)
_NY: Final = "America/New_York"
_RESAMPLE: Final = "resample:1m"
_SOURCES: Final = frozenset({"dukascopy", _RESAMPLE})
_OHLCV: Final = ("open", "high", "low", "close", "volume")
_UTC_TS: Final = pl.Datetime("us", "UTC")
_SCHEMA: Final = pl.Schema(
    [("ts", _UTC_TS), ("symbol", pl.String()), *((col, pl.Float64()) for col in _OHLCV)]
)
_HOURS: Final = {"1h": 1, "4h": 4, "1d": 24}

Timeframe = Literal["1h", "4h", "1d"]
_Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class FxDatasetError(RuntimeError):
    """Invalid lake, partition, pin, or discovery request."""


class FxHoldoutAccessError(FxDatasetError):
    """A DISCOVERY input names a sealed path or crosses the cutoff."""


class _StrictPin(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class _File(_StrictPin):
    path: str
    rows: int = Field(gt=0)
    sha256: _Sha256
    start_utc: datetime
    end_utc: datetime


class _Partition(_StrictPin):
    files: tuple[_File, ...]
    digest: _Sha256


class _DiscoveryPin(_StrictPin):
    dataset: Literal["fx-gold-v1"]
    source: Literal["dukascopy"]
    interval: Literal["1h"]
    created_utc: datetime
    discovery_start: datetime
    holdout_start: datetime
    discovery: _Partition


class _HoldoutPin(_StrictPin):
    dataset: Literal["fx-gold-v1"]
    interval: Literal["1h"]
    created_utc: datetime
    holdout_start: datetime
    holdout_end: datetime
    discovery_pin_sha256: _Sha256
    holdout: _Partition


@dataclass(frozen=True, slots=True)
class Coverage:
    earliest: datetime
    latest: datetime
    rows: int
    sources: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Gap:
    previous_utc: datetime
    next_utc: datetime
    missing_working_hours: int


@dataclass(frozen=True, slots=True)
class PartitionAudit:
    file: _File
    duplicate_rows_removed: int
    weekend_artifacts_removed: int
    anomalous_gaps: tuple[Gap, ...]


@dataclass(frozen=True, slots=True)
class SymbolAudit:
    symbol: str
    coverage: Coverage
    input_sha256: str
    trimmed_before_start: int
    trimmed_after_end: int
    discovery: PartitionAudit
    holdout: PartitionAudit


@dataclass(frozen=True, slots=True)
class FxIngest:
    symbols: tuple[SymbolAudit, ...]
    discovery_digest: str
    holdout_digest: str
    discovery_pin_sha256: str
    holdout_pin_sha256: str


@dataclass(frozen=True, slots=True)
class FxDiscovery:
    """Sparse, close-labelled observations; gaps and pre-listing rows are not filled."""

    bars: pl.DataFrame
    listings: Mapping[str, datetime]
    timeframe: Timeframe
    discovery_digest: str
    discovery_pin_sha256: str
    sealed_rows_seen: Literal[0] = field(default=0, init=False)
    holdout_files_opened: Literal[0] = field(default=0, init=False)

    def listed_at(self, moment: datetime) -> tuple[str, ...]:
        """Coverage proxy: first observed DISCOVERY 1h close, not a venue listing date."""
        bound = _aware_utc(moment)
        return tuple(symbol for symbol, first in self.listings.items() if first <= bound)

    def active_at(self, moment: datetime) -> tuple[str, ...]:
        """Positive volume in the bucket closing at ``moment``; not a fill guarantee."""
        bound = _aware_utc(moment)
        return tuple(
            self.bars.filter((pl.col("ts") == bound) & pl.col("active"))["symbol"].sort().to_list()
        )


def _aware_utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("expected a timezone-aware timestamp")
    return value.astimezone(UTC)


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _digest(files: Sequence[_File]) -> str:
    entries = [entry.model_dump(mode="json") for entry in files]
    return _sha(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode())


def _relative(symbol: str, *, sealed: bool) -> str:
    if sealed:
        return f"holdout/klines_1h/{symbol}.holdout.parquet"
    return f"klines_1h/{symbol}.discovery.parquet"


def _read_regular(path: Path) -> bytes:
    """Read a single-linked regular file; never follow symlinks (even in parents)."""
    parts = path.absolute().parts[1:]
    if not parts or ".." in parts:
        raise FxDatasetError(f"non-canonical path: {path}")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open("/", flags)
    try:
        for component in parts[:-1]:
            child = os.open(component, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        name = parts[-1]
        before = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise FxDatasetError(f"not a regular, single-linked file: {path}")
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
            ):
                raise FxDatasetError(f"file changed while opening: {path}")
            return handle.read()
    except OSError as exc:
        raise FxDatasetError(f"cannot safely read {path}: {exc}") from exc
    finally:
        os.close(directory)


def _reject_sealed_path(path: Path) -> None:
    if any(part.casefold() in {"holdout", "sealed_holdout"} for part in path.absolute().parts):
        raise FxHoldoutAccessError(f"sealed directory is not a DISCOVERY input: {path}")
    if "holdout" in path.name.casefold() or "sealed" in path.name.casefold():
        raise FxHoldoutAccessError(f"sealed path is not a DISCOVERY input: {path}")


def _read_discovery_pin(path: Path) -> tuple[_DiscoveryPin, str]:
    _reject_sealed_path(path)
    if not path.name.endswith(".pin.json"):
        raise FxDatasetError("DISCOVERY requires a .pin.json file")
    payload = _read_regular(path)
    try:
        pin = _DiscoveryPin.model_validate_json(payload)
    except ValidationError as exc:
        # Don't relay untrusted pin inputs (including arbitrary file contents).
        raise FxDatasetError("invalid DISCOVERY pin schema") from exc
    if pin.discovery_start != DISCOVERY_START or pin.holdout_start != HOLDOUT_START:
        raise FxHoldoutAccessError("DISCOVERY pin changed an immutable cutoff")
    expected = tuple(_relative(symbol, sealed=False) for symbol in sorted(SYMBOLS))
    for entry in pin.discovery.files:
        _reject_sealed_path(Path(entry.path))
        if entry.end_utc.utcoffset() is not None and entry.end_utc >= HOLDOUT_START:
            raise FxHoldoutAccessError(f"pin crosses the DISCOVERY cutoff: {entry.path}")
        if (
            entry.start_utc.utcoffset() != timedelta(0)
            or entry.end_utc.utcoffset() != timedelta(0)
            or not DISCOVERY_START <= entry.start_utc <= entry.end_utc < HOLDOUT_START
        ):
            raise FxDatasetError(f"invalid UTC extent in DISCOVERY pin: {entry.path}")
    if tuple(entry.path for entry in pin.discovery.files) != expected:
        raise FxDatasetError("pin must list exactly the canonical DISCOVERY shards, in path order")
    if _digest(pin.discovery.files) != pin.discovery.digest:
        raise FxDatasetError("DISCOVERY aggregate digest mismatch")
    return pin, _sha(payload)


def _validate_hours(ts: pl.Series, *, label: str) -> None:
    if ts.dtype != _UTC_TS or ts.null_count() or not (ts == ts.dt.truncate("1h")).all():
        raise FxDatasetError(f"{label}: expected non-null, hour-aligned UTC timestamps")


def _bounds(ts: pl.Series) -> tuple[datetime, datetime]:
    first, last = ts.min(), ts.max()
    if not isinstance(first, datetime) or not isinstance(last, datetime):
        raise FxDatasetError("empty or invalid timestamp series")
    return first, last


def _discovery_timestamps(payload: bytes, entry: _File) -> None:
    ts = pl.read_parquet(io.BytesIO(payload), columns=["ts"]).get_column("ts")
    _validate_hours(ts, label=entry.path)
    first, last = _bounds(ts)
    if last >= HOLDOUT_START:
        raise FxHoldoutAccessError(f"sealed timestamp in DISCOVERY shard: {entry.path}")
    if (
        first < DISCOVERY_START
        or len(ts) != entry.rows
        or (first, last) != (entry.start_utc, entry.end_utc)
        or not ts.is_sorted()
        or ts.n_unique() != len(ts)
    ):
        raise FxDatasetError(f"DISCOVERY timestamps contradict pin: {entry.path}")


def _validate_discovery_ohlcv(frame: pl.DataFrame, *, label: str) -> None:
    valid = pl.all_horizontal(
        pl.col(*_OHLCV).is_finite(),
        pl.col("low") > 0,
        pl.col("low") <= pl.min_horizontal("open", "close"),
        pl.col("high") >= pl.max_horizontal("open", "close"),
        pl.col("volume") >= 0,
    )
    if frame.filter(~valid.fill_null(False)).height:
        raise FxDatasetError(f"{label}: invalid DISCOVERY OHLCV shape or value")


def _closed_bars(bars: pl.DataFrame, *, timeframe: Timeframe, as_of: datetime) -> pl.DataFrame:
    hours = _HOURS[timeframe]
    start = pl.col("ts").dt.truncate(f"{hours}h")
    bars = (
        bars.with_columns(start.alias("bucket_start"))
        .with_columns((pl.col("bucket_start") + pl.duration(hours=hours)).alias("ts"))
        .filter((pl.col("ts") < HOLDOUT_START) & (pl.col("ts") <= as_of))
    )
    if hours == 1:
        bars = bars.with_columns(pl.lit(1, dtype=pl.UInt32).alias("source_hours"))
    else:
        bars = bars.group_by("ts", "symbol", "bucket_start").agg(
            pl.col("open").first(),
            pl.col("high").max(),
            pl.col("low").min(),
            pl.col("close").last(),
            pl.col("volume").sum(),
            pl.len().alias("source_hours"),
        )
    return (
        bars.with_columns(pl.lit(True).alias("listed"), (pl.col("volume") > 0).alias("active"))
        .select(*_SCHEMA.names(), "bucket_start", "source_hours", "listed", "active")
        .sort("ts", "symbol")
    )


def load_fx_discovery(
    *,
    root: Path = DATA_ROOT,
    pin_path: Path = PIN_PATH,
    symbols: Sequence[str] | None = None,
    timeframe: Timeframe = "1h",
    as_of: datetime | None = None,
    expected_pin_sha256: str | None = None,
) -> FxDiscovery:
    """Verify every canonical shard before any parquet decode, even for a subset.

    Paths are allowlisted; directory discovery and Holdout pin reads are forbidden.
    First decode timestamps *only* to reject misplaced rows in a rehashed shard.
    OHLCV is then decoded from the same verified byte snapshots, never from paths.

    4h buckets are UTC-aligned; 1d closes at 00:00 UTC (not NY close). Nonempty
    buckets contain observed hours only (see ``source_hours``), and are unavailable
    until the scheduled close (the returned ``ts``). No bar can be released at or
    after the cutoff. Pass an independently pinned ``expected_pin_sha256`` to
    bind the exact manifest bytes as well as the file digests.
    """
    if timeframe not in _HOURS:
        raise ValueError("timeframe must be 1h, 4h, or 1d")
    bound = HOLDOUT_START if as_of is None else _aware_utc(as_of)
    if as_of is not None and bound >= HOLDOUT_START:
        raise FxHoldoutAccessError("as_of must precede the DISCOVERY cutoff")
    requested = tuple(SYMBOLS if symbols is None else symbols)
    if not requested or len(set(requested)) != len(requested) or set(requested) - set(SYMBOLS):
        raise ValueError("expected a nonempty, unique subset of the canonical FX universe")
    _reject_sealed_path(root / "klines_1h")
    pin, pin_sha = _read_discovery_pin(pin_path)
    if expected_pin_sha256 is not None and pin_sha != expected_pin_sha256:
        raise FxDatasetError("DISCOVERY pin SHA-256 mismatch")
    files = dict(zip(sorted(SYMBOLS), pin.discovery.files, strict=True))
    verified: dict[str, bytes] = {}
    for symbol, entry in files.items():
        payload = _read_regular(root / _relative(symbol, sealed=False))
        if _sha(payload) != entry.sha256:
            raise FxDatasetError(f"DISCOVERY shard SHA-256 mismatch: {entry.path}")
        verified[symbol] = payload
    try:
        for symbol, entry in files.items():
            _discovery_timestamps(verified[symbol], entry)
        frames = []
        listings = {}
        for symbol in sorted(requested):
            frame = pl.read_parquet(io.BytesIO(verified[symbol]))
            if frame.schema != _SCHEMA or not (frame["symbol"] == symbol).fill_null(False).all():
                raise FxDatasetError(f"invalid DISCOVERY schema or symbol: {symbol}")
            _validate_discovery_ohlcv(frame, label=symbol)
            frames.append(frame)
            first_available = files[symbol].start_utc + _HOUR
            if first_available < HOLDOUT_START and first_available <= bound:
                listings[symbol] = first_available
    except pl.exceptions.PolarsError as exc:
        raise FxDatasetError("invalid DISCOVERY parquet") from exc
    return FxDiscovery(
        _closed_bars(pl.concat(frames), timeframe=timeframe, as_of=bound),
        MappingProxyType(listings),
        timeframe,
        pin.discovery.digest,
        pin_sha,
    )


def _object(value: object) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise FxDatasetError("expected a lake metadata JSON object")
    return cast("Mapping[str, object]", value)


def _lake_stamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise FxDatasetError("missing timestamp in lake coverage")
    stamp = datetime.fromisoformat(value)
    # The lake convention for physically naive timestamps is UTC, not host time.
    return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)


def _coverage(raw: Mapping[str, object], symbol: str) -> Coverage:
    entry = _object(raw.get(f"{symbol}|1h"))
    sources = entry.get("sources")
    if (
        not isinstance(sources, list)
        or not sources
        or any(not isinstance(tag, str) or tag not in _SOURCES for tag in sources)
    ):
        raise FxDatasetError(f"{symbol}: unapproved/mixed 1h coverage sources (Dukascopy only)")
    if _RESAMPLE in sources and _object(raw.get(f"{symbol}|1m")).get("sources") != ["dukascopy"]:
        raise FxDatasetError(f"{symbol}: 1m resample ancestry is not exclusively Dukascopy")
    rows = entry.get("rows")
    if type(rows) is not int or rows < 1:
        raise FxDatasetError(f"{symbol}: invalid 1h coverage row count")
    return Coverage(
        _lake_stamp(entry.get("earliest")),
        _lake_stamp(entry.get("latest")),
        rows,
        tuple(sorted(cast("list[str]", sources))),
    )


def _lake_bars(
    payload: bytes, symbol: str, cov: Coverage, lineage: Mapping[str, object]
) -> pl.LazyFrame:
    raw = pl.scan_parquet(io.BytesIO(payload), use_statistics=False)
    schema = raw.collect_schema()
    timestamp = schema.get("timestamp")
    if (
        not isinstance(timestamp, pl.Datetime)
        or timestamp.time_unit not in ("ms", "us")
        or any(schema.get(c) != pl.Float64 for c in _OHLCV)
        or any(schema.get(c) != pl.String for c in ("symbol", "source", "timeframe"))
    ):
        raise FxDatasetError(f"{symbol}: unexpected curated 1h schema")
    clock = pl.col("timestamp")
    utc = (
        clock.dt.convert_time_zone("UTC")
        if timestamp.time_zone
        else clock.dt.replace_time_zone("UTC")
    )
    bars = raw.select(utc.cast(_UTC_TS).alias("ts"), "symbol", *_OHLCV, "source", "timeframe")
    # All-partition coverage/provenance check: timestamp and labels only.
    frame = bars.select("ts", "symbol", "source", "timeframe").collect()
    _validate_hours(frame["ts"], label=symbol)
    if frame.height != cov.rows or _bounds(frame["ts"]) != (cov.earliest, cov.latest):
        raise FxDatasetError(
            f"{symbol}: curated 1h bytes disagree with coverage count or timestamps"
        )
    if frame.filter(
        ~pl.all_horizontal(
            pl.col("symbol") == symbol,
            pl.col("source").is_in(cov.sources),
            pl.col("timeframe").is_in(("", "1h")),
        ).fill_null(False)
    ).height:
        raise FxDatasetError(f"{symbol}: unexpected symbol, source or timeframe in curated 1h rows")
    for month in (
        frame.filter(pl.col("source") == _RESAMPLE)["ts"].dt.strftime("%Y/month=%m").unique()
    ):
        key = f"normalized/symbol={symbol}/tf=1m/year={month}.parquet"
        if lineage.get(key) != ["dukascopy"]:
            raise FxDatasetError(f"{symbol}: missing or mixed Dukascopy lineage for {month}")
    return bars.drop("timeframe")


def _weekend(day: int, hour: int) -> bool:
    return day == 6 or (day == 5 and hour >= 17) or (day == 7 and hour < 17)


def _gaps(ts: pl.Series) -> tuple[Gap, ...]:
    ny = ZoneInfo(_NY)
    candidates = (
        ts.to_frame()
        .with_columns(pl.col("ts").shift(1).alias("previous"))
        .filter((pl.col("ts") - pl.col("previous")).dt.total_hours() > 72)
    )
    gaps: list[Gap] = []
    for end, start in candidates.iter_rows():
        cursor, hours = start + _HOUR, 0
        while cursor < end:
            local = cursor.astimezone(ny)
            hours += not _weekend(local.isoweekday(), local.hour)
            cursor += _HOUR
        if hours > 72:
            gaps.append(Gap(start, end, hours))
    return tuple(gaps)


def _write_partition(
    frame: pl.DataFrame, *, root: Path, symbol: str, sealed: bool
) -> PartitionAudit:
    local = pl.col("ts").dt.convert_time_zone(_NY)
    weekday, hour = local.dt.weekday(), local.dt.hour()
    weekend = (weekday == 6) | ((weekday == 5) & (hour >= 17)) | ((weekday == 7) & (hour < 17))
    artefact = (
        weekend
        & (pl.col("source") == _RESAMPLE)
        & (pl.col("volume") == 0)
        & pl.all_horizontal(
            pl.col("open") == pl.col("high"),
            pl.col("open") == pl.col("low"),
            pl.col("open") == pl.col("close"),
        )
    )
    observed = frame.filter(~artefact.fill_null(False)).select(_SCHEMA.names())
    clean = observed
    if observed["ts"].n_unique() != observed.height:
        clean = observed.unique(maintain_order=True)
        if clean["ts"].n_unique() != clean.height:
            raise FxDatasetError(f"{symbol}: conflicting bars share a timestamp")
    if not clean.height:
        raise FxDatasetError(f"{symbol}: no observed {'Holdout' if sealed else 'DISCOVERY'} bars")
    clean = clean.sort("ts")
    if not sealed:
        _validate_discovery_ohlcv(clean, label=symbol)
    ts = clean["ts"]
    first, last = _bounds(ts)
    buffer = io.BytesIO()
    # No OHLCV min/max in either file's footer; hash the bytes without reopening it.
    clean.write_parquet(buffer, compression="zstd", statistics=False)
    payload = buffer.getvalue()
    relative = _relative(symbol, sealed=sealed)
    path = root / relative
    with path.open("xb") as handle:
        handle.write(payload)
    if sealed:
        path.chmod(0o400)
    return PartitionAudit(
        _File(
            path=relative, rows=clean.height, start_utc=first, end_utc=last, sha256=_sha(payload)
        ),
        observed.height - clean.height,
        frame.height - observed.height,
        _gaps(ts),
    )


def _pin_bytes(pin: _StrictPin) -> bytes:
    return (pin.model_dump_json(indent=2) + "\n").encode()


def _publish_pin(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent) as handle:
        handle.write(payload)
        handle.flush()
        os.link(handle.name, path)  # atomic publication, no overwrite


def build_fx_dataset(
    *,
    lake_root: Path = LAKE_ROOT,
    root: Path = DATA_ROOT,
    pin_path: Path = PIN_PATH,
    holdout_pin_path: Path = HOLDOUT_PIN_PATH,
    generated: datetime | None = None,
) -> FxIngest:
    """Seal all 13 local 1h series once. Publish DISCOVERY last, after the Holdout pin.

    Coverage and lineage JSON are provenance checks only: no other OHLCV source is
    opened. Nothing is backfilled. On failure, do not publish a usable partial pin.
    """
    destinations = (root, pin_path, holdout_pin_path)
    if any(os.path.lexists(path) for path in destinations):
        raise FxDatasetError("FX ingest requires fresh dataset and pin paths")
    lake_root = lake_root.resolve()
    root, pin_path, holdout_pin_path = (path.resolve() for path in destinations)
    protected = (
        lake_root,
        LAKE_ROOT.resolve(),
        *(Path(f"data/crypto_perp_v{i}").resolve() for i in (1, 2, 3)),
    )
    if (
        pin_path == holdout_pin_path
        or any(path.is_relative_to(root) for path in (pin_path, holdout_pin_path))
        or any(
            path.is_relative_to(base)
            for path in (root, pin_path, holdout_pin_path)
            for base in protected
        )
    ):
        raise FxDatasetError("FX output paths must be separate from the lake and existing datasets")
    _reject_sealed_path(pin_path)
    if not pin_path.name.endswith(".pin.json"):
        raise FxDatasetError("DISCOVERY requires a .pin.json output file")
    coverage = _object(json.loads(_read_regular(lake_root / "metadata/coverage.json")))
    cov_by_symbol = {symbol: _coverage(coverage, symbol) for symbol in SYMBOLS}
    lineage = (
        _object(json.loads(_read_regular(lake_root / "metadata/lineage.json")))
        if any(_RESAMPLE in entry.sources for entry in cov_by_symbol.values())
        else {}
    )
    now = _aware_utc(generated or datetime.now(UTC)).replace(microsecond=0)
    root.mkdir(parents=True)
    sealed_published = False
    try:
        (root / "klines_1h").mkdir()
        (root / "holdout").mkdir(mode=0o700)
        (root / "holdout/klines_1h").mkdir(mode=0o700)
        audits = []
        for symbol in sorted(SYMBOLS):
            payload = _read_regular(lake_root / "curated" / f"{symbol}_1h.parquet")
            cov = cov_by_symbol[symbol]
            bars = _lake_bars(payload, symbol, cov, lineage)
            ts = pl.col("ts")
            trimmed_before, trimmed_after = (
                bars.select((ts < DISCOVERY_START).sum(), (ts > HOLDOUT_END).sum().alias("after"))
                .collect()
                .row(0)
            )
            discovery = bars.filter(ts.is_between(DISCOVERY_START, HOLDOUT_START, closed="left"))
            visible_audit = _write_partition(
                discovery.collect(), root=root, symbol=symbol, sealed=False
            )
            holdout = bars.filter(ts.is_between(HOLDOUT_START, HOLDOUT_END))
            sealed_audit = _write_partition(
                holdout.collect(), root=root, symbol=symbol, sealed=True
            )
            audits.append(
                SymbolAudit(
                    symbol,
                    cov,
                    _sha(payload),
                    trimmed_before,
                    trimmed_after,
                    visible_audit,
                    sealed_audit,
                )
            )
        visible = tuple(audit.discovery.file for audit in audits)
        sealed = tuple(audit.holdout.file for audit in audits)
        discovery_digest, holdout_digest = _digest(visible), _digest(sealed)
        discovery_pin = _DiscoveryPin(
            dataset=DATASET,
            source="dukascopy",
            interval="1h",
            created_utc=now,
            discovery_start=DISCOVERY_START,
            holdout_start=HOLDOUT_START,
            discovery=_Partition(files=visible, digest=discovery_digest),
        )
        discovery_bytes = _pin_bytes(discovery_pin)
        discovery_sha = _sha(discovery_bytes)
        sealed_bytes = _pin_bytes(
            _HoldoutPin(
                dataset=DATASET,
                interval="1h",
                created_utc=now,
                holdout_start=HOLDOUT_START,
                holdout_end=HOLDOUT_END,
                discovery_pin_sha256=discovery_sha,
                holdout=_Partition(files=sealed, digest=holdout_digest),
            )
        )
        _publish_pin(holdout_pin_path, sealed_bytes)
        sealed_published = True
        _publish_pin(pin_path, discovery_bytes)
    except BaseException:
        if sealed_published:
            holdout_pin_path.unlink()
        shutil.rmtree(root)
        raise
    return FxIngest(
        tuple(audits), discovery_digest, holdout_digest, discovery_sha, _sha(sealed_bytes)
    )
