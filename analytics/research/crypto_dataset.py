"""Build and load the G5 crypto perpetual dataset (Binance Vision, USD-M).

The dataset is split once, at sync time, into two *physically different* sets of
files:

* ``DISCOVERY``  -- ``[2022-01-01T00:00:00Z, 2025-07-01T00:00:00Z)``: the only
  bytes any research code in this repository may open.
* ``SEALED_HOLDOUT`` -- ``[2025-07-01T00:00:00Z, last complete month)``: written
  once, hashed once, and never read here.

The builder partitions each series into a ``*.discovery.parquet`` and a
``*.holdout.parquet`` file. :func:`load_discovery_panel` accepts only canonical
paths for discovery series, opens them without following links, and rejects any
row at or beyond the boundary. :func:`build_v2_dataset` records metadata while
writing the partitions without reopening either partition.

Causality of the funding leg is equally explicit.  A settlement is a *payment*
at a known instant, so :func:`funding_asof` returns the settlements with
``ts <= query`` and nothing else, and the portfolio engine charges a settlement
to the position that was held when it landed.  No forward-filled funding series
exists in this module: hourly funding z-scores computed from a filled grid are
the lookahead artefact this file exists to make impossible.

Both requested universes are curated. V2 includes historical delisted and
migrated candidates and records archive gaps. Coverage and observed listing
bounds depend on the archive. The v2 basket still has selection and
survivorship bias and does not represent the complete historical exchange.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import tempfile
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

import numpy as np
import numpy.typing as npt
import polars as pl

DATA_ROOT: Final[Path] = Path("data/crypto_perp_v1")
PIN_PATH: Final[Path] = Path("docs/research/pins/crypto-perp-v1.pin.json")
V2_DATA_ROOT: Final[Path] = Path("data/crypto_perp_v2")
V2_PIN_PATH: Final[Path] = Path("docs/research/pins/crypto-perp-v2.pin.json")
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

V2_ADDITIONAL_LIQUID: Final[tuple[str, ...]] = (
    "BCHUSDT",
    "ETCUSDT",
    "FILUSDT",
    "AAVEUSDT",
    "UNIUSDT",
    "INJUSDT",
    "APTUSDT",
    "TIAUSDT",
    "SEIUSDT",
    "TRXUSDT",
    "XLMUSDT",
    "HBARUSDT",
    "VETUSDT",
    "ALGOUSDT",
    "SANDUSDT",
    "MANAUSDT",
    "AXSUSDT",
    "CRVUSDT",
    "LDOUSDT",
    "RUNEUSDT",
    "SNXUSDT",
    "DYDXUSDT",
    "GRTUSDT",
    "ICPUSDT",
)
V2_HISTORICAL: Final[tuple[str, ...]] = (
    "FTMUSDT",
    "MATICUSDT",
    "WAVESUSDT",
    "EOSUSDT",
    "OMGUSDT",
    "RNDRUSDT",
    "OCEANUSDT",
    "AGIXUSDT",
    "KLAYUSDT",
    "LUNA2USDT",
)
V2_SYMBOLS: Final[tuple[str, ...]] = SYMBOLS + V2_ADDITIONAL_LIQUID + V2_HISTORICAL
V2_START: Final[date] = date(2022, 1, 1)
SURVIVORSHIP_STATUS: Final[str] = "TOP_LIQUID_LISTING_AWARE_BASKET"
V2_SURVIVORSHIP_STATUS: Final[str] = "CURATED_LISTING_AWARE_BASKET_WITH_HISTORICAL_CANDIDATES"
_SYMBOL_RE: Final = re.compile(r"[A-Z0-9]+USDT")
_DISCOVERY_PATH_RE: Final = re.compile(r"(klines_1h|funding)/([A-Z0-9]+USDT)\.discovery\.parquet")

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
    dataset: str = "crypto-perp-v1"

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
    if now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    first_of_this_month = now.astimezone(UTC).date().replace(day=1)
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
    if root.resolve().is_relative_to(V2_DATA_ROOT.resolve()) or any(
        root.glob("*/*.holdout.parquet")
    ):
        raise HoldoutAccessError("legacy sync cannot overwrite sealed partitions")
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
    return _series_entry(
        path.relative_to(root).as_posix(), pl.read_parquet(io.BytesIO(payload)), payload
    )


def _series_entry(relative: str, frame: pl.DataFrame, payload: bytes) -> dict[str, object]:
    return {
        "path": relative,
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
    if root.resolve().is_relative_to(V2_DATA_ROOT.resolve()) or pin_path.exists():
        raise HoldoutAccessError("legacy pinning cannot open an already committed partition")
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


def _delisting_evidence(
    bars: pl.DataFrame,
    funding: pl.DataFrame,
    *,
    months: Sequence[date],
    gaps: set[str],
    symbol: str,
) -> dict[str, object]:
    bar_value: object = bars["ts"].max()
    funding_value: object = funding["ts"].max()
    last_bar = bar_value if isinstance(bar_value, datetime) else None
    last_funding = funding_value if isinstance(funding_value, datetime) else None
    stamps = [stamp for stamp in (last_bar, last_funding) if stamp is not None]
    latest: datetime | None = max(stamps) if stamps else None
    tail = [month for month in months if latest is not None and month > _month(latest.date())]
    absent = [_stamp(month) for month in tail if f"{symbol}:klines:1h:{_stamp(month)}" in gaps]
    flag: bool | None = None
    if latest is not None and latest >= HOLDOUT_START:
        flag, reason, uncertainty = False, "activity_at_or_after_boundary", "observed_activity"
    elif last_bar is not None and len(tail) >= 2 and len(absent) == len(tail):
        flag, reason, uncertainty = True, "observed_end_with_trailing_kline_404s", "provisional"
    else:
        reason, uncertainty = "insufficient_archive_evidence", "unresolved"
    return {
        "delisted_before_holdout": flag,
        "delisting_evidence": {
            "reason": reason,
            "uncertainty": uncertainty,
            "last_kline_utc": _iso(last_bar),
            "last_funding_utc": _iso(last_funding),
            "later_complete_months_requested": len(tail),
            "later_kline_404_months": absent,
        },
    }


def _v2_series(
    items: Sequence[MonthFetch], *, symbol: str, start: date, stop: date
) -> dict[str, pl.DataFrame]:
    series = {
        "klines_1h": _concat(
            [item.bars for item in items if item.bars is not None],
            schema=KLINE_SCHEMA,
            label=f"{symbol}:klines",
        ),
        "funding": _concat(
            [item.settlements for item in items if item.settlements is not None],
            schema=FUNDING_SCHEMA,
            label=f"{symbol}:funding",
        ),
    }
    low = datetime.combine(start, datetime.min.time(), tzinfo=UTC)
    high = datetime.combine(stop, datetime.min.time(), tzinfo=UTC)
    for name, frame in series.items():
        outside = frame.filter(
            pl.col("ts").is_null() | (pl.col("ts") < low) | (pl.col("ts") >= high)
        ).height
        if outside:
            raise DatasetIntegrityError(f"{symbol}:{name}: timestamp outside requested UTC months")
    return series


def _write_v2_partition(frame: pl.DataFrame, *, root: Path, relative: str) -> dict[str, object]:
    if not frame.height:
        return {"path": None, "rows": 0, "sha256": None, "start_utc": None, "end_utc": None}
    buffer = io.BytesIO()
    frame.write_parquet(buffer, compression="zstd", statistics=True)
    payload = buffer.getvalue()
    with (root / relative).open("xb") as handle:
        handle.write(payload)
    return _series_entry(relative, frame, payload)


def _publish_new_pin(pin_path: Path, pin: Mapping[str, object]) -> None:
    pin_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=pin_path.parent, encoding="utf-8") as handle:
        handle.write(json.dumps(pin, indent=2, sort_keys=True) + "\n")
        handle.flush()
        os.link(handle.name, pin_path)


def build_v2_dataset(
    *,
    root: Path = V2_DATA_ROOT,
    pin_path: Path = V2_PIN_PATH,
    symbols: Sequence[str] = V2_SYMBOLS,
    start: date = V2_START,
    now: datetime | None = None,
    fetch: FetchFn = http_fetch,
    workers: int = 6,
) -> dict[str, object]:
    """Build v2 monthly Vision partitions and pin; failed runs leave no pin."""
    root, pin_path = root.resolve(), pin_path.resolve()
    if root.is_relative_to(DATA_ROOT.resolve()) or pin_path.is_relative_to(DATA_ROOT.resolve()):
        raise DatasetError("v2 output paths cannot target the v1 dataset")
    if root.exists() or pin_path.exists():
        raise DatasetError("v2 requires fresh dataset and pin paths")
    wanted = tuple(symbols)
    if (
        not wanted
        or len(set(wanted)) != len(wanted)
        or any(not _SYMBOL_RE.fullmatch(s) for s in wanted)
    ):
        raise ValueError("expected unique USDT-M contract symbols")
    if workers < 1:
        raise ValueError("workers must be positive")
    as_of = now or datetime.now(UTC)
    if as_of.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    as_of = as_of.astimezone(UTC)
    end = last_complete_month(as_of)
    if start.day != 1 or start < DISCOVERY_START.date() or start > end:
        raise ValueError("start must be a complete month from January 2022 onward")
    months = month_range(start, end)
    stop = (end.replace(day=28) + timedelta(days=4)).replace(day=1)
    by_symbol: dict[str, list[MonthFetch]] = {symbol: [] for symbol in wanted}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(_download_month, symbol, month, fetch=fetch)
            for symbol in wanted
            for month in months
        ]
        for future in as_completed(futures):
            item = future.result()
            by_symbol[item.symbol].append(item)
    for items in by_symbol.values():
        items.sort(key=lambda item: item.month)

    gaps = {gap for items in by_symbol.values() for item in items for gap in item.gaps}
    files: dict[str, list[dict[str, object]]] = {"discovery": [], "holdout": []}
    coverage: list[dict[str, object]] = []
    missing: list[str] = []
    root.parent.mkdir(parents=True, exist_ok=True)
    root.mkdir()
    for directory in ("klines_1h", "funding"):
        (root / directory).mkdir()
    for symbol, items in by_symbol.items():
        series = _v2_series(items, symbol=symbol, start=start, stop=stop)
        if not series["klines_1h"].height:
            missing.append(symbol)
        metadata: dict[str, dict[str, dict[str, object]]] = {}
        for name, frame in series.items():
            metadata[name] = {}
            visible, sealed = partition_frame(frame, label=f"{symbol}:{name}")
            for partition, subset in (("discovery", visible), ("holdout", sealed)):
                relative = f"{name}/{symbol}.{partition}.parquet"
                entry = _write_v2_partition(subset, root=root, relative=relative)
                metadata[name][partition] = entry
                if subset.height:
                    files[partition].append(entry)
        first_bar = metadata["klines_1h"]["discovery"]["start_utc"]
        coverage.append(
            {
                "symbol": symbol,
                "listing_utc": first_bar,
                "first_bar_utc": first_bar,
                "first_funding_utc": (metadata["funding"]["discovery"]["start_utc"] or first_bar),
                "series": metadata,
                **_delisting_evidence(
                    series["klines_1h"], series["funding"], months=months, gaps=gaps, symbol=symbol
                ),
            }
        )
    if not any(record["first_bar_utc"] is not None for record in coverage):
        raise DatasetIntegrityError("no discovery klines to pin")
    for entries in files.values():
        entries.sort(key=lambda entry: str(entry["path"]))
    pin: dict[str, object] = {
        "dataset": "crypto-perp-v2",
        "source": BASE_URL,
        "created_utc": as_of.astimezone(UTC).isoformat(timespec="seconds"),
        "partition": {
            "discovery_start": DISCOVERY_START.isoformat(),
            "holdout_start": HOLDOUT_START.isoformat(),
        },
        "survivorship_bias_status": V2_SURVIVORSHIP_STATUS,
        "scope": {
            "interval": "1h",
            "archives": ["klines", "fundingRate"],
            "first_month": _stamp(start),
            "last_month": _stamp(end),
            "requested_symbols": list(wanted),
            "v1_symbols": [s for s in wanted if s in SYMBOLS],
            "additional_liquid_candidates": [s for s in wanted if s in V2_ADDITIONAL_LIQUID],
            "historical_delisted_or_migrated_candidates": [s for s in wanted if s in V2_HISTORICAL],
            "limitations": (
                "Curated selection with residual survivorship bias. Tickers are not joined across "
                "migrations. Provisional delisting requires at least two later closed months of "
                "kline 404s. Archive gaps can mimic delisting; unresolved means evidence "
                "is insufficient."
            ),
        },
        "gaps": sorted(gaps),
        "missing_symbols": missing,
        "coverage": coverage,
        "symbols": [record for record in coverage if record["first_bar_utc"] is not None],
        "disclosure": "Holdout files are excluded from the discovery loader.",
        **{name: {"files": entries, "digest": _digest(entries)} for name, entries in files.items()},
    }
    _publish_new_pin(pin_path, pin)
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


def _open_discovery_relative(root: Path, relative: str) -> bytes:
    """Open one canonical discovery path without following a symlink component."""
    if "\\\\" in relative:
        raise DatasetIntegrityError(f"non-canonical discovery path: {relative!r}")
    parts = relative.split("/")
    if not _DISCOVERY_PATH_RE.fullmatch(relative) or any(part in ("", ".", "..") for part in parts):
        raise DatasetIntegrityError(f"non-canonical discovery path: {relative!r}")
    directory_fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in (*Path(root).absolute().parts[1:], parts[0]):
            next_fd = os.open(
                component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd
            )
            os.close(directory_fd)
            directory_fd = next_fd
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        metadata = os.stat(parts[1], dir_fd=directory_fd, follow_symlinks=False)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise DatasetIntegrityError(
                f"discovery path must be a regular, unlinked file: {relative}"
            )
        file_fd = os.open(parts[1], flags, dir_fd=directory_fd)
        try:
            opened = os.fstat(file_fd)
            if (opened.st_dev, opened.st_ino, opened.st_nlink) != (
                metadata.st_dev,
                metadata.st_ino,
                1,
            ):
                raise DatasetIntegrityError(f"discovery path changed while opening: {relative}")
            payload = Path(f"/proc/self/fd/{file_fd}").read_bytes()
            os.close(file_fd)
            file_fd = -1
            return payload
        finally:
            if file_fd >= 0:
                os.close(file_fd)
    except OSError as exc:
        raise DatasetIntegrityError(
            f"cannot safely open discovery file {relative!r}: {exc}"
        ) from exc
    finally:
        os.close(directory_fd)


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
        if not _DISCOVERY_PATH_RE.fullmatch(relative) or "\\\\" in relative:
            raise DatasetIntegrityError(f"non-canonical discovery path: {relative!r}")
        symbol = Path(relative).name.split(".")[0]
        if wanted is not None and symbol not in wanted:
            continue
        payload = _open_discovery_relative(root, relative)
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
        dataset=_text(pin.get("dataset"), where="pin.dataset"),
    )


def pit_eligibility(
    close: npt.ArrayLike,
    quote_volume: npt.ArrayLike,
    *,
    bar_hours: int,
    min_history_bars: int,
    top_k: int,
    stale_bars: int,
    tradable: npt.NDArray[np.bool_] | None = None,
) -> tuple[npt.NDArray[np.bool_], npt.NDArray[np.bool_]]:
    """Rank eligible contracts at the close of row t for the position at t+1.

    Inputs share a regular bar grid and a fixed symbol-column order. The trailing
    720h window ends at t-1 and requires every close and quote volume. History
    also ends at t-1; a current quote is required to trade. Ties favor earlier columns.
    Staleness starts at stale_bars elapsed grid rows after the last valid close.
    A symbol with no observed close yet is ineligible and has no stale price.
    """
    if bar_hours <= 0 or 720 % bar_hours or min(min_history_bars, top_k, stale_bars) < 1:
        raise ValueError("bar_hours must divide 720 and all thresholds must be positive")
    prices = np.asarray(close, dtype=np.float64)
    volumes = np.asarray(quote_volume, dtype=np.float64)
    if prices.ndim != 2 or prices.shape != volumes.shape:
        raise ValueError("close and quote_volume must have the same (bars, symbols) shape")

    eligible = np.zeros(prices.shape, dtype=np.bool_)
    stale = np.zeros_like(eligible)
    rows, columns = prices.shape
    if not rows or not columns:
        return eligible, stale

    row = np.arange(rows)[:, None]
    valid_close = np.isfinite(prices) & (prices > 0)
    last_close = np.maximum.accumulate(np.where(valid_close, row, -1), axis=0)
    stale = (last_close >= 0) & (row - last_close >= stale_bars)

    window = 720 // bar_hours
    if rows > window:
        valid = valid_close & np.isfinite(volumes) & (volumes >= 0)
        volume_streak = row - np.maximum.accumulate(np.where(valid, -1, row), axis=0)
        close_streak = row - np.maximum.accumulate(np.where(valid_close, -1, row), axis=0)
        ready = (
            (volume_streak[window - 1 : -1] >= window)
            & (close_streak[window - 1 : -1] >= min_history_bars)
            & valid_close[window:]
        )
        if tradable is not None:
            ready &= tradable[window:]
        cumulative = np.vstack(
            (np.zeros((1, columns)), np.cumsum(np.where(valid, volumes, 0), axis=0))
        )
        trailing_volume = cumulative[window:rows] - cumulative[: rows - window]
        rank = np.argsort(np.where(ready, -trailing_volume, np.inf), axis=1, kind="stable")
        top = rank[:, :top_k]
        np.put_along_axis(eligible[window:], top, np.take_along_axis(ready, top, axis=1), axis=1)
    return eligible, stale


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
    "V2_ADDITIONAL_LIQUID",
    "V2_DATA_ROOT",
    "V2_HISTORICAL",
    "V2_PIN_PATH",
    "V2_START",
    "V2_SURVIVORSHIP_STATUS",
    "V2_SYMBOLS",
    "CryptoPanel",
    "DatasetError",
    "DatasetIntegrityError",
    "HoldoutAccessError",
    "build_pin",
    "build_v2_dataset",
    "funding_asof",
    "funding_charged",
    "load_discovery_panel",
    "load_pin",
    "pit_eligibility",
    "resample_klines",
    "sync_dataset",
]
