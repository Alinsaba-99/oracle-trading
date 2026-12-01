"""Canonical independent point-in-time price rows, independent of transport and risk."""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Final

from intel_contracts import SESSION_STATES
from intel_contracts.vocab import TICKER_PATTERN

if TYPE_CHECKING:
    from pyarrow import Schema

YAHOO_INTRADAY_FEED: Final = "yfinance_intraday"
MAX_EPOCH_NS: Final = 2**63 - 1


@dataclass(frozen=True, slots=True)
class PriceObservation:
    ticker: str
    ts_ns: int
    price: float
    feed: str
    venue: str
    venue_track: str
    calendar: str
    session: str
    availability_ns: int
    bar_final: bool
    synthetic: bool
    executable: bool

    def __post_init__(self) -> None:
        if not TICKER_PATTERN.fullmatch(self.ticker):
            raise ValueError("invalid price ticker")
        if (
            type(self.ts_ns) is not int
            or type(self.availability_ns) is not int
            or not 0 <= self.ts_ns <= self.availability_ns <= MAX_EPOCH_NS
        ):
            raise ValueError("price availability cannot precede effective epoch ns")
        if type(self.price) is not float or not math.isfinite(self.price) or self.price <= 0:
            raise ValueError("price must be a positive finite float64")
        if (
            not all(
                text and text == text.strip()
                for text in (self.feed, self.venue, self.venue_track, self.calendar)
            )
            or self.session not in SESSION_STATES
        ):
            raise ValueError("invalid price provenance or session")
        if any(
            type(flag) is not bool for flag in (self.bar_final, self.synthetic, self.executable)
        ):
            raise ValueError("price provenance flags must be boolean")
        if self.feed.casefold() == YAHOO_INTRADAY_FEED and (self.executable or self.synthetic):
            raise ValueError(
                "Yahoo intraday bars are independent study prices, not executable quotes"
            )


def price_schema() -> Schema:
    import pyarrow as pa

    return pa.schema(
        [
            pa.field("ticker", pa.string(), nullable=False),
            pa.field("ts_ns", pa.int64(), nullable=False),
            pa.field("price", pa.float64(), nullable=False),
            pa.field("feed", pa.string(), nullable=False),
            pa.field("venue", pa.string(), nullable=False),
            pa.field("venue_track", pa.string(), nullable=False),
            pa.field("calendar", pa.string(), nullable=False),
            pa.field("session", pa.string(), nullable=False),
            pa.field("availability_ns", pa.int64(), nullable=False),
            pa.field("bar_final", pa.bool_(), nullable=False),
            pa.field("synthetic", pa.bool_(), nullable=False),
            pa.field("executable", pa.bool_(), nullable=False),
        ]
    )


def read_prices(path: Path) -> Iterator[PriceObservation]:
    """Fail on mismatched physical types or null/invalid values, never infer provenance."""
    import msgspec
    from pyarrow.parquet import ParquetFile

    with path.open("rb") as handle:
        parquet = ParquetFile(handle)
        expected = price_schema()
        actual = parquet.schema_arrow
        if len(actual.names) != len(expected.names) or set(actual.names) != set(expected.names):
            raise ValueError("independent prices require the complete PIT price schema")
        for field in expected:
            if actual.field(field.name).type != field.type:
                raise ValueError(f"invalid PIT price column type: {field.name}")
        for batch in parquet.iter_batches():
            for row in batch.to_pylist():
                yield msgspec.convert(row, type=PriceObservation, strict=True)


def write_prices(path: Path, rows: Iterable[PriceObservation]) -> None:
    """Atomically publish a complete schema-validated batch."""
    import pyarrow as pa
    from pyarrow.parquet import write_table

    table = pa.Table.from_pylist([asdict(row) for row in rows], schema=price_schema())
    with NamedTemporaryFile(dir=path.parent, suffix=".parquet", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            write_table(table, handle)
            handle.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
