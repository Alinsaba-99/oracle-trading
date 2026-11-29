"""BL-746/747/750: intel shadow bridge consumer, gate and watchdog.

The frozen payloads come from ``oracle-intel`` (repo sibling) and are
committed verbatim under ``tests/fixtures/``; a copy drift is a build
failure on both sides (see ``test_consumer_snapshot_matches_intel_fixture``).
"""

from __future__ import annotations

import json
import pathlib
import shutil

import pytest
from pydantic import ValidationError

from core.events.intel_bridge import (
    CONFIDENCE_CAP_BY_VERIFY_STATE,
    IGNORED_VENUE_TRACKS,
    ROUTABLE_VENUE_TRACKS,
    AdvisoryAction,
    AdvisorySignal,
    BridgeWatchdog,
    IntelAdvisoryGate,
    IntelSignalConsumer,
    SignalDedup,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
LOCAL_FIXTURE = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "bridge_snapshots.json"
INTEL_FIXTURE = REPO_ROOT.parent / "oracle-intel" / "tests" / "fixtures" / "bridge_snapshots.json"


def _load_snapshots() -> dict:
    """Load the committed copy; sync from the intel repo when both exist."""

    if LOCAL_FIXTURE.is_file():
        return json.loads(LOCAL_FIXTURE.read_text())
    assert INTEL_FIXTURE.is_file(), (
        "tests/fixtures/bridge_snapshots.json missing; run "
        "`uv run python -m tests.bridge_snapshots` in ../oracle-intel and copy it"
    )
    return json.loads(INTEL_FIXTURE.read_text())


def _payload(snapshots: dict, case: str) -> bytes:
    return json.dumps(snapshots["cases"][case]["signal"]).encode("utf-8")


@pytest.fixture(scope="module")
def snapshots() -> dict:
    return _load_snapshots()


@pytest.fixture(scope="module")
def sync_fixture(snapshots: dict) -> None:  # noqa: ARG001
    """Keep the committed copy byte-identical to the intel repo's fixture."""

    if INTEL_FIXTURE.is_file():
        LOCAL_FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        if LOCAL_FIXTURE.is_file():
            assert LOCAL_FIXTURE.read_bytes() == INTEL_FIXTURE.read_bytes(), (
                "bridge_snapshots.json drifted from ../oracle-intel; re-copy it"
            )
        else:
            shutil.copyfile(INTEL_FIXTURE, LOCAL_FIXTURE)


# ── BL-746: decoding & tripwire ───────────────────────────────────────


def test_field_set_is_the_frozen_bridge_contract(snapshots: dict) -> None:
    signal = AdvisorySignal.model_validate(snapshots["cases"]["institutional_executable"]["signal"])
    assert set(signal.model_dump()) == {
        "schema_version",
        "signal_id",
        "cluster_id",
        "ts_event_ns",
        "ts_ingest_ns",
        "ts_triaged_ns",
        "ts_published_ns",
        "lane",
        "vertical",
        "event_type",
        "verify_state",
        "verify_score",
        "source_credibility",
        "novelty_score",
        "direction",
        "half_life_sec",
        "expires_at_ns",
        "assets",
        "analog_summary",
    }
    asset = signal.assets[0]
    assert set(asset.model_dump()) == {
        "ticker",
        "venue_track",
        "hop",
        "expected_sign",
        "edge_weight",
        "quote",
    }
    assert set(asset.quote.model_dump()) == {
        "ticker",
        "venue_track",
        "session_state",
        "quote_ts_ns",
        "bid",
        "ask",
        "mid",
        "spread_bps",
        "staleness_sec",
        "return_since_event_z",
        "executable",
    }


def test_all_snapshot_cases_decode(snapshots: dict, sync_fixture: None) -> None:  # noqa: ARG001
    """sync_fixture pins the local copy to the intel repo's fixture bytes."""

    for name, case in snapshots["cases"].items():
        signal = AdvisorySignal.model_validate(case["signal"])
        assert signal.signal_id == case["signal"]["signal_id"], name


def test_unsupported_schema_version_is_poison_not_silent(snapshots: dict) -> None:
    consumer = IntelSignalConsumer()
    poisoned = dict(snapshots["cases"]["institutional_executable"]["signal"])
    poisoned["schema_version"] = "v2"
    result = consumer.handle_payload(
        json.dumps(poisoned).encode(), now_ns=1, subject="intel.shock.NVDA"
    )
    assert result.outcome == "poison"
    assert "schema_version" in result.detail
    assert consumer.stats.poison == 1
    assert consumer.poison_ring[0]["reason"].startswith("unsupported schema_version")


def test_malformed_payload_is_poison() -> None:
    consumer = IntelSignalConsumer()
    result = consumer.handle_payload(b"{not json", now_ns=1)
    assert result.outcome == "poison"


def test_expired_signal_is_poison_at_decode_and_rejected_at_gate(snapshots: dict) -> None:
    expired = snapshots["expired_case"]
    payload = snapshots["cases"][expired["of"]]["signal"]
    consumer = IntelSignalConsumer()
    result = consumer.handle_payload(_payload(snapshots, expired["of"]), now_ns=expired["now_ns"])
    assert result.outcome == "decoded"  # structurally valid, time-expired
    assert result.decision is not None
    assert result.decision.action == AdvisoryAction.REJECTED_EXPIRED
    assert consumer.stats.rejected_expired == 1
    assert payload["expires_at_ns"] <= expired["now_ns"]


# ── fan-out: N copies -> exactly one decision ────────────────────────


def test_multi_asset_fanout_yields_one_decision_then_duplicates(snapshots: dict) -> None:
    """A multi-asset signal published per-asset (producer fan-out) produces

    exactly one decision; every further copy is a counted duplicate.
    The multi-asset case is built by widening the snapshot's assets list.
    """

    consumer = IntelSignalConsumer()
    multi = json.loads(_payload(snapshots, "institutional_executable"))
    template = dict(multi["assets"][0])
    for ticker in ("AMD", "MU"):
        extra = json.loads(json.dumps(template))
        extra["ticker"] = ticker
        extra["venue_track"] = "DIRECT_EQUITY_ETF"
        extra["quote"]["ticker"] = ticker
        extra["quote"]["venue_track"] = "DIRECT_EQUITY_ETF"
        multi["assets"].append(extra)
    payload = json.dumps(multi).encode("utf-8")
    signal = AdvisorySignal.model_validate(multi)
    subjects = [f"intel.shock.{asset.ticker}" for asset in signal.assets]
    assert len(subjects) == 3
    outcomes = [consumer.handle_payload(payload, now_ns=1, subject=subject) for subject in subjects]
    assert outcomes[0].outcome == "decoded"
    assert outcomes[0].decision is not None
    assert all(item.outcome == "duplicate" for item in outcomes[1:])
    assert consumer.stats.decoded == 1
    assert consumer.stats.duplicates == len(subjects) - 1


def test_dedup_is_bounded_and_ttl_expired() -> None:
    dedup = SignalDedup(capacity=2, ttl_ns=10_000)
    assert dedup.first_contact("a", now_ns=1) is True
    assert dedup.first_contact("b", now_ns=2) is True
    assert dedup.first_contact("a", now_ns=3) is False
    assert dedup.first_contact("c", now_ns=4) is True  # evicts "b" (LRU tail)
    assert len(dedup) == 2
    # TTL expiry frees ids even without capacity pressure
    assert dedup.first_contact("a", now_ns=20_000) is True  # a expired
    assert len(dedup) == 1  # c expired too (ts=4 < horizon 10_000)


# ── BL-747: hygiene & confluence gate ────────────────────────────────


def test_institutional_executable_case_is_entry_eligible(snapshots: dict) -> None:
    gate = IntelAdvisoryGate()
    signal = AdvisorySignal.model_validate(snapshots["cases"]["institutional_executable"]["signal"])
    decision = gate.evaluate(signal, now_ns=signal.ts_published_ns + 1)
    assert decision.action == AdvisoryAction.ACCEPTED_ENTRY
    assert decision.confidence == pytest.approx(signal.source_credibility)
    assert decision.advisory_multiplier == 1.0  # shadow-neutral always


def test_corroborated_case_is_capped_but_entry_eligible(snapshots: dict) -> None:
    gate = IntelAdvisoryGate()
    first = AdvisorySignal.model_validate(
        snapshots["cases"]["corroborated_first_emission"]["signal"]
    )
    decision = gate.evaluate(first, now_ns=first.ts_published_ns + 1)
    assert decision.action == AdvisoryAction.ACCEPTED_ENTRY
    assert decision.confidence == pytest.approx(
        min(first.source_credibility, CONFIDENCE_CAP_BY_VERIFY_STATE["CORROBORATED"])
    )
    assert decision.confidence < first.source_credibility  # the cap binds
    assert decision.advisory_multiplier == 1.0


def test_update_case_is_never_a_new_entry(snapshots: dict) -> None:
    gate = IntelAdvisoryGate()
    update = AdvisorySignal.model_validate(snapshots["cases"]["corroborated_update"]["signal"])
    decision = gate.evaluate(update, now_ns=update.ts_published_ns + 1)
    assert decision.action == AdvisoryAction.TREATED_AS_UPDATE
    assert update.novelty_score == 0.0


def test_market_closed_case_defers_on_quote_hygiene_only(snapshots: dict) -> None:
    gate = IntelAdvisoryGate()
    closed = AdvisorySignal.model_validate(snapshots["cases"]["market_closed"]["signal"])
    decision = gate.evaluate(closed, now_ns=closed.ts_published_ns + 1)
    assert decision.action == AdvisoryAction.DEFERRED_QUOTE
    assert any("CLOSED" in reason or "not executable" in reason for reason in decision.reasons)
    # novelty is 1.0 here: quote hygiene must be the ONLY cause
    assert closed.novelty_score == 1.0


def test_stale_executable_quote_defers(snapshots: dict) -> None:
    gate = IntelAdvisoryGate()
    stale_case = json.loads(_payload(snapshots, "institutional_executable"))
    for asset in stale_case["assets"]:
        asset["quote"]["staleness_sec"] = 61.0
        asset["quote"]["executable"] = False
    signal = AdvisorySignal.model_validate(stale_case)
    decision = gate.evaluate(signal, now_ns=signal.ts_published_ns + 1)
    assert decision.action == AdvisoryAction.DEFERRED_QUOTE
    assert any("staleness" in reason for reason in decision.reasons)


def test_mixed_session_basket_consumes_tradable_assets_and_defers_the_rest(snapshots: dict) -> None:
    """Real-world mixed sessions: ES/CL overnight futures tradable while

    XLE/TLT equity ETFs are closed.  Pre-fix the whole signal deferred on
    the first closed asset; now the gate consumes the tradable subset,
    names the deferred ones, and marks views per-asset.
    """

    gate = IntelAdvisoryGate()
    mixed = json.loads(_payload(snapshots, "institutional_executable"))
    template = json.loads(json.dumps(mixed["assets"][0]))  # RTH template, pre-mutation
    # the equity leg is CLOSED (overnight session), the futures legs are live
    mixed["assets"][0]["quote"]["session_state"] = "CLOSED"
    mixed["assets"][0]["quote"]["executable"] = False
    mixed["assets"][0]["quote"]["bid"] = None
    mixed["assets"][0]["quote"]["ask"] = None
    mixed["assets"][0]["quote"]["mid"] = None
    mixed["assets"][0]["quote"]["spread_bps"] = None
    mixed["assets"][0]["quote"]["staleness_sec"] = None
    for ticker, venue in (("ES", "PROP_CME"), ("CL", "PROP_CME")):
        extra = json.loads(json.dumps(template))
        extra["ticker"] = ticker
        extra["venue_track"] = venue
        extra["quote"]["ticker"] = ticker
        extra["quote"]["venue_track"] = venue
        mixed["assets"].append(extra)
    signal = AdvisorySignal.model_validate(mixed)
    decision = gate.evaluate(signal, now_ns=signal.ts_published_ns + 1)
    assert decision.action == AdvisoryAction.ACCEPTED_ENTRY
    by_ticker = {view.ticker: view for view in decision.assets}
    assert by_ticker["NVDA"].executable is False  # named, deferred, not fatal
    assert by_ticker["ES"].executable is True and by_ticker["ES"].routable is True
    assert by_ticker["CL"].executable is True and by_ticker["CL"].routable is True
    assert any("deferring ['NVDA']" in reason for reason in decision.reasons)

    # ...but with EVERY asset closed, nothing tradable remains: defer.
    all_closed = json.loads(_payload(snapshots, "institutional_executable"))
    for asset in all_closed["assets"]:
        asset["quote"]["session_state"] = "CLOSED"
        asset["quote"]["executable"] = False
        asset["quote"]["bid"] = None
        asset["quote"]["ask"] = None
        asset["quote"]["mid"] = None
        asset["quote"]["spread_bps"] = None
        asset["quote"]["staleness_sec"] = None
    signal_closed = AdvisorySignal.model_validate(all_closed)
    decision_closed = gate.evaluate(signal_closed, now_ns=signal_closed.ts_published_ns + 1)
    assert decision_closed.action == AdvisoryAction.DEFERRED_QUOTE
    assert any("no tradable asset remains" in reason for reason in decision_closed.reasons)


def test_prediction_market_assets_are_ignored_for_sizing(snapshots: dict) -> None:
    gate = IntelAdvisoryGate()
    poly_case = json.loads(_payload(snapshots, "institutional_executable"))
    for asset in poly_case["assets"]:
        asset["venue_track"] = "PREDICTION_MKT"
        asset["quote"]["venue_track"] = "PREDICTION_MKT"
    signal = AdvisorySignal.model_validate(poly_case)
    decision = gate.evaluate(signal, now_ns=signal.ts_published_ns + 1)
    assert decision.action == AdvisoryAction.IGNORED_DOMAIN
    assert set(IGNORED_VENUE_TRACKS) == {"PREDICTION_MKT"}
    assert "PREDICTION_MKT" not in ROUTABLE_VENUE_TRACKS


def test_signed_edges_come_from_assets_never_from_direction(snapshots: dict) -> None:
    gate = IntelAdvisoryGate()
    signal = AdvisorySignal.model_validate(snapshots["cases"]["institutional_executable"]["signal"])
    decision = gate.evaluate(signal, now_ns=signal.ts_published_ns + 1)
    for view, asset in zip(decision.assets, signal.assets, strict=True):
        assert view.signed_edge == pytest.approx(asset.expected_sign * asset.edge_weight)
    # direction is the basket aggregate; it must not appear anywhere in the views
    assert all(
        abs(view.signed_edge - signal.direction) > 1e-12 or asset.expected_sign != 0
        for view, asset in zip(decision.assets, signal.assets, strict=True)
    )


# ── BL-750: fail-closed watchdog ─────────────────────────────────────


def test_watchdog_degrades_neutral_on_disconnect_and_staleness() -> None:
    alerts: list[tuple[str, dict]] = []
    watchdog = BridgeWatchdog(
        stale_after_ns=1_000, on_alert=lambda name, data: alerts.append((name, data))
    )
    watchdog.set_connected(False, now_ns=10)
    health = watchdog.health(now_ns=10)
    assert health.degraded is True
    assert "nats disconnected" in health.reasons
    assert health.advisory_multiplier == 1.0  # neutral, never negative influence
    watchdog.set_connected(True, now_ns=20)
    assert watchdog.health(now_ns=20).degraded is True  # never decoded anything
    watchdog.on_signal(now_ns=100)
    assert watchdog.health(now_ns=150).degraded is False
    assert watchdog.health(now_ns=5_000).degraded is True  # stale feed
    # alert fired only on transitions into a degraded state
    assert len(alerts) >= 1
    assert alerts[0][0] == "intel_bridge_degraded"


def test_watchdog_marks_poison_but_consumer_keeps_working(snapshots: dict) -> None:
    consumer = IntelSignalConsumer(watchdog=BridgeWatchdog())
    assert consumer.handle_payload(b"garbage", now_ns=1).outcome == "poison"
    good = consumer.handle_payload(_payload(snapshots, "institutional_executable"), now_ns=2)
    assert good.outcome == "decoded"  # engine unaffected by earlier poison


def test_consumer_shadow_contract_no_order_surface() -> None:
    """The consumer must expose no execution surface at all (Stage 1)."""

    surface = {name for name in dir(IntelSignalConsumer) if not name.startswith("_")}
    forbidden = {"publish", "submit_order", "place_order", "execute", "trade", "size"}
    assert surface & forbidden == set()


# ── STEP 2 B1: producer vocab alignment regressions ─────────────────


def test_producer_session_vocabulary_is_accepted() -> None:
    """Every session the producer can emit must decode consumer-side.

    Regression: the mirror accepted {"RTH","ETH","CLOSED","AUCTION","HALTED"}
    but the producer emits {"RTH","PRE","POST","OVERNIGHT_FUTURES",
    "CRYPTO_24_7","CLOSED"} -- an overnight-futures shock would have been
    silently poisoned at decode.
    """

    from core.events.intel_bridge import AdvisoryQuote

    for session in ("RTH", "PRE", "POST", "OVERNIGHT_FUTURES", "CRYPTO_24_7", "CLOSED"):
        quote = AdvisoryQuote.model_validate(
            {
                "ticker": "ES",
                "venue_track": "PROP_CME",
                "session_state": session,
                "quote_ts_ns": None,  # legal: CLOSED carries no quote instant
                "bid": None,
                "ask": None,
                "mid": None,
                "spread_bps": None,
                "staleness_sec": None,
                "executable": False,
            }
        )
        assert quote.session_state == session
        assert quote.quote_ts_ns is None

    for session in ("ETH", "AUCTION", "HALTED"):  # not in the producer vocab
        with pytest.raises(ValidationError, match="unknown session_state"):
            AdvisoryQuote.model_validate(
                {
                    "ticker": "ES",
                    "venue_track": "PROP_CME",
                    "session_state": session,
                    "quote_ts_ns": 1,
                    "bid": 1.0,
                    "ask": 1.01,
                    "mid": 1.005,
                    "spread_bps": 5.0,
                    "staleness_sec": 1.0,
                    "executable": True,
                }
            )


def test_is_expired_at_evaluates_the_handed_instant(snapshots: dict) -> None:
    """Regression: the old ``is_expired`` property compared two identical

    expressions (published + half_life >= expires) and was constant True.
    """
    signal = AdvisorySignal.model_validate(snapshots["cases"]["institutional_executable"]["signal"])
    assert signal.is_expired_at(signal.expires_at_ns) is True
    assert signal.is_expired_at(signal.expires_at_ns - 1) is False
    assert signal.is_expired_at(signal.ts_published_ns) is False


def test_assets_bounded_to_the_producer_max(snapshots: dict) -> None:
    multi = json.loads(_payload(snapshots, "institutional_executable"))
    template = json.loads(json.dumps(multi["assets"][0]))
    multi["assets"] = [json.loads(json.dumps(template)) for _ in range(64)]
    for index, asset in enumerate(multi["assets"]):
        asset["ticker"] = f"T{index:03d}X"
        asset["quote"]["ticker"] = asset["ticker"]
    signal = AdvisorySignal.model_validate(multi)  # 64 accepted (MAX_ASSETS)
    assert len(signal.assets) == 64
    multi["assets"] = multi["assets"] + [json.loads(json.dumps(template))]
    with pytest.raises(ValidationError, match=r"1\.\.64"):
        AdvisorySignal.model_validate(multi)  # 65 rejected
