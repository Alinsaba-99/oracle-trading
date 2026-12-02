"""Build the extended, strictly DISCOVERY-only Binance Vision dataset."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Final
from urllib.parse import urlencode
from xml.etree import ElementTree

import polars as pl

from analytics.research.crypto_dataset import (
    BASE_URL,
    HOLDOUT_START,
    SYMBOLS,
    V2_ADDITIONAL_LIQUID,
    V2_HISTORICAL,
    V2_PIN_PATH,
    V2_SYMBOLS,
    DatasetError,
    DatasetIntegrityError,
    FetchFn,
    _delisting_evidence,
    _digest,
    _download_month,
    _mapping,
    _publish_new_pin,
    _stamp,
    _v2_series,
    _write_v2_partition,
    http_fetch,
    load_pin,
    month_range,
)

V3_NAME: Final = "crypto-perp-v3"
V3_DATA_ROOT: Final = Path("data/crypto_perp_v3")
V3_PIN_PATH: Final = Path("docs/research/pins/crypto-perp-v3.pin.json")
V3_START: Final = date(2020, 10, 1)
V3_EXTRA: Final = (
    "LUNAUSDT",
    "SRMUSDT",
    "SCUSDT",
    "TOMOUSDT",
    "CVCUSDT",
    "BTSUSDT",
    "HNTUSDT",
    "DGBUSDT",
    "FLMUSDT",
    "BLZUSDT",
)
V3_SYMBOLS: Final = V2_SYMBOLS + V3_EXTRA
V3_SURVIVORSHIP_STATUS: Final = "CURATED_PIT_BASKET_RESIDUAL_SELECTION_AND_SURVIVORSHIP_BIAS"
_VISION_INDEX: Final = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/"


def archive_presence(symbol: str, *, fetch: FetchFn = http_fetch) -> dict[str, str | None]:
    """List object keys only. Never fetch post-boundary candles or funding archives."""
    if symbol not in V3_EXTRA:
        raise ValueError("only the ten additional contracts require this metadata probe")
    result: dict[str, str | None] = {}
    for key, branch, suffix, name, boundary in (
        ("monthly_kline", "monthly/klines", "/1h", "1h", HOLDOUT_START.strftime("%Y-%m")),
        ("daily_kline", "daily/klines", "/1h", "1h", HOLDOUT_START.strftime("%Y-%m-%d")),
        (
            "monthly_funding",
            "monthly/fundingRate",
            "",
            "fundingRate",
            HOLDOUT_START.strftime("%Y-%m"),
        ),
    ):
        prefix = f"data/futures/um/{branch}/{symbol}{suffix}/{symbol}-{name}-"
        query = urlencode(
            {"list-type": 2, "prefix": prefix, "start-after": prefix + boundary, "max-keys": 8}
        )
        payload = fetch(f"{_VISION_INDEX}?{query}")
        if payload is None:
            raise DatasetError("Binance Vision metadata index unavailable")
        listing = ElementTree.fromstring(payload)
        if listing.tag.split("}")[-1] != "ListBucketResult":
            raise DatasetError("unexpected Binance Vision index response")
        found = [
            entry.text
            for entry in listing.findall(".//{*}Key")
            if entry.text
            and entry.text.startswith(prefix)
            and entry.text > prefix + boundary
            and entry.text.endswith(".zip")
        ]
        if not found and listing.findtext("{*}IsTruncated") == "true":
            raise DatasetError(f"truncated metadata index without archive evidence: {symbol}:{key}")
        result[key] = min(found).rsplit("/", 1)[-1] if found else None
    return result


def _funding_coverage(bars: pl.DataFrame, funding: pl.DataFrame) -> dict[str, object]:
    active = bars.filter((pl.col("volume") > 0) & (pl.col("quote_volume") > 0))
    monthly = set(funding["ts"].dt.strftime("%Y-%m").unique().to_list())
    epochs = funding.with_columns(pl.col("ts").dt.truncate("1h").alias("hour"))
    # Use the last published interval. Earlier-than-expected settlements may reset it.
    gaps = epochs.filter(pl.col("hour").diff().dt.total_hours() > pl.col("interval_hours").shift(1))
    return {
        "last_positive_volume_bar_utc": active["ts"].max(),
        "active_kline_months_without_funding": sorted(
            set(active["ts"].dt.strftime("%Y-%m").unique().to_list()) - monthly
        ),
        "settlement_intervals_larger_than_last_published_cadence": gaps.height,
    }


def build_v3_dataset(
    *,
    listing_evidence: Mapping[str, Mapping[str, object]],
    root: Path = V3_DATA_ROOT,
    pin_path: Path = V3_PIN_PATH,
    v2_pin: Path = V2_PIN_PATH,
    symbols: Sequence[str] = V3_SYMBOLS,
    fetch: FetchFn = http_fetch,
    workers: int = 12,
    generated: datetime | None = None,
) -> dict[str, object]:
    """Read monthly archives through June 2025 only; publish a fresh pin once."""
    root, pin_path = root.resolve(), pin_path.resolve()
    if root.exists() or pin_path.exists() or v2_pin.resolve() == pin_path:
        raise DatasetError("v3 requires fresh dataset and pin paths")
    if any(
        path.is_relative_to(Path(f"data/crypto_perp_v{i}").resolve())
        for path in (root, pin_path)
        for i in (1, 2)
    ):
        raise DatasetError("v3 cannot write under an existing dataset")
    wanted = tuple(symbols)
    if not wanted or len(set(wanted)) != len(wanted) or set(wanted) - set(V3_SYMBOLS):
        raise ValueError("expected a unique subset of the v3 universe")
    if set(listing_evidence) != set(wanted) & set(V3_EXTRA):
        raise ValueError("listing metadata is required for every additional contract")
    parent = load_pin(pin_path=v2_pin)
    external = _mapping(parent.get("holdout"), where="v2.holdout").get("digest")
    if not isinstance(external, str) or len(external) != 64:
        raise DatasetIntegrityError("missing external v2 metadata commitment")
    months = month_range(V3_START, HOLDOUT_START.date() - timedelta(days=1))
    files: list[dict[str, object]] = []
    coverage: list[dict[str, object]] = []
    gaps: set[str] = set()
    root.mkdir(parents=True)
    for name in ("klines_1h", "funding"):
        (root / name).mkdir()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for symbol in wanted:
            items = list(pool.map(partial(_download_month, symbol, fetch=fetch), months))
            series = _v2_series(items, symbol=symbol, start=V3_START, stop=HOLDOUT_START.date())
            bars, funding = series["klines_1h"], series["funding"]
            if not bars.height or not funding.height:
                raise DatasetIntegrityError(f"{symbol}: both discovery series must be observed")
            if funding.filter(
                pl.col("interval_hours").is_null()
                | (pl.col("interval_hours") < 1)
                | ~pl.col("rate").is_finite()
            ).height:
                raise DatasetIntegrityError(f"{symbol}: invalid funding rate or interval")
            symbol_gaps = {gap for item in items for gap in item.gaps}
            gaps.update(symbol_gaps)
            entries = {
                name: _write_v2_partition(
                    frame, root=root, relative=f"{name}/{symbol}.discovery.parquet"
                )
                for name, frame in series.items()
            }
            files.extend(entries.values())
            funding_audit = _funding_coverage(bars, funding)
            active_end = funding_audit.pop("last_positive_volume_bar_utc")
            coverage.append(
                {
                    "symbol": symbol,
                    "listing_utc": entries["klines_1h"]["start_utc"],
                    "first_bar_utc": entries["klines_1h"]["start_utc"],
                    "first_funding_utc": entries["funding"]["start_utc"],
                    "series": {name: {"discovery": entry} for name, entry in entries.items()},
                    "archive_delisting_inference": _delisting_evidence(
                        bars, funding, months=months, gaps=symbol_gaps, symbol=symbol
                    ),
                    "last_positive_volume_bar_utc": (
                        active_end.isoformat() if isinstance(active_end, datetime) else None
                    ),
                    "funding_coverage": funding_audit,
                    **(
                        {
                            "survivorship_status": listing_evidence[symbol]["status"],
                            "delisted_before_holdout": listing_evidence[symbol][
                                "delisted_before_holdout"
                            ],
                            "post_boundary_listing_metadata": dict(listing_evidence[symbol]),
                        }
                        if symbol in listing_evidence
                        else {}
                    ),
                }
            )
    files.sort(key=lambda entry: str(entry["path"]))
    pin: dict[str, object] = {
        "dataset": V3_NAME,
        "source": BASE_URL,
        "created_utc": (generated or datetime.now(UTC)).isoformat(timespec="seconds"),
        "partition": {
            "discovery_start": f"{V3_START}T00:00:00+00:00",
            "holdout_start": HOLDOUT_START.isoformat(),
        },
        "survivorship_bias_status": V3_SURVIVORSHIP_STATUS,
        "scope": {
            "interval": "1h",
            "archives": ["klines", "fundingRate"],
            "first_month": _stamp(months[0]),
            "last_month": _stamp(months[-1]),
            "requested_symbols": list(wanted),
            "v1_symbols": [s for s in wanted if s in SYMBOLS],
            "additional_liquid_candidates": [s for s in wanted if s in V2_ADDITIONAL_LIQUID],
            "historical_delisted_or_migrated_candidates": [s for s in wanted if s in V2_HISTORICAL],
            "v3_additional_contracts": [s for s in wanted if s in V3_EXTRA],
            "survivorship_evidence": {
                symbol: dict(listing_evidence[symbol]) for symbol in wanted if symbol in V3_EXTRA
            },
            "limitations": (
                "Curated cohort, not exchange-wide. Same-ticker continuations are not assumed. "
                "Positive-volume observations differ from archive presence. Post-boundary metadata "
                "does not drive decisions, eligibility, or portfolio returns."
            ),
        },
        "gaps": sorted(gaps),
        "missing_symbols": [],
        "coverage": coverage,
        "symbols": coverage,
        "discovery": {"files": files, "digest": _digest(files)},
        "external_v2_holdout_commitment_sha256": external,
        "disclosure": "DISCOVERY only; there are no v3 holdout files. The external v2 commitment "
        "is metadata only; it is not a seal or a compatible evaluation universe for v3.",
    }
    _publish_new_pin(pin_path, pin)
    return pin
