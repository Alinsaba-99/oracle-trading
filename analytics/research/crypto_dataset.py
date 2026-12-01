"""Build and load the G5 crypto perpetual dataset (Binance Vision, USD-M).

The dataset is split once, at sync time, into two *physically different* sets of
files:

* ``DISCOVERY``  -- ``[2022-01-01T00:00:00Z, 2025-07-01T00:00:00Z)``: the only
  bytes any research code in this repository may open.
* ``SEALED_HOLDOUT`` -- ``[2025-07-01T00:00:00Z, last complete month)``: written
  once, hashed once, and never read here.

The boundary is enforced three times, because one guard is a hope:
:func:`sync_dataset` partitions each series into a ``*.discovery.parquet`` and a
``*.holdout.parquet`` file; :func:`load_discovery_panel` opens only the discovery
paths named by the pin and refuses any path that mentions ``holdout``; and the
frame it returns is hard-truncated at the boundary, raising instead of quietly
dropping a row that crossed it.

Causality of the funding leg is equally explicit.  A settlement is a *payment*
at a known instant, so :func:`funding_asof` returns the settlements with
``ts <= query`` and nothing else, and the portfolio engine charges a settlement
to the position that was held when it landed.  No forward-filled funding series
exists in this module: hourly funding z-scores computed from a filled grid are
the lookahead artefact this file exists to make impossible.

Survivorship bias is not removable here -- the universe was chosen in 2026 from
assets that are liquid in 2026.  It is therefore *declared*, in the pin, as
``TOP_LIQUID_LISTING_AWARE_BASKET``: every symbol enters only at its observed
first bar station and leaves only when its own data ends, and no bar is ever
forward-filled across a listing boundary.
"""

from __future__ import annotations

import hashlib
import io
import json
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Final, cast

import polars as pl

DATA_ROOT: Final[Path] = Path("data/crypto_perp_v1")
PIN_PATH: Final[Path] = Path("docs/research/pins/crypto-perp-v1.pin.json")
BASE_URL: Final[str] = "https://data.binance.vision/data/futures/um/monthly"

#: First synced bar (inclusive) and the sealed boundary (exclusive).
DISCOVERY_START: Final[datetime] = datetime(2022, 1, 1, tzinfo=UTC)
HOLDOUT_START: Final[datetime] = datetime(2025, 7, 1, tzinfo=UTC)

#: Fixed, pre-declared, liquid USD-M perpetual basket.  Chosen in 2026 from
#: multi-year liquidity, not from this sprint's results.
SYMBOLS: Final[tuple[str, ...]] = (
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "ADAUSDT",
    "AVAXUSDT",
    "LINKUSDT",
    "DOTUSDT",
    "LTCUSDT",
    "ATOMUSDT",
    "NEARUSDT",
    "OPUSDT",
    "ARBUSDT",
    "SUIUSDT",
)

SURVIVORSHIP_STATUS: Final[str] = "TOP_LIQUID_LISTING_AWARE_BASKET"

KLINE_COLUMNS: Final[tuple[str, ...]] = (
    "ts",
    "symbol",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "quote_volume",
    "trades",
    "taker_buy_volume",
)

FUNDING_COLUMNS: Final[tuple[str, ...]] = ("ts", "symbol", "rate", "interval_hours")

KLINE_SCHEMA: Final[dict[str, pl.DataType]] = {
    "ts": pl.Datetime("ms", "UTC"),
    "symbol": pl.String(),
    "open": pl.Float64(),
    "high": pl.Float64(),
    "low": pl.Float64(),
    "close": pl.Float64(),
    "volume": pl.Float64(),
    "quote_volume": pl.Float64(),
    "trades": pl.Float64(),
    "taker_buy_volume": pl.Float64(),
}

FUNDING_SCHEMA: Final[dict[str, pl.DataType]] = {
    "ts": pl.Datetime("ms", "UTC"),
    "symbol": pl.String(),
    "rate": pl.Float64(),
    "interval_hours": pl.Int32(),
}


class DatasetError(RuntimeError):
    """The crypto dataset cannot be built or loaded as requested."""


class HoldoutAccessError(DatasetError):
    """A sealed-holdout byte was about to be read by discovery code."""


class DatasetIntegrityError(DatasetError):
    """The on-disk dataset contradicts its own pin."""


