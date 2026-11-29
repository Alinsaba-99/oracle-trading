"""BL-748: pre-registered markout harness and intel outcome events.

Runs against the frozen ``bridge_snapshots.json`` from oracle-intel: the
same bytes the consumer tests decode are the bytes measured here.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from core.events.intel_bridge import AdvisorySignal, IntelSignalConsumer
from core.events.intel_markout import (
    HORIZON_NS,
    INTEL_OUTCOME_SUBJECT,
    MarkoutHorizon,
    PricePoint,
    build_outcome_event,
    compute_markouts,
    summarize_markouts,
)

FIXTURE = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "bridge_snapshots.json"


@pytest.fixture(scope="module")
def snapshots() -> dict:
    return json.loads(FIXTURE.read_text())


def _signal(snapshots: dict, case: str) -> AdvisorySignal:
    return AdvisorySignal.model_validate(snapshots["cases"][case]["signal"])


def _prices(*quotes: tuple[str, float, int]) -> list[PricePoint]:
    return [PricePoint(ticker=ticker, price=price, ts_ns=ts_ns) for ticker, price, ts_ns in quotes]


def test_outcome_subject_is_never_an_intel_subject() -> None:
    assert INTEL_OUTCOME_SUBJECT == "oracle.intel.outcome.v1"
    assert not INTEL_OUTCOME_SUBJECT.startswith("intel.")
    assert "INTEL_" not in INTEL_OUTCOME_SUBJECT


def test_outcome_event_builds_from_gate_decision(snapshots: dict) -> None:
    signal = _signal(snapshots, "corroborated_first_emission")
    event = build_outcome_event(
        signal,
        "ACCEPTED_ENTRY",
        confidence=0.5,
        reasons=("CORROBORATED at 75",),
        evaluated_at_ns=signal.ts_published_ns + 5,
    )
    assert event.signal_id == signal.signal_id
    assert event.verify_state == "CORROBORATED"
    assert event.advisory_multiplier == 1.0
    dumped = event.model_dump()
    assert set(dumped) == {
        "schema_version",
        "signal_id",
        "cluster_id",
        "event_type",
        "vertical",
        "verify_state",
        "verify_score",
        "novelty_score",
        "action",
        "confidence",
        "reasons",
        "evaluated_at_ns",
        "advisory_multiplier",
    }


def test_pre_registered_horizons_are_frozen() -> None:
    assert [horizon.value for horizon in MarkoutHorizon] == ["15m", "1h", "4h", "1d", "5d"]
    assert HORIZON_NS[MarkoutHorizon.M15] == 900_000_000_000
    assert HORIZON_NS[MarkoutHorizon.D5] == 5 * 86_400_000_000_000


def test_executable_quote_measures_all_horizons_gross_and_net(snapshots: dict) -> None:
    signal = _signal(snapshots, "institutional_executable")
    quote = signal.assets[0].quote
    published = signal.ts_published_ns
    # prices: flat at t0, +2% from 1h onward
    prices = _prices(
        (quote.ticker, quote.mid, published),
        (quote.ticker, quote.mid * 1.02, published + HORIZON_NS[MarkoutHorizon.M15]),
        (quote.ticker, quote.mid * 1.02, published + HORIZON_NS[MarkoutHorizon.D5]),
    )
    rows = compute_markouts(signal, "ACCEPTED_ENTRY", prices, cost_bps_by_venue={})
    assert len(rows) == 5
    by_horizon = {row.horizon: row for row in rows}
    m15 = by_horizon["15m"]
    assert m15.measured is True
    assert m15.price_t0 == pytest.approx(quote.mid)
    # institutional NVDA shock is bearish (expected_sign -1): +2% move -> -2% markout
    assert m15.gross_return == pytest.approx(-0.02, abs=1e-9)
    assert m15.net_return == pytest.approx(m15.gross_return - 2.0 / 10_000.0, abs=1e-12)
    d5 = by_horizon["5d"]
    assert d5.gross_return == pytest.approx(-0.02, abs=1e-9)
    # every row carries the pre-registration identity for per-lane grouping
    assert all(row.verify_state == "INSTITUTIONAL_CONFIRMED" for row in rows)
    assert all(row.event_type == signal.event_type for row in rows)


def test_closed_quote_rows_are_emitted_unmeasured(snapshots: dict) -> None:
    """Non-executable quote => no price_t0, rows present but unmeasured."""

    signal = _signal(snapshots, "market_closed")
    rows = compute_markouts(signal, "DEFERRED_QUOTE", _prices())
    assert len(rows) == 5
    assert all(row.measured is False for row in rows)
    assert all(row.price_tn is None and row.gross_return is None for row in rows)


def test_missing_future_prices_yield_unmeasured_rows_not_errors(snapshots: dict) -> None:
    signal = _signal(snapshots, "institutional_executable")
    rows = compute_markouts(signal, "ACCEPTED_ENTRY", _prices())
    assert len(rows) == 5
    assert all(row.measured is False for row in rows)
    summary = summarize_markouts(rows)
    assert all(entry["measured"] == 0 for entry in summary.values())


def test_price_selection_is_first_at_or_after_target_no_lookahead(snapshots: dict) -> None:
    signal = _signal(snapshots, "institutional_executable")
    quote = signal.assets[0].quote
    published = signal.ts_published_ns
    # a price BEFORE the 15m target must be ignored (no lookahead)
    prices = _prices(
        (quote.ticker, quote.mid * 9.99, published + 1),  # just after t0, stale vs target
        (quote.ticker, quote.mid * 1.01, published + HORIZON_NS[MarkoutHorizon.M15] + 60 * 10**9),
    )
    rows = compute_markouts(signal, "ACCEPTED_ENTRY", prices, horizons=(MarkoutHorizon.M15,))
    row = rows[0]
    assert row.measured is True
    assert row.price_tn == pytest.approx(quote.mid * 1.01)
    assert row.gross_return == pytest.approx(-0.01, abs=1e-9)


def test_summarize_groups_by_event_type_verify_state_horizon(snapshots: dict) -> None:
    signal = _signal(snapshots, "institutional_executable")
    quote = signal.assets[0].quote
    prices = _prices(
        (quote.ticker, quote.mid * 1.04, signal.ts_published_ns + HORIZON_NS[MarkoutHorizon.H1])
    )
    rows = compute_markouts(signal, "ACCEPTED_ENTRY", prices)
    summary = summarize_markouts(rows)
    assert set(summary) == {
        f"{signal.event_type}|INSTITUTIONAL_CONFIRMED|{h}" for h in ("15m", "1h", "4h", "1d", "5d")
    }
    h1 = summary[f"{signal.event_type}|INSTITUTIONAL_CONFIRMED|1h"]
    assert h1["n"] == 1 and h1["measured"] == 1
    assert h1["gross_mean"] == pytest.approx(-0.04, abs=1e-9)
    assert h1["hit_rate"] == 0.0  # negative markout on a bearish expectation


def test_consumer_to_markout_pipeline_end_to_end_one_event_per_signal_id(snapshots: dict) -> None:
    """Receiving 2+ fan-out copies of the same signal_id must produce

    exactly ONE outcome event and ONE markout set: dedup happens before the
    gate, so the downstream measurement path cannot double-count a signal.
    """

    multi = json.loads(json.dumps(snapshots["cases"]["institutional_executable"]["signal"]))
    template = dict(multi["assets"][0])
    for ticker in ("AMD", "MU"):
        extra = json.loads(json.dumps(template))
        extra["ticker"] = ticker
        extra["quote"]["ticker"] = ticker
        multi["assets"].append(extra)
    payload = json.dumps(multi).encode("utf-8")

    decisions: list[tuple[str, str]] = []
    consumer = IntelSignalConsumer(
        on_decision=lambda s, d: decisions.append((s.signal_id, d.action.value))
    )
    subjects = [f"intel.shock.{t}" for t in ("NVDA", "AMD", "MU")]
    results = [consumer.handle_payload(payload, now_ns=1, subject=subject) for subject in subjects]
    assert [r.outcome for r in results].count("decoded") == 1
    assert len(decisions) == 1  # one decision -> one outcome event downstream

    signal = AdvisorySignal.model_validate(multi)
    quote = signal.assets[0].quote
    published = signal.ts_published_ns
    prices = _prices(
        *[
            (ticker, quote.mid, published + HORIZON_NS[MarkoutHorizon.M15])
            for ticker in ("NVDA", "AMD", "MU")
        ]
    )
    rows = compute_markouts(signal, decisions[0][1], prices)
    assert len(rows) == 15  # 3 assets x 5 horizons, measured exactly once
    assert len({row.signal_id for row in rows}) == 1
    summary = summarize_markouts(rows)
    assert len(summary) == 5  # 3 assets collapse into per-lane buckets


# ── STEP 2 B3: reanchor_t0_from_prices (soak with synthetic quotes) ──


def _synthetic_quoted_signal(snapshots: dict) -> AdvisorySignal:
    """Snapshot signal with a synthetic mid far from the market price."""

    signal = _signal(snapshots, "institutional_executable")
    object.__setattr__(signal.assets[0].quote, "mid", 999.0)  # frozen struct: test seam
    return signal


def test_reanchor_t0_uses_pit_prices_ignoring_synthetic_mid(snapshots: dict) -> None:
    """Soak path: quoteSynthetic=true signals must be measured against the

    real PIT feed at both t0 and tn -- never market-price / synthetic-mid.
    """
    signal = _synthetic_quoted_signal(snapshots)
    quote = signal.assets[0].quote
    published = signal.ts_published_ns
    # real market: 100.0 at t0, 102.0 at 15m (bearish sign -> -2% gross)
    prices = _prices(
        (quote.ticker, 100.0, published - 60 * 10**9),  # before t0: ignored
        (quote.ticker, 100.0, published),  # PIT at t0 -> reanchored base
        (quote.ticker, 102.0, published + HORIZON_NS[MarkoutHorizon.M15]),
    )
    rows = compute_markouts(signal, "ACCEPTED_ENTRY", prices, reanchor_t0_from_prices=True)
    m15 = next(row for row in rows if row.horizon == "15m")
    assert m15.measured is True
    assert m15.price_t0 == pytest.approx(100.0)  # PIT price, NOT 999.0 synthetic
    assert m15.gross_return == pytest.approx(-0.02, abs=1e-9)


def test_reanchor_without_any_pit_price_is_unmeasured(snapshots: dict) -> None:
    """No PIT price for the ticker at all -> measured=False for every

    horizon (never divide by the synthetic 999.0 mid)."""
    signal = _synthetic_quoted_signal(snapshots)
    other = _signal(snapshots, "institutional_executable").assets[0].ticker
    published = signal.ts_published_ns
    # prices exist only for a DIFFERENT ticker; ours has no feed coverage
    prices = _prices(
        ("ZZZZ", 102.0, published), ("ZZZZ", 103.0, published + HORIZON_NS[MarkoutHorizon.M15])
    )
    rows = compute_markouts(signal, "ACCEPTED_ENTRY", prices, reanchor_t0_from_prices=True)
    assert rows
    assert all(row.measured is False for row in rows)
    assert all(row.price_tn is None and row.gross_return is None for row in rows)
    _ = other


def test_reanchor_off_by_default_and_respects_executability(snapshots: dict) -> None:
    """Default stays quote-mid; a CLOSED quote stays unmeasured even with

    real prices around (executability rule outranks data availability)."""
    signal = _signal(snapshots, "institutional_executable")
    quote = signal.assets[0].quote
    published = signal.ts_published_ns
    prices = _prices(
        (quote.ticker, 100.0, published),
        (quote.ticker, 101.0, published + HORIZON_NS[MarkoutHorizon.M15]),
    )
    default_rows = compute_markouts(signal, "ACCEPTED_ENTRY", prices)
    assert next(r for r in default_rows if r.horizon == "15m").price_t0 == pytest.approx(quote.mid)

    closed = _signal(snapshots, "market_closed")
    rows = compute_markouts(closed, "DEFERRED_QUOTE", prices, reanchor_t0_from_prices=True)
    assert all(row.measured is False for row in rows)


def test_reanchor_same_bar_t0_and_tn_is_unmeasured(snapshots: dict) -> None:
    """A daily/empty-feed gap can make t0 and a short horizon select the

    same future bar.  Even with an explicitly unbounded t0 lag policy, that
    is not a real 15m markout and must not become a zero-minus-cost sample.
    """

    signal = _synthetic_quoted_signal(snapshots)
    ticker = signal.assets[0].ticker
    published = signal.ts_published_ns
    future_bar = published + 3600 * 10**9  # first available daily bar
    prices = _prices((ticker, 100.0, future_bar))
    rows = compute_markouts(
        signal,
        "ACCEPTED_ENTRY",
        prices,
        reanchor_t0_from_prices=True,
        max_t0_lag_ns=None,  # isolate the same-bar guard from the lag guard
        horizons=(MarkoutHorizon.M15,),
    )
    row = rows[0]
    assert row.measured is False
    assert row.price_tn is None
    assert row.gross_return is None
    assert row.net_return is None


def test_reanchor_t0_lag_beyond_bound_is_unmeasured(snapshots: dict) -> None:
    """A price_t0 six minutes after publication exceeds the default five

    minute bound: no short-horizon sample may be manufactured from the gap.
    """

    signal = _synthetic_quoted_signal(snapshots)
    ticker = signal.assets[0].ticker
    published = signal.ts_published_ns
    t0 = published + 6 * 60 * 10**9
    tn = published + HORIZON_NS[MarkoutHorizon.M15]
    prices = _prices((ticker, 100.0, t0), (ticker, 101.0, tn))
    rows = compute_markouts(
        signal,
        "ACCEPTED_ENTRY",
        prices,
        reanchor_t0_from_prices=True,
        horizons=(MarkoutHorizon.M15,),
    )
    row = rows[0]
    assert row.measured is False
    assert row.price_t0 == 0.0
    assert row.price_tn is None
    assert row.net_return is None
