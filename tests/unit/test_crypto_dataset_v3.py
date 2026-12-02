"""Offline contract tests for the extended DISCOVERY-only dataset and runner."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pytest

from analytics.research.crypto_dataset import (
    HOLDOUT_START,
    DatasetError,
    funding_url,
    load_discovery_panel,
)
from analytics.research.crypto_dataset_v3 import V3_START, archive_presence, build_v3_dataset
from analytics.research.crypto_families import funding_observed
from analytics.research.loop import (
    EnsembleSpec,
    ICReport,
    VariantResult,
    _ensemble_legs,
    simulate_crypto,
)
from tests.unit.test_crypto_dataset_causality import _fetch_for
from tests.unit.test_crypto_pit_simulation import _fixture


def test_v3_build_never_requests_july_and_records_the_funding_miss(tmp_path: Path) -> None:
    june = date(2025, 6, 1)
    symbol = "ICPUSDT"
    fetch_fixture = _fetch_for({symbol: (V3_START, june)})
    seen: set[str] = set()

    def fetch(url: str) -> bytes | None:
        stamp = url.rsplit("-", 2)[-2:]  # YYYY, MM.zip
        archive_month = date(int(stamp[0]), int(stamp[1][:2]), 1)
        assert V3_START <= archive_month < HOLDOUT_START.date()
        seen.add(url)
        return None if url == funding_url(symbol, V3_START) else fetch_fixture(url)

    parent = tmp_path / "v2.pin.json"
    parent.write_text('{"holdout":{"digest":"' + "a" * 64 + '"}}')
    root, pin_path = tmp_path / "v3", tmp_path / "v3.pin.json"
    evidence: Mapping[str, Mapping[str, object]] = {}
    pin = build_v3_dataset(
        root=root,
        pin_path=pin_path,
        v2_pin=parent,
        listing_evidence=evidence,
        symbols=(symbol,),
        fetch=fetch,
        workers=1,
    )
    assert len(seen) == 114
    assert "holdout" not in pin and not list(root.rglob("*.holdout.parquet"))
    panel = load_discovery_panel(root=root, pin_path=pin_path)
    assert panel.dataset == "crypto-perp-v3"
    assert panel.bars["ts"].min() == datetime(2020, 10, 1, tzinfo=UTC)
    assert panel.funding.height == 3
    assert isinstance(pin["gaps"], list) and "ICPUSDT:fundingRate:2020-10" in pin["gaps"]
    with pytest.raises(DatasetError, match="requires fresh"):
        build_v3_dataset(root=root, pin_path=pin_path, v2_pin=parent, listing_evidence=evidence)


def test_post_cutoff_probe_uses_listing_index_only() -> None:
    def fetch(url: str) -> bytes:
        parts = urlsplit(url)
        assert parts.netloc == "s3-ap-northeast-1.amazonaws.com"
        assert parts.path == "/data.binance.vision/"
        query = parse_qs(parts.query)
        assert query["list-type"] == ["2"]
        start = query["start-after"][0]
        body = f"<Contents><Key>{start}.zip</Key></Contents>"
        return f"<ListBucketResult>{body}</ListBucketResult>".encode()

    assert archive_presence("LUNAUSDT", fetch=fetch) == {
        "monthly_kline": "LUNAUSDT-1h-2025-07.zip",
        "daily_kline": "LUNAUSDT-1h-2025-07-01.zip",
        "monthly_funding": "LUNAUSDT-fundingRate-2025-07.zip",
    }


def test_missing_funding_recovery_does_not_change_prefix() -> None:
    stamps = np.arange(0, 32, 4).astype("datetime64[h]")
    observed = funding_observed(
        stamps=stamps,
        settlement_hours=np.array([0, 8, 24]),
        intervals=np.array([8, 8, 8]),
        bar_hours=4,
    )
    earlier = funding_observed(
        stamps=stamps[:6],
        settlement_hours=np.array([0, 8]),
        intervals=np.array([8, 8]),
        bar_hours=4,
    )
    assert earlier.tolist() == [True, True, True, True, False, False]
    np.testing.assert_array_equal(observed[:6], earlier)
    assert observed[6:].all()


def test_held_funding_gap_is_unobserved_and_blocks_future_positions() -> None:
    features, spec, target = _fixture()
    known = np.ones_like(features.close, dtype=bool)
    known[212:220, 0] = False
    observed = simulate_crypto(
        features=replace(features, funding_known=known),
        spec=spec,
        weights=target,
        cost=spec.cost_model_base,
    )
    assert observed.weights[211, 0] != 0
    assert np.isnan(observed.net[211])
    assert observed.weights[212, 0] == 0
    assert observed.funding_unobserved_held_bars == 1
    assert observed.costs[212] > 0


def test_ensemble_selects_one_stage_one_passer_per_family() -> None:
    features, spec, target = _fixture()
    sim = simulate_crypto(features=features, spec=spec, weights=target, cost=spec.cost_model_base)
    sim = replace(sim, net=np.linspace(-0.02, 0.03, sim.net.size))
    candidate = spec.model_copy(update={"family": "ts_mom_cs", "hypothesis_id": "S4-M2"})
    ic = ICReport(8, 0.1, None, None, None, 3.0, True)
    row = VariantResult(candidate, {}, ic, sim, sim, "STAGED", (), None, None)
    tied = replace(row, spec=candidate.model_copy(update={"hypothesis_id": "S4-M1"}))
    failed = replace(
        row, spec=candidate.model_copy(update={"family": "vol_breakout_cs"}), verdict="REJECTED_IC"
    )
    ens = EnsembleSpec(ensemble_id="S4-ENS", selection="best_2x_sharpe_per_stage1_family")
    assert [
        leg.result.spec.hypothesis_id
        for leg in _ensemble_legs(ens, (row, tied, failed))["ts_mom_cs"]
    ] == ["S4-M1"]
    assert "vol_breakout_cs" not in _ensemble_legs(ens, (row, tied, failed))
