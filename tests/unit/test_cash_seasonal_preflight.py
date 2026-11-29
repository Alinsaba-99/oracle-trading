"""Only synthetic dates, calendars and prices; no qualification data are read."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from typing import Literal
from zoneinfo import ZoneInfo

import pytest

from analytics.research.factory.cash_seasonal_preflight import (
    PreflightError,
    SeasonalWindow,
    preflight_window,
)

_START = date(2028, 12, 1)
_END = date(2029, 2, 1)
_NY = ZoneInfo("America/New_York")
_CUTOFF = datetime(2029, 2, 2, tzinfo=UTC)


def _open(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 9, 30, tzinfo=_NY).astimezone(UTC)


@dataclass
class Snapshots:
    days: list[dict[str, str | None]]
    rows: list[dict[str, str]]
    calendar: dict[str, object]
    quotes: dict[str, object]

    def validate(self, *, bad_pin: Literal["calendar", "quotes"] | None = None) -> SeasonalWindow:
        calendar_bytes = json.dumps(self.calendar).encode()
        quotes_bytes = json.dumps(self.quotes).encode()
        calendar_pin = "0" * 64 if bad_pin == "calendar" else sha256(calendar_bytes).hexdigest()
        quotes_pin = "0" * 64 if bad_pin == "quotes" else sha256(quotes_bytes).hexdigest()
        return preflight_window(
            calendar_bytes=calendar_bytes,
            calendar_sha256=calendar_pin,
            quotes_bytes=quotes_bytes,
            quotes_sha256=quotes_pin,
            entry_month=_START,
            quote_cutoff=_CUTOFF,
        )


@pytest.fixture
def snapshots() -> Snapshots:
    # Invented extra closure Jan 3 distinguishes explicit sessions from weekdays.
    closed = {date(2028, 12, 25), date(2029, 1, 1), date(2029, 1, 3)}
    days: list[dict[str, str | None]] = []
    rows: list[dict[str, str]] = []
    for offset in range((_END - _START).days):
        day = _START + timedelta(days=offset)
        opening = _open(day) if day.weekday() < 5 and day not in closed else None
        days.append({"date": day.isoformat(), "opens_at": opening.isoformat() if opening else None})
        if opening is not None:
            rows.append(
                {
                    "date": day.isoformat(),
                    "open": "100.00",
                    "event_at": opening.isoformat(),
                    "published_at": opening.isoformat(),
                    "available_at": (opening + timedelta(seconds=1)).isoformat(),
                }
            )
    return Snapshots(
        days=days,
        rows=rows,
        calendar={
            "market": "ARCX",
            "source": "synthetic calendar",
            "version": "calendar-v1",
            "published_at": "2028-11-21T12:00:00Z",
            "available_at": "2028-11-21T12:00:00Z",
            "days": days,
        },
        quotes={
            "symbol": "SPY",
            "currency": "USD",
            "price_basis": "raw_unadjusted_open",
            "source": "synthetic prices",
            "version": "quotes-v1",
            "quotes": rows,
        },
    )


def test_exact_last_two_and_first_four_sessions_over_year_boundary(snapshots: Snapshots) -> None:
    result = snapshots.validate()
    assert result.long_sessions == (
        date(2028, 12, 28),
        date(2028, 12, 29),
        date(2029, 1, 2),
        date(2029, 1, 4),
        date(2029, 1, 5),
        date(2029, 1, 8),
    )
    assert result.entry_at == datetime(2028, 12, 28, 14, 30, tzinfo=UTC)
    assert result.exit_at == datetime(2029, 1, 9, 14, 30, tzinfo=UTC)
    assert result.entry_decision_at == result.entry_at - timedelta(minutes=5)
    assert result.exit_decision_at == result.exit_at - timedelta(minutes=5)
    assert result.calendar_sha256 == sha256(json.dumps(snapshots.calendar).encode()).hexdigest()
    assert result.quotes_sha256 == sha256(json.dumps(snapshots.quotes).encode()).hexdigest()


def test_quote_values_and_row_order_cannot_change_a_calendar_signal(snapshots: Snapshots) -> None:
    first = snapshots.validate()
    for i, row in enumerate(snapshots.rows):
        row["open"] = f"{150 + i}.01"
    snapshots.rows.reverse()
    second = snapshots.validate()
    assert first.quotes_sha256 != second.quotes_sha256
    assert (first.entry_at, first.exit_at, first.long_sessions) == (
        second.entry_at,
        second.exit_at,
        second.long_sessions,
    )


@pytest.mark.parametrize("asset", ["calendar", "quotes"])
def test_rejects_digest_mismatch(
    snapshots: Snapshots, asset: Literal["calendar", "quotes"]
) -> None:
    with pytest.raises(PreflightError, match=rf"{asset} SHA-256 mismatch"):
        snapshots.validate(bad_pin=asset)


@pytest.mark.parametrize("field", ["published_at", "available_at", "source", "version"])
def test_rejects_missing_calendar_provenance(snapshots: Snapshots, field: str) -> None:
    del snapshots.calendar[field]
    with pytest.raises(PreflightError, match="calendar: required fields"):
        snapshots.validate()


def test_rejects_calendar_not_yet_known_at_first_decision(snapshots: Snapshots) -> None:
    snapshots.calendar["available_at"] = "2028-12-01T14:26:00Z"
    with pytest.raises(PreflightError, match="first pre-open decision"):
        snapshots.validate()


def test_accepts_calendar_known_exactly_at_first_decision(snapshots: Snapshots) -> None:
    snapshots.calendar["available_at"] = "2028-12-01T14:25:00Z"
    assert snapshots.validate().entry_at == _open(date(2028, 12, 28))


def test_rejects_missing_closed_date_and_duplicate_date(snapshots: Snapshots) -> None:
    missing = snapshots.days.pop(1)
    assert missing["opens_at"] is None
    with pytest.raises(PreflightError, match="Calendar gap"):
        snapshots.validate()
    snapshots.days.append(missing)
    snapshots.days.append(missing.copy())
    with pytest.raises(PreflightError, match="Duplicate calendar day"):
        snapshots.validate()


def test_rejects_calendar_open_not_on_local_session_date(snapshots: Snapshots) -> None:
    snapshots.days[0]["opens_at"] = "2028-12-01T00:00:00Z"
    with pytest.raises(PreflightError, match="not on local session date"):
        snapshots.validate()


def test_rejects_gap_and_duplicate_open(snapshots: Snapshots) -> None:
    missing = snapshots.rows.pop(0)
    with pytest.raises(PreflightError, match="Opening quote gap"):
        snapshots.validate()
    snapshots.rows.extend((missing, missing.copy()))
    with pytest.raises(PreflightError, match="Duplicate opening quote"):
        snapshots.validate()


def test_rejects_extra_quote_on_closed_session(snapshots: Snapshots) -> None:
    snapshots.rows.append({**snapshots.rows[0], "date": "2028-12-02"})
    with pytest.raises(PreflightError, match="closed or out-of-scope"):
        snapshots.validate()


@pytest.mark.parametrize("basis", ["adjusted_open", "total_return", None])
def test_rejects_non_execution_price_series(snapshots: Snapshots, basis: str | None) -> None:
    snapshots.quotes["price_basis"] = basis
    with pytest.raises(PreflightError, match="raw unadjusted"):
        snapshots.validate()


@pytest.mark.parametrize("field", ["event_at", "published_at", "available_at"])
def test_rejects_missing_quote_pit_metadata(snapshots: Snapshots, field: str) -> None:
    del snapshots.rows[0][field]
    with pytest.raises(PreflightError, match="opening quote: required fields"):
        snapshots.validate()


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("event_at", "2028-12-01T14:31:00Z", "PIT chronology"),
        ("published_at", "2028-12-01T14:29:59Z", "PIT chronology"),
        ("available_at", "2028-12-01T14:29:59Z", "PIT chronology"),
        ("available_at", "2029-02-02T00:00:01Z", "PIT chronology"),
        ("available_at", "2028-12-01T14:30:01", "explicit timezone"),
        ("open", "NaN", "finite and positive"),
        ("open", "0.00", "finite and positive"),
    ],
)
def test_rejects_bad_quote_chronology_or_values(
    snapshots: Snapshots, field: str, value: str, reason: str
) -> None:
    snapshots.rows[0][field] = value
    with pytest.raises(PreflightError, match=reason):
        snapshots.validate()


def test_duplicate_json_keys_are_not_silently_overwritten(snapshots: Snapshots) -> None:
    calendar_bytes = json.dumps(snapshots.calendar).encode()
    quotes_bytes = (
        json.dumps(snapshots.quotes)
        .encode()
        .replace(b'"open": "100.00"', b'"open": "1.25", "open": "100.00"', 1)
    )
    with pytest.raises(PreflightError, match="Duplicate JSON key: open"):
        preflight_window(
            calendar_bytes=calendar_bytes,
            calendar_sha256=sha256(calendar_bytes).hexdigest(),
            quotes_bytes=quotes_bytes,
            quotes_sha256=sha256(quotes_bytes).hexdigest(),
            entry_month=_START,
            quote_cutoff=_CUTOFF,
        )
