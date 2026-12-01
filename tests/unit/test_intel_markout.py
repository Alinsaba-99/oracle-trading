"""BL-748 labels from shared wire fixtures and independent price observations."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import asyncpg
import polars as pl
import pytest
from intel_contracts import ShockSignal, canonical_bytes
from msgspec.structs import replace as replace_wire

from apps.api.services.intel_service import IntelReadService
from intel_bridge.contracts import decode_shock_signal
from intel_bridge.gate import AdvisoryAction, IntelAdvisoryGate
from intel_bridge.markout import (
    DEFAULT_REPORT_PATH,
    HORIZON_NS,
    FunnelPopulation,
    MarkoutDecision,
    MarkoutHorizon,
    MarkoutPolicy,
    MarkoutRow,
    MarkoutView,
    PopulationMember,
    PricePoint,
    compute_markouts,
    evaluate_markouts,
    summarize_markouts,
)
from intel_bridge.price_provenance import PriceObservation, write_prices
from scripts import backfill_intel_intraday_yfinance as backfill
from scripts import eval_intel_shadow_markout as cli
from tests.unit.test_intel_bridge import fixture_payload, make_signal_at
from tests.unit.test_intel_shadow_runner import FakeJetStream, FakeMessage, FakePool, make_runner

HORIZON = MarkoutHorizon.M15
M15 = HORIZON_NS[HORIZON]
MIN = M15 // 15
READ_DSN = "postgresql://reader:synthetic@reader.invalid/paper"
DEFAULT_POLICY = MarkoutPolicy()


def _decision(
    case: str = "institutional_executable", *, synthetic: bool | None = False
) -> MarkoutDecision:
    signal = decode_shock_signal(fixture_payload(case))
    received, decided = signal.ts_published_ns + 2, signal.ts_published_ns + 3
    gate = IntelAdvisoryGate().evaluate(signal, decision_time_ns=decided)
    return MarkoutDecision(
        signal.signal_id,
        signal.revision,
        gate.action,
        signal=signal,
        ts_received_ns=received,
        decision_time_ns=decided,
        quote_synthetic=synthetic,
        gate_assets=gate.assets,
        persisted=True,
        reasons=gate.reasons,
    )


def _point(
    decision: MarkoutDecision, stamp: int, price: float = 100.0, *, asset_index: int = 0
) -> PricePoint:
    asset = decision.assets[asset_index]
    return PricePoint(
        ticker=asset.ticker,
        ts_ns=stamp,
        price=price,
        feed="independent-feed",
        venue="fixture-venue",
        venue_track=asset.venue_track,
        calendar="recorded-calendar-v1",
        session_state="RTH",
        available_at_ns=stamp,
        is_final=True,
        synthetic=False,
        executable=True,
        instrument_id=f"instrument:{asset.ticker}",
    )


def _views(
    decision: MarkoutDecision, points: list[PricePoint], *, policy: MarkoutPolicy = DEFAULT_POLICY
) -> tuple[MarkoutRow, MarkoutRow]:
    study, executable = compute_markouts(decision, points, horizons=(HORIZON,), policy=policy)
    assert (study.view, executable.view) == (MarkoutView.STUDY, MarkoutView.EXECUTABLE)
    return study, executable


async def test_yahoo_pit_refresh_is_measured_in_study_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, record_property: pytest.RecordProperty
) -> None:
    d = _decision()
    assert d.published_ns and d.decision_time_ns
    # A deterministic source fixture, not financial market evidence. It sends
    # the bar *opens* from the provider. Observe each endpoint close promptly.
    base_ns = (d.published_ns // MIN + 1) * MIN
    base = datetime.fromtimestamp(base_ns // 1_000_000_000, tz=UTC)
    batches = iter(
        [
            pl.DataFrame({"Datetime": [base - timedelta(minutes=1)], "close": [100.0]}),
            pl.DataFrame({"Datetime": [base + timedelta(minutes=14)], "close": [102.0]}),
        ]
    )
    clocks = iter([base_ns + 1, base_ns + M15 + 1])

    class FixtureSource:
        async def fetch_history(self, ticker: str, **kwargs: object) -> pl.DataFrame:
            assert ticker == d.assets[0].ticker and kwargs["auto_adjust"] is False
            return next(batches)

    monkeypatch.setattr(backfill, "yfinanceSource", FixtureSource)
    ticker = d.assets[0].ticker
    for _ in range(2):
        result = await backfill.refresh([ticker], ["1m"], tmp_path, "5d", clock_ns=clocks.__next__)
        assert result["ok"] is True
    points = cli.load_price_points(tmp_path / f"{ticker}_1m.parquet", {ticker})
    report = evaluate_markouts([d], points, durable_input=True, horizons=(HORIZON,))
    study, executable = (report[view] for view in ("study", "executable"))
    assert report["status"] == "study_only" and report["total_measured"] == 1
    assert study["measured_rows"] == 1 and executable["measured_rows"] == 0
    [result] = study["rows"]
    assert result["gross_return"] == pytest.approx(-0.02)
    for label, stamp, price in (("t0", base_ns, 100.0), ("tn", base_ns + M15, 102.0)):
        target = d.published_ns + (M15 if label == "tn" else 0)
        assert result[label] == {
            "target_ns": target,
            "effective_ns": stamp,
            "max_lag_ns": 5 * MIN,
            "lag_ns": stamp - target,
            "available_at_ns": stamp + 1,
            "availability_lag_ns": stamp + 1 - target,
            "price": price,
            "feed": "yfinance_intraday",
            "venue": "YAHOO_US_EQUITY_AGGREGATE",
            "venue_track": "DIRECT_EQUITY_ETF",
            "calendar": "US_RTH_EXT_V1",
            "session_state": "RTH",
            "is_final": True,
            "synthetic": False,
            "executable": False,
            "instrument_id": None,
            "reason": None,
        }
    [not_executable] = executable["rows"]
    assert not_executable["absence_reason"] == "non_executable_price_feed"
    assert not_executable["net_return"] is None and not_executable["price_t0"] is None
    assert all(
        item[key] is None
        for item in executable["summary"].values()
        for key in ("gross_mean", "net_mean", "hit_rate", "coverage")
    )
    stages = ("observed", "emitted", "received", "eligible", "measurable", "measured")
    assert [study["funnel"][key]["n"] for key in stages] == [None, None, 1, 1, 1, 1]
    assert [executable["funnel"][key]["n"] for key in stages] == [None, None, 1, 1, 0, 0]
    assert report["survivorship_bias_status"] == "UNVERIFIED_OBSERVED_BASKET_ONLY"
    assert not report["scope"]["cross_universe_comparison_allowed"]
    cutoff = base_ns - d.published_ns - 1
    late, _ = _views(d, points, policy=MarkoutPolicy(max_tn_lag_ns=cutoff))
    assert late.reason == "tn_lag_exceeded" and not late.measured and late.net_return is None
    record_property(
        "yahoo_pit_observation",
        json.dumps(
            {
                "input_scope": "OFFLINE_FIXTURE__NOT_MARKET_EVIDENCE",
                "study_measured": study["measured_rows"],
                "executable_measured": executable["measured_rows"],
                "executable_absence": not_executable["absence_reason"],
                "executable_summary": executable["summary"],
                "study_t0": result["t0"],
                "study_tn": result["tn"],
                "late_tn_absence": late.reason,
                "study_funnel": {stage: study["funnel"][stage]["n"] for stage in stages},
                "executable_funnel": {stage: executable["funnel"][stage]["n"] for stage in stages},
                "survivorship_bias_status": report["survivorship_bias_status"],
            },
            allow_nan=False,
            sort_keys=True,
        ),
    )


def test_pre_registered_horizons_are_frozen() -> None:
    assert [horizon.value for horizon in MarkoutHorizon] == ["15m", "1h", "4h", "1d", "5d"]
    assert M15 == 900_000_000_000
    assert HORIZON_NS[MarkoutHorizon.D5] == 5 * 86_400_000_000_000


def test_study_and_executable_use_distinct_anchors_and_per_endpoint_provenance() -> None:
    d = _decision()
    assert d.signal and d.published_ns and d.decision_time_ns
    publication, decision = d.published_ns, d.decision_time_ns
    opportunity = decision + 3
    points = [
        _point(d, publication),
        _point(d, decision, 110),  # strict inequality for executable
        replace(_point(d, decision + 1, 115), executable=False),
        replace(_point(d, decision + 2, 118), available_at_ns=opportunity),
        _point(d, opportunity, 120),
        _point(d, publication + M15 - 1, 1000),  # before the study target
        _point(d, publication + M15, 102),
        replace(_point(d, opportunity + M15, 126), session_state="POST"),
    ]
    study, executable = _views(d, points)
    assert study.measured and executable.measured
    assert study.gross_return == pytest.approx(-0.02)
    assert executable.gross_return == pytest.approx(-0.05)
    assert executable.net_return == pytest.approx(-0.0502)
    s, e = study.as_dict(), executable.as_dict()
    assert (s["t0_target_ns"], s["t0_effective_ns"], s["tn_target_ns"], s["tn_effective_ns"]) == (
        publication,
        publication,
        publication + M15,
        publication + M15,
    )
    assert (e["t0_target_ns"], e["t0_effective_ns"], e["tn_target_ns"], e["tn_effective_ns"]) == (
        decision,
        opportunity,
        opportunity + M15,
        opportunity + M15,
    )
    assert (s["price_t0"], e["price_t0"], e["price_tn"]) == (100, 120, 126)
    assert e["verify_state"] == "INSTITUTIONAL_CONFIRMED" and e["event_type"] == d.signal.event_type
    assert (e["feed"], e["session_state"], e["bar_final"], e["synthetic_quote"]) == (
        "independent-feed",
        "RTH",
        True,
        False,
    )
    assert executable.tn.as_dict()["session_state"] == "POST"
    assert e["cost_breakdown_bps"] == {"spread": 1.0, "commission": 0.5, "slippage": 0.5}
    assert e["observed_lag_ns"] == {"t0": 3, "tn": 0}
    assert e["max_lag_ns"] == {"t0": 5 * MIN, "tn": 5 * MIN}
    assert e["absence_reason"] is None


def test_all_horizons_and_signed_per_lane_summary() -> None:
    d = _decision()
    assert d.signal and d.published_ns and d.decision_time_ns
    published, opportunity = d.published_ns, d.decision_time_ns + 1
    points = [_point(d, published), _point(d, opportunity)]
    for duration in HORIZON_NS.values():
        points += [_point(d, published + duration, 104), _point(d, opportunity + duration, 104)]
    rows = compute_markouts(d, points)
    assert len(rows) == 2 * len(MarkoutHorizon) and all(row.measured for row in rows)
    for view in MarkoutView:
        summary = summarize_markouts(row for row in rows if row.view == view)
        assert set(summary) == {
            f"{d.signal.event_type}|INSTITUTIONAL_CONFIRMED|{h}" for h in MarkoutHorizon
        }
        assert all(s["n"] == s["measured"] == 1 for s in summary.values())
        assert all(s["gross_mean"] == pytest.approx(-0.04) for s in summary.values())
        assert all(s["hit_rate"] == 0.0 for s in summary.values())  # observed loss
    with pytest.raises(ValueError, match="separately"):
        summarize_markouts(rows)


@pytest.mark.parametrize("delta", [0, 1])
@pytest.mark.parametrize("view", list(MarkoutView))
def test_tn_lag_boundary(delta: int, view: MarkoutView) -> None:
    d = _decision()
    assert d.published_ns and d.decision_time_ns
    start = d.published_ns if view == MarkoutView.STUDY else d.decision_time_ns + 1
    end = start + M15 + 5 + delta
    points = [_point(d, start), _point(d, start + M15 - 1, 999), _point(d, end, 102)]
    rows = _views(d, points, policy=MarkoutPolicy(max_tn_lag_ns=5))
    row = next(row.as_dict() for row in rows if row.view == view)
    assert row["measured"] is (delta == 0)
    assert row["tn_target_ns"] == start + M15 and row["tn_effective_ns"] == end
    assert row["observed_lag_ns"] == {"t0": 0 if view == MarkoutView.STUDY else 1, "tn": 5 + delta}
    assert row["price_tn"] == (None if delta else 102)
    assert row["absence_reason"] == ("tn_lag_exceeded" if delta else None)


@pytest.mark.parametrize("delta", [0, 1])
def test_t0_lag_boundary(delta: int) -> None:
    d = _decision()
    assert d.published_ns
    point = _point(d, d.published_ns + MIN + delta)
    study, _ = _views(
        d, [point, _point(d, d.published_ns + M15)], policy=MarkoutPolicy(max_t0_lag_ns=MIN)
    )
    row = study.as_dict()
    assert row["price_t0"] == (None if delta else point.price)
    assert row["absence_reason"] == ("t0_lag_exceeded" if delta else None)


def test_same_future_bar_cannot_supply_both_endpoints() -> None:
    d = _decision()
    assert d.published_ns
    study, _ = _views(d, [_point(d, d.published_ns + M15)], policy=MarkoutPolicy(max_t0_lag_ns=M15))
    row = study.as_dict()
    assert row["t0_effective_ns"] == row["tn_effective_ns"]
    assert not row["measured"] and row["price_tn"] is None and row["net_return"] is None
    assert row["absence_reason"] == "tn_not_after_t0"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"feed": None}, "missing_price_provenance"),
        ({"session_state": None}, "missing_calendar_or_session"),
        ({"session_state": "CLOSED"}, "closed_price_session"),
        ({"is_final": False}, "bar_not_final"),
        ({"is_final": None}, "missing_bar_finality"),
        ({"synthetic": True}, "synthetic_price"),
        ({"synthetic": None}, "missing_price_provenance"),
        ({"available_at_ns": None}, "missing_price_availability"),
        ({"feed": "unmatched-end-feed"}, "different_price_series"),
    ],
)
def test_unverified_tn_metadata_never_counts(changes: dict, reason: str) -> None:
    d = _decision()
    assert d.published_ns
    start, end = _point(d, d.published_ns), _point(d, d.published_ns + M15, 105)
    study, _ = _views(d, [start, replace(end, **changes)])
    row = study.as_dict()
    assert row["absence_reason"] == reason and row["price_tn"] is None
    assert row["measured"] is False and row["gross_return"] is None
    assert study.tn.as_dict()["feed"] == changes.get("feed", end.feed)
    assert study.tn.as_dict()["is_final"] == changes.get("is_final", end.is_final)


def test_finalization_lag_is_not_backdated() -> None:
    d = _decision()
    assert d.published_ns
    target = d.published_ns + M15
    points = [_point(d, d.published_ns), replace(_point(d, target), available_at_ns=target + 6)]
    study, _ = _views(d, points, policy=MarkoutPolicy(max_tn_lag_ns=5))
    assert study.reason == "tn_lag_exceeded" and study.as_dict()["price_tn"] is None
    assert study.tn.as_dict()["availability_lag_ns"] == 6
    study, _ = _views(d, points, policy=MarkoutPolicy(as_of_ns=target + 5))
    assert study.reason == "price_not_yet_available" and not study.measured


@pytest.mark.parametrize(
    ("case", "synthetic", "reason"),
    [
        ("institutional_executable", True, "synthetic_quote"),
        ("institutional_executable", None, "quote_provenance_unknown"),
        ("market_closed", False, "quote_not_executable"),
    ],
)
def test_only_independent_prices_enter_study_never_rescue_gate(
    case: str, synthetic: bool | None, reason: str
) -> None:
    d = _decision(case, synthetic=synthetic)
    assert d.published_ns and d.decision_time_ns
    op = d.decision_time_ns + 1
    points = [
        _point(d, d.published_ns),
        _point(d, d.published_ns + M15, 102),
        _point(d, op),
        _point(d, op + M15, 102),
    ]
    study, executable = compute_markouts(d, points, horizons=(HORIZON,))[:2]
    assert study.measured and study.as_dict()["price_t0"] == 100
    assert executable.reason == reason and not executable.measured
    assert executable.as_dict()["price_tn"] is None


def test_legacy_bar_labels_and_wrong_ticker_do_not_replace_missing_prices(tmp_path: Path) -> None:
    import pyarrow as pa
    from pyarrow.parquet import write_table

    d = _decision(synthetic=True)
    assert d.published_ns
    ticker = d.assets[0].ticker
    write_table(
        pa.table({"Date": [d.published_ns], "Close": [123.0]}), tmp_path / f"{ticker}_1m.parquet"
    )
    unrelated = replace(_point(d, d.published_ns), ticker="ZZZZ")
    report = evaluate_markouts(
        [d],
        [unrelated, *cli.load_legacy_ohlcv(tmp_path, {ticker})],
        durable_input=True,
        horizons=(HORIZON,),
    )
    assert report["ok"] is False and report["total_measured"] == 0
    assert report["survivorship_bias_status"] == "UNVERIFIED_OBSERVED_BASKET_ONLY"
    assert report["absence_reasons"] == {"missing_price_effective_time": 1, "synthetic_quote": 1}
    for name in ("study", "executable"):
        view = report[name]
        assert view["funnel"]["observed"]["n"] is None
        assert view["funnel"]["emitted"]["ids"] is None
        assert view["funnel"]["received"]["ids"] == [{"signal_id": d.signal_id, "revision": 1}]
        assert view["funnel"]["measured"]["n"] == 0
        assert view["funnel"]["coverage"]["value"] is None
        for bucket in view["summary"].values():
            assert bucket["measured"] == 0
            assert all(
                bucket[k] is None for k in ("gross_mean", "net_mean", "hit_rate", "coverage")
            )


def test_funnel_uses_only_actual_upstream_cohorts() -> None:
    d = _decision()
    assert d.published_ns and d.decision_time_ns
    op = d.decision_time_ns + 1
    points = [
        _point(d, d.published_ns),
        _point(d, d.published_ns + M15),
        _point(d, op),
        _point(d, op + M15),
    ]
    mine = PopulationMember(d.signal_id, d.revision)
    lost = PopulationMember("lost-before-receipt", 1)
    suppressed = PopulationMember("suppressed", 1)
    report = evaluate_markouts(
        [d],
        points,
        durable_input=True,
        horizons=(HORIZON,),
        population=FunnelPopulation((mine, lost, suppressed), (mine, lost), True),
    )
    assert report["ok"] and report["total_measured"] == 2 and report["measured_signals"] == 1
    executable = report["executable"]["funnel"]
    assert [
        executable[s]["n"]
        for s in ("observed", "emitted", "received", "eligible", "measurable", "measured")
    ] == [3, 2, 1, 1, 1, 1]
    assert executable["received"]["denominator"] == 2
    assert executable["absence"]["received"] == {
        "no_persisted_decision_in_window": {
            "ids": [{"signal_id": lost.signal_id, "revision": 1}],
            "n": 1,
        }
    }
    assert executable["absence"]["emitted"]["not_published"]["n"] == 1
    empty = evaluate_markouts([], [], durable_input=True)["study"]["funnel"]
    assert empty["observed"]["n"] is None and empty["received"]["n"] == 0


def test_late_revision_cannot_become_executable_again() -> None:
    d = _decision()
    assert d.signal and d.published_ns and d.decision_time_ns
    op = d.decision_time_ns + 1
    rev2 = replace(d, revision=2, signal=replace_wire(d.signal, revision=2))
    late = replace(d, action=AdvisoryAction.IGNORED_STALE_REVISION, gate_assets=())
    points = [_point(d, d.published_ns), _point(d, op), _point(d, op + M15)]
    report = evaluate_markouts([rev2, late], points, durable_input=True, horizons=(HORIZON,))
    by_revision = {r["revision"]: r for r in report["executable"]["rows"]}
    assert by_revision[1]["absence_reason"] == "stale_revision"
    assert by_revision[2]["measured"] is True
    assert report["executable"]["funnel"]["received"]["n"] == 2
    with pytest.raises(ValueError, match="identities must be unique"):
        evaluate_markouts([d, d], points, durable_input=True)


def _fanout_signal(base: ShockSignal) -> ShockSignal:
    main = base.assets[0]
    return make_signal_at(
        base,
        [
            main,
            *[
                replace_wire(main, ticker=ticker, quote=replace_wire(main.quote, ticker=ticker))
                for ticker in ("AMD", "MU")
            ],
        ],
    )


async def test_fanout_has_one_durable_revision_and_one_report_set() -> None:
    d = _decision()
    assert d.signal and d.published_ns
    wire = _fanout_signal(d.signal)
    trace: list[str] = []
    pool = FakePool(trace)
    data = canonical_bytes(wire)
    messages = [FakeMessage(trace, data, f"intel.shock.{a.ticker}") for a in wire.assets]
    runner = make_runner(FakeJetStream(trace, batches=[messages]), pool, synthetic=False, batch=3)
    assert await runner.start() and len(await runner.poll_once()) == 3
    assert len(pool.decisions) == 1 and all(msg.acked for msg in messages)
    assert trace.index("commit") < trace.index("ack")
    raw = next(iter(pool.decisions.values()))
    parsed = cli.decode_persisted_decision({**raw, "signal_id": str(raw["signal_id"])})
    assert parsed.signal == wire and parsed.revision == 1
    assert parsed.decision_time_ns and parsed.ts_received_ns
    assert parsed.decision_time_ns > parsed.ts_received_ns
    op = parsed.decision_time_ns + 1
    points = [
        _point(parsed, stamp, asset_index=i)
        for i in range(3)
        for stamp in (d.published_ns, op, op + M15)
    ]
    report = evaluate_markouts([parsed], points, durable_input=True, horizons=(HORIZON,))
    assert report["decisions"] == 1 and report["total_measured"] == 6
    assert report["study"]["funnel"]["measured"]["n"] == 1
    assert report["executable"]["measured_rows"] == 3
    assert len(report["summary"]) == 1


def _stored_row(d: MarkoutDecision) -> dict:
    from dataclasses import asdict

    assert d.signal is not None and d.action is not None
    signal = d.signal
    return {
        **{
            key: getattr(signal, key)
            for key in (
                "signal_id",
                "revision",
                "ts_event_ns",
                "ts_ingest_ns",
                "ts_triaged_ns",
                "ts_published_ns",
                "expires_at_ns",
            )
        },
        "ts_received_ns": d.ts_received_ns,
        "decision_time_ns": d.decision_time_ns,
        "action": d.action.value,
        "confluence_status": "CONFIRMED_PRIMARY",
        "confidence": 0.75,
        "advisory_multiplier": 1.0,
        "quote_synthetic": d.quote_synthetic,
        "raw_sha256": "a" * 64,
        "reasons_json": '["persisted_reason"]',
        "assets_json": json.dumps([asdict(g) for g in d.gate_assets]),
        "signal_json": canonical_bytes(signal).decode(),
    }


class _ReaderDouble:
    def __init__(self, row: dict) -> None:
        self.row = row
        self.active = False
        self.terminated = False

    def transaction(self, *, isolation: str, readonly: bool):
        from contextlib import asynccontextmanager

        assert isolation == "repeatable_read" and readonly

        @asynccontextmanager
        async def transaction():
            assert not self.active
            self.active = True
            try:
                yield
            finally:
                self.active = False

        return transaction()

    async def fetchval(self, sql: str) -> bool:
        assert self.active and sql.strip().startswith("WITH")
        assert "transaction_read_only" in sql and "pg_roles" in sql
        return True

    async def fetch(self, sql: str, lo: int | None, hi: int | None) -> list[dict]:
        assert self.active and sql.strip().startswith("SELECT")
        assert lo == self.row["ts_received_ns"] and (hi is not None and hi > lo)
        if "FROM intel_shadow.decisions" in sql:
            return [self.row]
        assert "FROM intel_shadow.quarantine" in sql
        return [{"reason": "invalid_shock_payload", "n": 2}]

    def terminate(self) -> None:
        assert not self.active
        self.terminated = True


def test_postgres_cli_report_is_accepted_by_api_at_default_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    d = _decision()
    # Deliberately store a different verdict than the current gate would compute.
    conn = _ReaderDouble(_stored_row(replace(d, action=AdvisoryAction.DEFERRED_QUOTE)))
    connect = AsyncMock(return_value=conn)
    monkeypatch.setattr(asyncpg, "connect", connect)
    monkeypatch.setenv("ORACLE_PAPER_READ_DSN", READ_DSN)
    monkeypatch.setenv("ORACLE_PAPER_POSTGRES_DSN", "writer-must-not-be-used")
    monkeypatch.chdir(tmp_path)
    assert d.published_ns and d.ts_received_ns
    end_time = d.published_ns + M15
    prices = tmp_path / "independent.parquet"
    write_prices(
        prices,
        [
            PriceObservation(
                d.assets[0].ticker,
                stamp,
                value,
                "independent-feed",
                "fixture-venue",
                "DIRECT_EQUITY_ETF",
                "recorded-calendar-v1",
                "RTH",
                stamp,
                True,
                False,
                True,
            )
            for stamp, value in ((d.published_ns, 100.0), (end_time, 103.0))
        ],
    )
    cutoff = end_time + MIN
    assert (
        cli.main(
            [
                "--prices-parquet",
                str(prices),
                "--since-ns",
                str(d.ts_received_ns),
                "--as-of-ns",
                str(cutoff),
            ]
        )
        == 0
    )
    assert conn.terminated and connect.await_args.kwargs["dsn"] == READ_DSN
    assert connect.await_args.kwargs["server_settings"]["default_transaction_read_only"] == "on"
    output = capsys.readouterr()
    assert output.err == "" and READ_DSN not in output.out
    raw = Path(DEFAULT_REPORT_PATH).read_text()
    assert output.out == raw
    report = json.loads(raw)
    assert report["input"]["decision_source"] == "postgresql"
    assert report["input"]["quarantine_records_by_reason"] == {"invalid_shock_payload": 2}
    assert report["input"]["duplicate_deliveries"] is None
    assert report["total_measured"] == 1 and report["status"] == "study_only"
    row = report["executable"]["rows"][0]
    assert row["action"] == "DEFERRED_QUOTE" and row["decision_reasons"] == ["persisted_reason"]
    assert row["absence_reason"] == "quote_not_executable"
    assert (row["ts_received_ns"], row["decision_time_ns"]) == (
        d.ts_received_ns,
        d.decision_time_ns,
    )
    assert IntelReadService().markout()["status"] == "study_only"
    assert IntelReadService().markout()["report"] == report


@pytest.mark.parametrize(
    "corruption", ["canonical", "revision", "clock", "projection", "multiplier"]
)
def test_invalid_postgres_rows_are_not_repaired(corruption: str) -> None:
    raw = _stored_row(_decision())
    match corruption:
        case "canonical":
            raw["signal_json"] = " " + raw["signal_json"]
        case "revision":
            raw["revision"] = 2
        case "clock":
            raw["decision_time_ns"] = raw["ts_received_ns"] - 1
        case "projection":
            raw["assets_json"] = '[{"ticker":"NVDA","executable":true}]'
        case "multiplier":
            raw["advisory_multiplier"] = 0.5
    with pytest.raises(ValueError):
        cli.decode_persisted_decision(raw)


def test_cli_never_falls_back_to_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ORACLE_PAPER_READ_DSN", raising=False)
    monkeypatch.setenv("ORACLE_PAPER_POSTGRES_DSN", "writer-must-not-be-used")
    connect = AsyncMock(side_effect=AssertionError("must not connect"))
    monkeypatch.setattr(asyncpg, "connect", connect)
    out = tmp_path / "report.json"
    assert cli.main(["--report", str(out)]) == 2
    assert "ORACLE_PAPER_READ_DSN" in capsys.readouterr().err
    assert not out.exists()
    connect.assert_not_awaited()


def test_legacy_jsonl_cli_is_explicit_untrusted_and_does_not_impute_clocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    d = _decision()
    assert d.published_ns and d.assets
    source = tmp_path / "historical.jsonl"
    payload = json.dumps(
        {
            "signal_id": d.signal_id,
            "decision": "ACCEPTED_ENTRY",
            "ts_published_ns": d.published_ns,
            "executables": [{"ticker": d.assets[0].ticker}],
            "ts_received_ns": d.published_ns + 1,
            "decision_time_ns": d.published_ns + 2,
        }
    )
    original = f"{payload}\nnot json\n{payload}\n"
    source.write_text(original)
    connect = AsyncMock(side_effect=AssertionError("must not connect"))
    monkeypatch.setattr(asyncpg, "connect", connect)
    assert (
        cli.main(["--shadow-log", str(source), "--ohlcv-dir", str(tmp_path), "--report", "-"]) == 0
    )
    assert source.read_text() == original
    connect.assert_not_awaited()
    report = json.loads(capsys.readouterr().out)
    assert report["input"]["decision_source"] == "untrusted_legacy_jsonl"
    assert (
        report["input"]["invalid_legacy_lines"]
        == report["input"]["repeated_legacy_identities"]
        == 1
    )
    row = report["study"]["rows"][0]
    assert (
        row["revision"]
        is row["ts_received_ns"]
        is row["decision_time_ns"]
        is row["session_state"]
        is None
    )
    assert row["absence_reason"] == "untrusted_legacy_projection"
    assert report["ok"] is False and report["total_measured"] == 0
    assert report["study"]["funnel"]["received"]["n"] is None
    assert report["study"]["funnel"]["measurable"]["n"] is None
    assert next(iter(report["study"]["summary"].values()))["eligible"] is None
