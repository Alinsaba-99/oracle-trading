"""Contract parity, the observation-only gate and the fail-closed watchdog."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from hashlib import sha256
from pathlib import Path

import pytest
from intel_contracts import (
    SESSION_STATES,
    ContractError,
    ImpactedAsset,
    QuoteSnapshot,
    ShockSignal,
    canonical_bytes,
    closed_quote,
    make_shock_signal,
    quote_from_book,
)
from intel_contracts.vocab import NS_PER_SEC
from msgspec.structs import replace

from intel_bridge.contracts import ReceivedSignal, decode_shock_signal
from intel_bridge.gate import AdvisoryAction, ConfluenceStatus, IntelAdvisoryGate
from intel_bridge.reader import ReaderRoleError, verify_reader
from intel_bridge.watchdog import BridgeHealth, BridgeWatchdog

_ROOT = Path(__file__).resolve().parents[2]
_FIXTURE = _ROOT / "tests/fixtures/bridge_snapshots.json"


def fixture_payload(case: str = "institutional_executable") -> bytes:
    return canonical_bytes(json.loads(_FIXTURE.read_bytes())["cases"][case]["signal"])


@pytest.fixture
def signal() -> ShockSignal:
    return decode_shock_signal(fixture_payload())


def make_signal_at(
    source: ShockSignal,
    assets: list[ImpactedAsset],
    *,
    ts_published_ns: int | None = None,
    half_life_sec: int | None = None,
) -> ShockSignal:
    # Use the actual factory for re-deriving the immutable signal identity.
    return make_shock_signal(
        cluster_id=source.cluster_id,
        ts_event_ns=source.ts_event_ns,
        ts_ingest_ns=source.ts_ingest_ns,
        ts_triaged_ns=source.ts_triaged_ns,
        ts_published_ns=source.ts_published_ns if ts_published_ns is None else ts_published_ns,
        lane=source.lane,
        vertical=source.vertical,
        event_type=source.event_type,
        verify_state=source.verify_state,
        verify_score=source.verify_score,
        source_credibility=source.source_credibility,
        novelty_score=source.novelty_score,
        direction=source.direction,
        half_life_sec=source.half_life_sec if half_life_sec is None else half_life_sec,
        assets=assets,
        analog_summary=source.analog_summary,
        revision=source.revision,
    )


def test_frozen_fixture_matches_companion_if_available() -> None:
    # Wheel CI need not have a sibling checkout, so always verify the frozen hash.
    fixture = _FIXTURE.read_bytes()
    assert sha256(fixture).hexdigest() == (
        "d35af0ac2c4d4812cf62c427b3a303f57f73914f10141c0229d7d89a25190bd6"
    )
    sibling_fixture = _ROOT.parent / "oracle-intel/tests/fixtures/bridge_snapshots.json"
    if sibling_fixture.is_file():
        assert fixture == sibling_fixture.read_bytes()


@pytest.mark.parametrize(
    ("case", "action", "status", "confidence"),
    [
        (
            "institutional_executable",
            AdvisoryAction.ACCEPTED_ENTRY,
            ConfluenceStatus.CONFIRMED_PRIMARY,
            0.95,
        ),
        (
            "corroborated_first_emission",
            AdvisoryAction.REJECTED_CONFLUENCE,
            ConfluenceStatus.UNVERIFIED_CORROBORATION,
            0.5,
        ),
        (
            "corroborated_update",
            AdvisoryAction.TREATED_AS_UPDATE,
            ConfluenceStatus.UNVERIFIED_CORROBORATION,
            0.5,
        ),
        ("market_closed", AdvisoryAction.DEFERRED_QUOTE, ConfluenceStatus.CONFIRMED_PRIMARY, 0.95),
    ],
)
def test_shared_fixture_is_decoded_and_classified(
    case: str, action: AdvisoryAction, status: ConfluenceStatus, confidence: float
) -> None:
    payload = fixture_payload(case)
    signal = decode_shock_signal(payload)
    assert type(signal) is ShockSignal
    assert type(signal.assets[0]) is ImpactedAsset
    assert type(signal.assets[0].quote) is QuoteSnapshot
    assert signal.revision == 1
    assert canonical_bytes(signal) == payload
    now_ns = signal.ts_published_ns + 1
    decision = IntelAdvisoryGate().evaluate(signal, decision_time_ns=now_ns)
    assert decision.action == action
    assert decision.confluence_status == status
    assert decision.confidence == pytest.approx(confidence)
    assert decision.decision_time_ns == now_ns
    assert decision.advisory_multiplier == 1.0
    with pytest.raises(FrozenInstanceError):
        decision.advisory_multiplier = 0.5  # type: ignore[misc]  # Deliberate mutation attempt.
    if case == "market_closed":
        assert all(view.reason == "closed_session" for view in decision.assets)


def test_rumor_has_no_confluence_even_with_a_fresh_price(signal: ShockSignal) -> None:
    rumor = replace(signal, verify_state="UNVERIFIED_RUMOR", verify_score=50.0)
    decision = IntelAdvisoryGate().evaluate(rumor, decision_time_ns=signal.ts_published_ns)
    assert decision.action is AdvisoryAction.REJECTED_CONFLUENCE
    assert decision.confluence_status is ConfluenceStatus.UNVERIFIED_RUMOR
    assert decision.confidence == 0.0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema_version", "v2"),
        ("signal_id", "019a5332-91a0-7333-8000-100000000000"),
        ("ts_triaged_ns", 2**62),
        ("ts_ingest_ns", -1),
        ("expires_at_ns", 2**100),
        ("revision", 2**63),
        ("unknown_field", "future_schema"),
    ],
)
def test_bridge_uses_the_producer_invariants(field: str, value: object) -> None:
    payload = fixture_payload()
    document = json.loads(payload)
    document[field] = value
    with pytest.raises(ContractError):
        decode_shock_signal(canonical_bytes(document))


@pytest.mark.parametrize(
    ("original", "duplicate"),
    [
        (b'"lane":', b'"lane":"L1_STRUCT","lane":'),
        (b'"novelty_score":', rb'"novelty_\u0073core":0,"novelty_score":'),
        (b'"quote":{"ask":', b'"quote":{"ask":0,"ask":'),
        (b'"analog_summary":null', b'"analog_summary":{"count":2,"count":3}'),
    ],
    ids=["same-value", "escaped-key", "nested-quote", "nested-map"],
)
@pytest.mark.parametrize("as_text", [False, True])
def test_bridge_rejects_duplicate_json_keys(
    original: bytes, duplicate: bytes, as_text: bool
) -> None:
    payload = fixture_payload().replace(original, duplicate, 1)
    assert duplicate in payload
    with pytest.raises(ContractError, match="duplicate JSON object key"):
        decode_shock_signal(payload.decode() if as_text else payload)


def test_future_publication_rejected_and_expiry_is_exclusive(signal: ShockSignal) -> None:
    published = signal.ts_published_ns
    asset = signal.assets[0]
    quote = quote_from_book(
        ticker=asset.ticker,
        venue_track=asset.venue_track,
        session_state="RTH",
        quote_ts_ns=published,
        bid=100.0,
        ask=101.0,
        now_ns=published,
    )
    signal = make_signal_at(signal, [replace(asset, quote=quote)], half_life_sec=60)
    gate = IntelAdvisoryGate()
    for when, expected in [
        (published - 1, AdvisoryAction.REJECTED_FUTURE_TIMESTAMP),
        (published, AdvisoryAction.ACCEPTED_ENTRY),
        (signal.expires_at_ns - 1, AdvisoryAction.ACCEPTED_ENTRY),
        (signal.expires_at_ns, AdvisoryAction.REJECTED_EXPIRED),
        (signal.expires_at_ns + 1, AdvisoryAction.REJECTED_EXPIRED),
    ]:
        assert gate.evaluate(signal, decision_time_ns=when).action is expected


def test_future_source_time_is_not_usable_even_if_publication_is_past(signal: ShockSignal) -> None:
    when = signal.ts_published_ns + 1
    # The producer contract allows a bounded source-clock lead over ingest.
    future = replace(signal, ts_event_ns=when + 1)
    assert decode_shock_signal(canonical_bytes(future)) == future
    decision = IntelAdvisoryGate().evaluate(future, decision_time_ns=when)
    assert decision.action is AdvisoryAction.REJECTED_FUTURE_TIMESTAMP
    assert decision.reasons == ("source_event_after_decision",)


def test_valid_wire_signal_outside_postgres_range_is_quarantinable(signal: ShockSignal) -> None:
    # UUIDv7 times can be larger than a signed BIGINT while still valid on wire.
    too_late = make_signal_at(signal, signal.assets, ts_published_ns=2**63 - 1)
    payload = canonical_bytes(too_late)
    assert decode_shock_signal(payload).expires_at_ns > 2**63 - 1
    with pytest.raises(ContractError, match="shock_timestamp_out_of_range"):
        ReceivedSignal.decode(payload, ts_received_ns=1, quote_synthetic=None)


def test_mixed_session_and_signed_asset_edges(signal: ShockSignal) -> None:
    main = signal.assets[0]
    closed = closed_quote(ticker=main.ticker, venue_track=main.venue_track)
    futures = quote_from_book(
        ticker="ES",
        venue_track="PROP_CME",
        session_state="OVERNIGHT_FUTURES",
        quote_ts_ns=signal.ts_published_ns,
        bid=100.0,
        ask=101.0,
        now_ns=signal.ts_published_ns,
    )
    secondary = ImpactedAsset(
        ticker="ES", venue_track="PROP_CME", hop=1, expected_sign=1, edge_weight=0.5, quote=futures
    )
    mixed = make_signal_at(signal, [replace(main, quote=closed), secondary])
    gate = IntelAdvisoryGate()
    decision = gate.evaluate(mixed, decision_time_ns=mixed.ts_published_ns + 1)
    assert decision.action is AdvisoryAction.ACCEPTED_ENTRY
    stale, executable = decision.assets
    assert (stale.ticker, stale.executable, stale.reason) == (main.ticker, False, "closed_session")
    assert executable.routable and executable.executable
    assert executable.signed_edge == 0.5 and executable.signed_edge != mixed.direction


def test_quote_ages_in_transit_and_prediction_asset_does_not_rescue_it(signal: ShockSignal) -> None:
    main = signal.assets[0]
    prediction = quote_from_book(
        ticker="ODDS",
        venue_track="PREDICTION_MKT",
        session_state="CRYPTO_24_7",
        quote_ts_ns=signal.ts_published_ns,
        bid=0.55,
        ask=0.56,
        now_ns=signal.ts_published_ns,
    )
    secondary = replace(main, ticker="ODDS", venue_track="PREDICTION_MKT", quote=prediction)
    mixed = make_signal_at(signal, [main, secondary])
    when = signal.ts_published_ns + 60 * NS_PER_SEC
    gate = IntelAdvisoryGate()
    decision = gate.evaluate(mixed, decision_time_ns=when)
    assert decision.action is AdvisoryAction.DEFERRED_QUOTE
    views = {view.ticker: view for view in decision.assets}
    assert main.quote.executable  # At the producer's different instant.
    assert not views[main.ticker].executable and views[main.ticker].reason == "stale_quote"
    assert views["ODDS"].executable and not views["ODDS"].routable
    only_prediction = make_signal_at(signal, [secondary])
    assert (
        gate.evaluate(only_prediction, decision_time_ns=when).action
        is AdvisoryAction.IGNORED_DOMAIN
    )


@pytest.mark.parametrize("session", SESSION_STATES)
def test_consumer_decodes_all_canonical_sessions(signal: ShockSignal, session: str) -> None:
    asset = signal.assets[0]
    quote = (
        closed_quote(ticker=asset.ticker, venue_track=asset.venue_track)
        if session == "CLOSED"
        else replace(asset.quote, session_state=session)
    )
    signal = make_signal_at(signal, [replace(asset, quote=quote)])
    assert decode_shock_signal(canonical_bytes(signal)) == signal


def test_watchdog_emits_transitions_and_remains_neutral() -> None:
    alerts: list[BridgeHealth] = []
    watchdog = BridgeWatchdog(stale_after_ns=10, on_alert=alerts.append)
    watchdog.set_connected(True, now_ns=0)
    watchdog.on_signal(ts_received_ns=1, now_ns=2)
    assert not watchdog.health(now_ns=9).degraded
    watchdog.tick(now_ns=11)
    watchdog.tick(now_ns=12)
    watchdog.on_database_failure(now_ns=13)
    watchdog.on_poison(now_ns=14)
    watchdog.on_database_recovery(now_ns=15)
    watchdog.set_connected(False, now_ns=16)
    assert [alert.reasons for alert in alerts] == [
        ("no_durable_signal",),
        ("feed_stale",),
        ("feed_stale", "database_unavailable"),
        ("feed_stale", "poison_delivery"),
        ("nats_disconnected", "feed_stale", "poison_delivery"),
    ]
    assert all(health.advisory_multiplier == 1.0 and health.degraded for health in alerts)
    watchdog.set_connected(True, now_ns=17)
    watchdog.on_signal(ts_received_ns=17, now_ns=18)
    assert not watchdog.health(now_ns=18).degraded


@pytest.mark.parametrize("server_result", [False, None, 1, True])
async def test_reader_role_check_fails_closed(server_result: object) -> None:
    class StubConnection:
        async def fetchval(self, query: str) -> object:
            assert "'CONNECT'" in query and "'SELECT'" in query
            assert "r.oid = t.relowner" in query and "'MEMBER'" in query
            assert "'account_snapshots'" in query
            assert "has_table_privilege(r.oid, t.oid, 'INSERT')" in query
            assert "has_any_column_privilege" in query and "transaction_read_only" in query
            return server_result

    if server_result is True:
        await verify_reader(StubConnection())
    else:
        with pytest.raises(ReaderRoleError, match="SELECT-only"):
            await verify_reader(StubConnection())
