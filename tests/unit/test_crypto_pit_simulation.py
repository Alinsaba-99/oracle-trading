"""Synthetic PIT exits do not use future listing knowledge or free liquidation."""

from dataclasses import replace

import numpy as np
import pytest

from analytics.research.crypto_families import Features, FundingAlignment
from analytics.research.loop import CostModel, HypothesisSpec, PITUniverse, simulate_crypto


def _fixture() -> tuple[Features, HypothesisSpec, np.ndarray]:
    rows, columns = 250, 5
    stamps = np.datetime64("2023-01-01", "ms") + np.arange(rows) * np.timedelta64(4, "h")
    prices = np.full((rows, columns), 100.0)
    volume = np.broadcast_to(np.arange(columns, 0, -1, dtype=float), prices.shape).copy()
    features = Features(
        ts=stamps,
        symbols=("BTCUSDT", "B", "C", "D", "Z"),
        close=prices,
        high=prices,
        low=prices,
        open=prices,
        volume=volume,
        quote_volume=volume,
        funding=np.zeros_like(prices),
        listed=np.ones_like(prices, dtype=bool),
        bar_hours=4,
        funding_alignment=FundingAlignment(0, 0, 0, 0, 0.0),
    )
    spec = HypothesisSpec(
        hypothesis_id="test-pit",
        family="funding_carry",
        economic_mechanism=(
            "A synthetic portfolio verifies the discrete execution timestamps and portfolio costs. "
            "It has no market edge and exists only as a deterministic engineering fixture."
        ),
        universe_pin_sha256="a" * 64,
        bar_timeframe="4h",
        rebalance_cadence="1d",
        ic_horizon_hours=24,
        variants=({},),
        max_gross=1.0,
        max_net=1.0,
        cost_model_base=CostModel(fee_bps=3, slippage_bps=0),
        cost_model_2x=CostModel(fee_bps=6, slippage_bps=0),
        pit_universe=PITUniverse(top_k=4, stale_bars=2, liquidation_bps_per_side=8),
    )
    target = np.zeros_like(prices)
    target[:, 0] = 1.0
    return features, spec, target


def test_stale_exit_charges_taker_at_elapsed_threshold() -> None:
    features, spec, target = _fixture()
    base = simulate_crypto(features=features, weights=target, spec=spec, cost=spec.cost_model_base)
    close = features.close.copy()
    close[211:, 0] = np.nan
    result = simulate_crypto(
        features=replace(features, close=close),
        weights=target,
        spec=spec,
        cost=spec.cost_model_base,
    )
    assert result.weights[:212].tobytes() == base.weights[:212].tobytes()
    assert result.weights[211, 0] == 1.0
    assert result.weights[212, 0] == 0.0
    assert result.costs[212] == pytest.approx(8 / 10_000)
    assert result.stale_liquidations == 1
    assert result.universe_exit_liquidations == 0
    assert result.stale_liquidation_cost == pytest.approx(8 / 10_000)
    assert result.unobserved_share is not None and result.unobserved_share > 0.0


def test_liquidity_exit_bypasses_rebalance_and_band() -> None:
    features, spec, target = _fixture()
    volume = features.quote_volume.copy()
    volume[212, 4] = 1000.0
    # The fourth initially eligible name is pushed out intraperiod.
    target[:, 0], target[:, 3] = 0.0, 1.0
    result = simulate_crypto(
        features=replace(features, quote_volume=volume),
        weights=target,
        spec=spec.model_copy(update={"no_trade_band": 0.5}),
        cost=spec.cost_model_2x,
    )
    assert result.weights[210, 3] == 1.0
    assert result.weights[213, 3] == 0.0
    assert result.costs[213] == pytest.approx(16 / 10_000)
    assert result.universe_exit_liquidations == 1
    assert result.stale_liquidations == 0
