"""Offline input checks for one proposed SPY turn-of-month window.

No file reads, P&L, orders or gate verdicts. The caller supplies two complete
local months as pinned JSON bytes, not an open data feed. A point-in-time
calendar determines the schedule; execution observations never determine it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from zoneinfo import ZoneInfo

_NEW_YORK = ZoneInfo("America/New_York")
_DECISION_LEAD = timedelta(minutes=5)


class PreflightError(ValueError):
    """The supplied snapshots cannot support the proposed schedule."""


@dataclass(frozen=True)
class SeasonalWindow:
    """Opening boundaries and the six session dates held until the exit open."""

    entry_at: datetime
    exit_at: datetime
    entry_decision_at: datetime
    exit_decision_at: datetime
    long_sessions: tuple[date, ...]
    calendar_sha256: str
    quotes_sha256: str


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PreflightError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _fields(value: object, names: str, label: str) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) != set(names.split()):
        raise PreflightError(f"{label}: required fields are {names}")
    return value


def _snapshot(payload: bytes, pin: str, names: str, label: str) -> dict[str, object]:
    if sha256(payload).hexdigest() != pin:
        raise PreflightError(f"{label} SHA-256 mismatch")
    try:
        parsed: object = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PreflightError(f"{label}: invalid UTF-8 JSON") from exc
    result = _fields(parsed, names, label)
    for key in ("source", "version"):
        value = result[key]
        if not isinstance(value, str) or not value.strip():
            raise PreflightError(f"{label}: nonempty {key} required")
    return result


def _items(value: object, label: str) -> list[object]:
    if not isinstance(value, list):
        raise PreflightError(f"{label}: expected a list")
    return value


def _day(value: object) -> date:
    message = "Session date must be YYYY-MM-DD"
    if not isinstance(value, str):
        raise PreflightError(message)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise PreflightError(message) from exc
    if parsed.isoformat() != value:
        raise PreflightError(message)
    return parsed


def _utc(value: datetime, label: str) -> datetime:
    if value.utcoffset() is None:
        raise PreflightError(f"{label}: explicit timezone required")
    return value.astimezone(UTC)


def _stamp(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise PreflightError(f"{label}: ISO timestamp required")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise PreflightError(f"{label}: invalid ISO timestamp") from exc
    return _utc(parsed, label)


def _next_month(month: date) -> date:
    if month.month == 12:
        return date(month.year + 1, 1, 1)
    return month.replace(month=month.month + 1)


def _calendar_opens(calendar: dict[str, object], start: date, stop: date) -> dict[date, datetime]:
    if calendar["market"] != "ARCX":
        raise PreflightError("SPY requires an explicit ARCX cash-session calendar")
    published = _stamp(calendar["published_at"], "calendar published_at")
    available = _stamp(calendar["available_at"], "calendar available_at")
    if published > available:
        raise PreflightError("Calendar is available before publication")

    seen: set[date] = set()
    opens: dict[date, datetime] = {}
    for item in _items(calendar["days"], "calendar days"):
        row = _fields(item, "date opens_at", "calendar day")
        day = _day(row["date"])
        if day in seen:
            raise PreflightError(f"Duplicate calendar day: {day}")
        seen.add(day)
        if row["opens_at"] is not None:
            opening = _stamp(row["opens_at"], "calendar opens_at")
            if opening.astimezone(_NEW_YORK).date() != day:
                raise PreflightError(f"Calendar opening is not on local session date {day}")
            opens[day] = opening

    expected = {start + timedelta(days=i) for i in range((stop - start).days)}
    if seen != expected:
        raise PreflightError("Calendar gap or out-of-scope day: supply both complete local months")
    if not opens or available > min(opens.values()) - _DECISION_LEAD:
        raise PreflightError("Calendar must be known by the first pre-open decision")
    return opens


def _validate_quotes(
    quotes: dict[str, object], opens: dict[date, datetime], cutoff: datetime
) -> None:
    if (
        quotes["symbol"] != "SPY"
        or quotes["currency"] != "USD"
        or quotes["price_basis"] != "raw_unadjusted_open"
    ):
        raise PreflightError("Expected SPY USD raw unadjusted opening quotes")

    seen: set[date] = set()
    for item in _items(quotes["quotes"], "opening quotes"):
        row = _fields(item, "date open event_at published_at available_at", "opening quote")
        day = _day(row["date"])
        if day in seen:
            raise PreflightError(f"Duplicate opening quote: {day}")
        seen.add(day)
        opening = opens.get(day)
        if opening is None:
            raise PreflightError(f"Opening quote on closed or out-of-scope day: {day}")
        event = _stamp(row["event_at"], "quote event_at")
        published = _stamp(row["published_at"], "quote published_at")
        available = _stamp(row["available_at"], "quote available_at")
        if event != opening or not event <= published <= available <= cutoff:
            raise PreflightError(f"Invalid quote PIT chronology for {day}")
        price = row["open"]
        if not isinstance(price, str):
            raise PreflightError(f"Opening price must be a decimal string: {day}")
        try:
            amount = Decimal(price)
        except InvalidOperation as exc:
            raise PreflightError(f"Invalid opening price for {day}") from exc
        if not amount.is_finite() or amount <= 0:
            raise PreflightError(f"Opening price must be finite and positive: {day}")

    if seen != opens.keys():
        raise PreflightError("Opening quote gap against pinned calendar")


def preflight_window(
    *,
    calendar_bytes: bytes,
    calendar_sha256: str,
    quotes_bytes: bytes,
    quotes_sha256: str,
    entry_month: date,
    quote_cutoff: datetime,
) -> SeasonalWindow:
    """Validate two snapshots and derive the fixed last-2/first-4 schedule.

    `entry_month` is the first local day of the entry month. Every calendar
    date in that and the following month must be explicit (closed = null),
    with exactly one raw opening observation per open session. The calendar
    vintage is required five minutes before the earliest open in scope;
    `quote_cutoff` is the later audit cutoff for outcomes, NOT a signal input.
    Pins must come from the caller's independent snapshot inventory. Digests
    and declared provenance are not proof of source authenticity.
    """
    if isinstance(entry_month, datetime) or entry_month.day != 1:
        raise PreflightError("entry_month must be the first date of a local month")
    try:
        next_month = _next_month(entry_month)
        stop = _next_month(next_month)
    except ValueError as exc:
        raise PreflightError("entry_month must allow two complete local months") from exc
    calendar = _snapshot(
        calendar_bytes,
        calendar_sha256,
        "market source version published_at available_at days",
        "calendar",
    )
    quotes = _snapshot(
        quotes_bytes, quotes_sha256, "symbol currency price_basis source version quotes", "quotes"
    )
    opens = _calendar_opens(calendar, entry_month, stop)
    before = sorted(day for day in opens if day < next_month)
    after = sorted(day for day in opens if day >= next_month)
    if len(before) < 2 or len(after) < 5:
        raise PreflightError("The schedule requires at least two entry and five following sessions")
    _validate_quotes(quotes, opens, _utc(quote_cutoff, "quote_cutoff"))
    entry_at, exit_at = opens[before[-2]], opens[after[4]]
    return SeasonalWindow(
        entry_at=entry_at,
        exit_at=exit_at,
        entry_decision_at=entry_at - _DECISION_LEAD,
        exit_decision_at=exit_at - _DECISION_LEAD,
        long_sessions=tuple(before[-2:] + after[:4]),
        calendar_sha256=calendar_sha256,
        quotes_sha256=quotes_sha256,
    )