type FetchFn = Callable[[str], bytes | None]


@dataclass(frozen=True, slots=True)
class CryptoPanel:
    """Discovery-only bars and settlements, plus the pin they came from."""

    bars: pl.DataFrame
    funding: pl.DataFrame
    listings: Mapping[str, datetime]
    discovery_digest: str
    pin_path: Path

    def symbols(self) -> tuple[str, ...]:
        return tuple(sorted(self.listings))

    def assets_at(self, moment: datetime) -> tuple[str, ...]:
        """Point-in-time basket: a symbol must already be listed at ``moment``."""
        return tuple(symbol for symbol, listed in sorted(self.listings.items()) if listed <= moment)


def _month(value: date) -> date:
    return value.replace(day=1)


def month_range(start: date, end: date) -> list[date]:
    """First-of-month dates in ``[start, end]``, inclusive."""
    cursor, stop = _month(start), _month(end)
    months: list[date] = []
    while cursor <= stop:
        months.append(cursor)
        stop_of_month = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
        cursor = stop_of_month
    return months


def last_complete_month(now: datetime) -> date:
    """First day of the last month that is closed in UTC at ``now``."""
    first_of_this_month = now.date().replace(day=1)
    return _month(first_of_this_month - timedelta(days=1))


def _stamp(month: date) -> str:
    return f"{month.year:04d}-{month.month:02d}"


def klines_url(symbol: str, month: date, *, interval: str = "1h") -> str:
    stamp = _stamp(month)
    return f"{BASE_URL}/klines/{symbol}/{interval}/{symbol}-{interval}-{stamp}.zip"


def funding_url(symbol: str, month: date) -> str:
    stamp = _stamp(month)
    return f"{BASE_URL}/fundingRate/{symbol}/{symbol}-fundingRate-{stamp}.zip"


def http_fetch(url: str, *, timeout: float = 120.0, retries: int = 4) -> bytes | None:
    """Small polite S3 client: ``None`` on 404, bounded retries otherwise."""
    delay = 0.5
    last: Exception | None = None
    for attempt in range(retries):
        request = urllib.request.Request(url, headers={"User-Agent": "oracle-trading/1.0 research"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return bytes(response.read())
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            last = exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
        if attempt + 1 < retries:
            time.sleep(delay)
            delay *= 2.0
    raise DatasetError(f"download failed after {retries} attempts: {url} ({last})")


def _zip_csv(payload: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = [name for name in archive.namelist() if name.endswith(".csv")]
            if len(names) != 1:
                raise DatasetError(f"expected exactly one CSV member, found {names}")
            return archive.read(names[0]).decode("utf-8")
    except zipfile.BadZipFile as exc:
        raise DatasetError(f"corrupt ZIP payload: {exc}") from exc


_RAW_KLINES: Final[tuple[str, ...]] = (
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "count",
    "taker_buy_volume",
    "taker_buy_quote_volume",
    "ignore",
)

_RAW_FUNDING: Final[tuple[str, ...]] = ("calc_time", "funding_interval_hours", "last_funding_rate")


#: Vision serves whole numbers and decimals in the same float column; pin the
#: dtypes so a lone "1017592.90" in ``count`` cannot break the whole sync.
_OVERRIDES: Final[dict[str, type[pl.DataType] | pl.DataType]] = {
    "open_time": pl.Int64,
    "calc_time": pl.Int64,
    "close_time": pl.Int64,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
    "quote_volume": pl.Float64,
    "count": pl.Float64,
    "taker_buy_volume": pl.Float64,
    "taker_buy_quote_volume": pl.Float64,
    "ignore": pl.Float64,
    "funding_interval_hours": pl.Int32,
    "last_funding_rate": pl.Float64,
}


def _read_csv(text: str, columns: tuple[str, ...]) -> pl.DataFrame:
    header = text.lstrip().startswith(columns[0] + ",")
    return pl.read_csv(
        io.StringIO(text),
        has_header=header,
        new_columns=None if header else list(columns),
        schema_overrides=_OVERRIDES,
    )


def _ms_to_utc(milliseconds: pl.Expr) -> pl.Expr:
    return pl.from_epoch(milliseconds, time_unit="ms").cast(pl.Datetime("ms", "UTC"))


def parse_klines(text: str, *, symbol: str) -> pl.DataFrame:
    """Hourly bars turned into ``ts, symbol, open..taker_buy_volume``.

    Fails closed on the three defects that silently poison a backtest:
    a duplicated timestamp, a non-positive price and a negative or null size.
    """
    frame = _read_csv(text, _RAW_KLINES)
    missing = [column for column in _RAW_KLINES if column not in frame.columns]
    if missing:
        raise DatasetError(f"{symbol}: klines missing columns {missing}")
    frame = frame.select(
        _ms_to_utc(pl.col("open_time").cast(pl.Int64)).alias("ts"),
        pl.lit(symbol).alias("symbol"),
        *(
            pl.col(name).cast(pl.Float64)
            for name in (
                "open",
                "high",
                "low",
                "close",
                "volume",
                "quote_volume",
                "count",
                "taker_buy_volume",
            )
        ),
    ).rename({"count": "trades"})
    if frame.filter(pl.col("ts").is_duplicated()).height:
        raise DatasetIntegrityError(f"{symbol}: duplicated kline timestamp in one month")
    if frame.filter(
        (pl.min_horizontal("open", "high", "low", "close") <= 0)
        | (pl.min_horizontal("volume", "quote_volume", "trades", "taker_buy_volume") < 0)
    ).height:
        raise DatasetIntegrityError(f"{symbol}: non-positive price or negative size")
    if frame.null_count().sum_horizontal().item():
        raise DatasetIntegrityError(f"{symbol}: null inside a kline row")
    return frame.sort("ts")


def parse_funding(text: str, *, symbol: str) -> pl.DataFrame:
    """8h settlements as ``ts, symbol, rate, interval_hours``.

    ``rate`` is the decimal fraction Binance actually charges at ``ts``
    (0.0001 == 0.01%).  It is known no earlier than ``ts``.
    """
    frame = _read_csv(text, _RAW_FUNDING)
    missing = [column for column in _RAW_FUNDING if column not in frame.columns]
    if missing:
        raise DatasetError(f"{symbol}: funding missing columns {missing}")
    frame = frame.select(
        _ms_to_utc(pl.col("calc_time").cast(pl.Int64)).alias("ts"),
        pl.lit(symbol).alias("symbol"),
        pl.col("last_funding_rate").cast(pl.Float64).alias("rate"),
        pl.col("funding_interval_hours").cast(pl.Int32).alias("interval_hours"),
    )
    if frame.filter(pl.col("ts").is_duplicated()).height:
        raise DatasetIntegrityError(f"{symbol}: duplicated funding settlement")
    if frame.filter(pl.col("rate").is_null() | pl.col("rate").is_nan()).height:
        raise DatasetIntegrityError(f"{symbol}: null funding rate")
    return frame.sort("ts")


def partition_frame(frame: pl.DataFrame, *, label: str) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Split one series on the sealed boundary; the holdout side is never inspected."""
    if "ts" not in frame.columns:
        raise DatasetError(f"{label}: frame without a ts column")
    discovery = frame.filter(pl.col("ts") < pl.lit(HOLDOUT_START))
    holdout = frame.filter(pl.col("ts") >= pl.lit(HOLDOUT_START))
    return discovery, holdout


@dataclass(frozen=True, slots=True)
class MonthFetch:
    """One symbol-month as downloaded: bars, settlements and the gaps seen."""

    symbol: str
    month: date
    bars: pl.DataFrame | None
    settlements: pl.DataFrame | None
    gaps: tuple[str, ...]


def _download_month(symbol: str, month: date, *, fetch: FetchFn) -> MonthFetch:
    gaps: list[str] = []
    bars: pl.DataFrame | None = None
    settlements: pl.DataFrame | None = None
    bar_payload = fetch(klines_url(symbol, month))
    if bar_payload is None:
        gaps.append(f"{symbol}:klines:1h:{_stamp(month)}")
    else:
        bars = parse_klines(_zip_csv(bar_payload), symbol=symbol)
    funding_payload = fetch(funding_url(symbol, month))
    if funding_payload is None:
        gaps.append(f"{symbol}:fundingRate:{_stamp(month)}")
    else:
        settlements = parse_funding(_zip_csv(funding_payload), symbol=symbol)
    return MonthFetch(symbol, month, bars, settlements, tuple(gaps))


def _dedupe(frame: pl.DataFrame, *, label: str) -> pl.DataFrame:
    """Drop month-boundary repeats; refuse a repeat that disagrees with itself."""
    exact = frame.unique(subset=frame.columns, keep="first", maintain_order=True)
    if bool(exact["ts"].is_duplicated().any()):
        raise DatasetIntegrityError(f"{label}: one timestamp carries two different rows")
    return exact.sort("ts")


def _concat(
    frames: Sequence[pl.DataFrame], *, schema: Mapping[str, pl.DataType], label: str
) -> pl.DataFrame:
    present = [frame for frame in frames if frame.height]
    if not present:
        return pl.DataFrame(schema=schema)
    return _dedupe(pl.concat(present, how="vertical"), label=label)


def _write(frame: pl.DataFrame, path: Path) -> int:
    """Write a partition only when it holds evidence.

    An empty discovery file for an asset listed after the seal would be a path
    the loader has to name and then refuse; not writing it keeps ``pin.files``
    equal to the bytes that actually exist.
    """
    if not frame.height:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(path, compression="zstd", statistics=True)
    return frame.height


def sync_dataset(
    *,
    root: Path = DATA_ROOT,
    symbols: Sequence[str] = SYMBOLS,
    start: date = date(2022, 1, 1),
    now: datetime | None = None,
    fetch: FetchFn = http_fetch,
    workers: int = 6,
) -> dict[str, object]:
    """Download the fixed universe once and write the two physical partitions.

    Nothing here interprets the holdout frame: it is written straight from the
    downloaded month slices, and only :func:`build_pin` ever hashes those bytes.
    """
    end = last_complete_month(now or datetime.now(UTC))
    months = month_range(start, end)
    wanted = list(symbols)
    work = [(symbol, month) for symbol in wanted for month in months]
    fetched: list[MonthFetch] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_download_month, symbol, month, fetch=fetch): (symbol, month)
            for symbol, month in work
        }
        for future in as_completed(futures):
            fetched.append(future.result())
    fetched.sort(key=lambda item: (wanted.index(item.symbol), item.month))

    by_symbol: dict[str, list[MonthFetch]] = {symbol: [] for symbol in wanted}
    gaps: list[str] = []
    for item in fetched:
        by_symbol[item.symbol].append(item)
        gaps.extend(item.gaps)

    summary: dict[str, object] = {}
    for symbol in wanted:
        bars = _concat(
            [item.bars for item in by_symbol[symbol] if item.bars is not None],
            schema=KLINE_SCHEMA,
            label=f"{symbol}:klines",
        )
        settlements = _concat(
            [item.settlements for item in by_symbol[symbol] if item.settlements is not None],
            schema=FUNDING_SCHEMA,
            label=f"{symbol}:funding",
        )
        if not bars.height:
            raise DatasetIntegrityError(f"{symbol}: no bars between {start} and {end}")
        visible, sealed = partition_frame(bars, label=f"{symbol}:klines")
        paid, sealed_paid = partition_frame(settlements, label=f"{symbol}:funding")
        summary[symbol] = {
            "discovery_rows": _write(visible, root / "klines_1h" / f"{symbol}.discovery.parquet"),
            "holdout_rows": _write(sealed, root / "klines_1h" / f"{symbol}.holdout.parquet"),
            "funding_discovery_rows": _write(
                paid, root / "funding" / f"{symbol}.discovery.parquet"
            ),
            "funding_holdout_rows": _write(
                sealed_paid, root / "funding" / f"{symbol}.holdout.parquet"
            ),
            "first_bar_utc": _iso(visible["ts"].min() if visible.height else None),
            "last_bar_utc": _iso(visible["ts"].max() if visible.height else None),
        }

    manifest: dict[str, object] = {
        "dataset": "crypto-perp-v1",
        "source": BASE_URL,
        "generated_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "interval": "1h",
        "first_month": _stamp(months[0]) if months else None,
        "last_month": _stamp(end),
        "discovery_start": DISCOVERY_START.isoformat(),
        "holdout_start": HOLDOUT_START.isoformat(),
        "survivorship_bias_status": SURVIVORSHIP_STATUS,
        "symbols": summary,
        "gaps": sorted(gaps),
    }
    destination = root / "manifest.json"
    destination.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def _iso(value: object) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _file_entry(path: Path, *, root: Path) -> dict[str, object]:
    payload = path.read_bytes()
    frame = pl.read_parquet(io.BytesIO(payload))
    return {
        "path": path.relative_to(root).as_posix(),
        "rows": frame.height,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "start_utc": _iso(frame["ts"].min()),
        "end_utc": _iso(frame["ts"].max()),
    }


def _digest(entries: Sequence[Mapping[str, object]]) -> str:
    canonical = json.dumps(
        [dict(entry) for entry in entries], sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_pin(
    *, root: Path = DATA_ROOT, pin_path: Path = PIN_PATH, generated: datetime | None = None
) -> dict[str, object]:
    """Hash both partitions and publish the commitment file.

    This is the only function that reads sealed bytes, and it reads them as an
    opaque blob: the row count and range below are metadata copied for the audit
    trail, never a research statistic.
    """
    manifest_file = root / "manifest.json"
    if not manifest_file.is_file():
        raise DatasetIntegrityError(f"missing manifest: run sync_dataset first ({manifest_file})")
    files: list[dict[str, object]] = []
    for path in sorted(root.glob("*/*.parquet")):
        entry = _file_entry(path, root=root)
        entry["symbol"] = path.name.split(".")[0]
        entry["series"] = path.parent.name
        files.append(entry)

    discovery = [entry for entry in files if ".discovery." in str(entry["path"])]
    holdout = [entry for entry in files if ".holdout." in str(entry["path"])]
    if not discovery:
        raise DatasetIntegrityError("no discovery partition files to pin")

    symbols_block: list[dict[str, object]] = []
    for symbol in sorted({_text(entry["symbol"], where="symbol") for entry in discovery}):
        # Floors come from the discovery bytes only: the pin must never need the
        # sealed partition to decide what the loader is allowed to read.
        series = {
            _text(entry["series"], where="series"): entry
            for entry in discovery
            if entry["symbol"] == symbol
        }
        bars = series.get("klines_1h")
        funding = series.get("funding")
        if bars is None or funding is None:
            raise DatasetIntegrityError(f"{symbol}: pin needs both klines_1h and funding")
        if not bars["rows"]:
            # Listed after the seal: no discovery evidence to pin for this asset.
            continue
        first_bar = datetime.fromisoformat(_text(bars["start_utc"], where="start_utc"))
        first_funding = (
            datetime.fromisoformat(_text(funding["start_utc"], where="start_utc"))
            if funding["rows"]
            else first_bar
        )
        symbols_block.append(
            {
                "symbol": symbol,
                "listing_utc": min(first_bar, first_funding).isoformat(),
                "first_bar_utc": first_bar.isoformat(),
                "first_funding_utc": first_funding.isoformat(),
                "discovery_rows": bars["rows"],
                "holdout_rows": (
                    next(
                        (
                            entry["rows"]
                            for entry in holdout
                            if entry["symbol"] == symbol and entry["series"] == "klines_1h"
                        ),
                        0,
                    )
                ),
            }
        )

    discovery_entries = [
        {key: entry[key] for key in ("path", "rows", "sha256", "start_utc", "end_utc")}
        for entry in discovery
    ]
    holdout_entries = [
        {key: entry[key] for key in ("path", "rows", "sha256", "start_utc", "end_utc")}
        for entry in holdout
    ]
    pin: dict[str, object] = {
        "dataset": "crypto-perp-v1",
        "source": "binance-vision futures/um monthly klines(1h) + fundingRate",
        "created_utc": (generated or datetime.now(UTC)).isoformat(timespec="seconds"),
        "partition": {
            "discovery_start": DISCOVERY_START.isoformat(),
            "holdout_start": HOLDOUT_START.isoformat(),
        },
        "survivorship_bias_status": SURVIVORSHIP_STATUS,
        "symbols": symbols_block,
        "discovery": {"files": discovery_entries, "digest": _digest(discovery_entries)},
        "holdout": {"files": holdout_entries, "digest": _digest(holdout_entries)},
        "disclosure": (
            "discovery.digest is the dataset identity a preregistration names; "
            "holdout.digest is a one-way commitment. Opening it is a separate human "
            "decision, preregistered once, and never rerunnable."
        ),
    }
    pin_path.parent.mkdir(parents=True, exist_ok=True)
    pin_path.write_text(json.dumps(pin, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return pin


def _mapping(value: object, *, where: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise DatasetIntegrityError(f"{where}: expected a JSON object, got {type(value).__name__}")
    return cast("Mapping[str, object]", value)


def _sequence(value: object, *, where: str) -> Sequence[object]:
    if not isinstance(value, list):
        raise DatasetIntegrityError(f"{where}: expected a JSON list, got {type(value).__name__}")
    return cast("Sequence[object]", value)


def _text(value: object, *, where: str) -> str:
    if not isinstance(value, str):
        raise DatasetIntegrityError(f"{where}: expected text, got {type(value).__name__}")
    return value


def load_pin(*, pin_path: Path = PIN_PATH) -> dict[str, object]:
    """Read the committed commitment file; the data directory is not touched."""
    raw: object = json.loads(pin_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise DatasetIntegrityError(f"{pin_path}: pin must be a JSON object")
    return cast("dict[str, object]", raw)


def _listing_floors(
    pin: Mapping[str, object],
) -> tuple[dict[str, datetime], dict[str, datetime], dict[str, datetime]]:
    """Listing evidence per symbol: the whole asset and each series separately."""
    listings: dict[str, datetime] = {}
    bars: dict[str, datetime] = {}
    funding: dict[str, datetime] = {}
    for entry in _sequence(pin.get("symbols"), where="pin.symbols"):
        record = _mapping(entry, where="pin.symbols[]")
        symbol = _text(record.get("symbol"), where="pin.symbols[].symbol")
        listings[symbol] = datetime.fromisoformat(
            _text(record.get("listing_utc"), where="listing_utc")
        )
        bars[symbol] = datetime.fromisoformat(_text(record.get("first_bar_utc"), where="bar"))
        funding[symbol] = datetime.fromisoformat(
            _text(record.get("first_funding_utc"), where="funding")
        )
    return listings, bars, funding


def load_discovery_panel(
    *,
    root: Path = DATA_ROOT,
    pin_path: Path = PIN_PATH,
    symbols: Sequence[str] | None = None,
    verify_hash: bool = True,
) -> CryptoPanel:
    """Load the DISCOVERY partition only.  Sealed bytes are never opened.

    Three independent guards, in the order they can fire:

    1. the pin lives in ``docs/`` while the data lives in ``data/``, so a
       rebuilt data directory cannot silently widen the research window;
    2. a discovery path whose name mentions ``holdout``/``sealed`` aborts
       *before* ``read_bytes``;
    3. a frame that still carries a ``ts >= HOLDOUT_START`` row aborts instead
       of dropping it -- such a row is evidence of a broken partition, and
       silently keeping the rest would be the exact lookahead this guards.
    """
    pin = load_pin(pin_path=pin_path)
    partition = _mapping(pin.get("partition"), where="pin.partition")
    boundary = _text(partition.get("holdout_start"), where="pin.partition.holdout_start")
    if datetime.fromisoformat(boundary) != HOLDOUT_START:
        raise DatasetIntegrityError(
            f"{pin_path}: holdout boundary {boundary} is not the pinned {HOLDOUT_START.isoformat()}"
        )
    listings, bar_floors, funding_floors = _listing_floors(pin)
    wanted = set(symbols) if symbols is not None else None
    bars: list[pl.DataFrame] = []
    funding: list[pl.DataFrame] = []
    for entry in _sequence(
        _mapping(pin.get("discovery"), where="pin.discovery").get("files"), where="files"
    ):
        record = _mapping(entry, where="pin.discovery.files[]")
        relative = _text(record.get("path"), where="files[].path")
        name = relative.lower()
        if "holdout" in name or "sealed" in name:
            raise HoldoutAccessError(
                f"pin names a sealed file in the discovery partition: {relative}"
            )
        symbol = Path(relative).name.split(".")[0]
        if wanted is not None and symbol not in wanted:
            continue
        payload = (root / relative).read_bytes()
        digest = _text(record.get("sha256"), where="files[].sha256")
        if verify_hash and hashlib.sha256(payload).hexdigest() != digest:
            raise DatasetIntegrityError(f"{relative}: bytes do not match the pinned digest")
        frame = pl.read_parquet(io.BytesIO(payload))
        crossed = frame.filter(pl.col("ts") >= pl.lit(HOLDOUT_START)).height
        if crossed:
            raise HoldoutAccessError(f"{relative}: {crossed} sealed rows inside the discovery file")
        floor = (bar_floors if relative.startswith("klines_1h/") else funding_floors).get(symbol)
        if floor is None:
            raise DatasetIntegrityError(f"{relative}: symbol {symbol} is not declared in the pin")
        early = frame.filter(pl.col("ts") < pl.lit(floor)).height
        if early:
            raise DatasetIntegrityError(f"{relative}: {early} rows before {symbol} listing {floor}")
        if relative.startswith("klines_1h/"):
            bars.append(frame)
        elif relative.startswith("funding/"):
            funding.append(frame)
        else:
            raise DatasetIntegrityError(f"{relative}: unexpected series in the pin")

    if not bars:
        raise DatasetIntegrityError("the pin contains no kline series for the requested universe")
    return CryptoPanel(
        bars=pl.concat(bars, how="vertical").sort("ts", "symbol"),
        funding=(
            pl.concat(funding, how="vertical").sort("ts", "symbol")
            if funding
            else pl.DataFrame(schema=FUNDING_SCHEMA)
        ),
        listings={
            symbol: listed
            for symbol, listed in listings.items()
            if wanted is None or symbol in wanted
        },
        discovery_digest=_text(
            _mapping(pin.get("discovery"), where="pin.discovery").get("digest"), where="digest"
        ),
        pin_path=pin_path,
    )


def resample_klines(bars: pl.DataFrame, *, hours: int) -> pl.DataFrame:
    """Aggregate ``1h`` bars up to ``hours`` with a causal, open-labelled grid.

    The output bar labelled ``T`` contains exactly the hourly bars opened in
    ``[T, T + hours)``; a partial bucket is dropped, never carried forward.  What
    this costs a 4h study is one bar per symbol edge, and what it buys is that no
    label can see its own future.
    """
    if hours < 1 or 24 % hours:
        raise ValueError(f"hours must divide a day, got {hours}")
    ordered = bars.sort("ts", "symbol")
    if hours == 1:
        return ordered
    seconds = hours * 3600
    bucketed = ordered.with_columns(
        ((pl.col("ts").dt.epoch("s") // seconds) * seconds).alias("bucket")
    )
    grouped = bucketed.group_by(["symbol", "bucket"], maintain_order=True).agg(
        pl.len().alias("n"),
        pl.col("open").first(),
        pl.col("high").max(),
        pl.col("low").min(),
        pl.col("close").last(),
        pl.col("volume").sum(),
        pl.col("quote_volume").sum(),
        pl.col("trades").sum(),
        pl.col("taker_buy_volume").sum(),
    )
    return (
        grouped.filter(pl.col("n") == hours)
        .with_columns(
            pl.from_epoch(pl.col("bucket"), time_unit="s")
            .cast(pl.Datetime("ms", "UTC"))
            .alias("ts")
        )
        .select(*KLINE_COLUMNS)
        .sort("ts", "symbol")
    )


def funding_asof(funding: pl.DataFrame, *, moment: datetime) -> pl.DataFrame:
    """Settlements already chargeable at ``moment`` -- strictly ``ts <= moment``."""
    return funding.filter(pl.col("ts") <= pl.lit(moment)).sort("ts")


def funding_charged(funding: pl.DataFrame, *, after: datetime, upto: datetime) -> pl.DataFrame:
    """Settlements in the half-open window ``(after, upto]``: what a held bar pays."""
    return funding.filter((pl.col("ts") > pl.lit(after)) & (pl.col("ts") <= pl.lit(upto))).sort(
        "ts"
    )


__all__ = [
    "BASE_URL",
    "DATA_ROOT",
    "DISCOVERY_START",
    "FUNDING_COLUMNS",
    "FUNDING_SCHEMA",
    "HOLDOUT_START",
    "KLINE_COLUMNS",
    "KLINE_SCHEMA",
    "PIN_PATH",
    "SYMBOLS",
    "CryptoPanel",
    "DatasetError",
    "DatasetIntegrityError",
    "HoldoutAccessError",
    "build_pin",
    "funding_asof",
    "funding_charged",
    "load_discovery_panel",
    "load_pin",
    "resample_klines",
    "sync_dataset",
]
