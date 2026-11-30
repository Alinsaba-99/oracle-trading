"""Unit tests for the G6-WP3 challenge-mode harness.

Covers the pure logic: window slicing, direct close accounting and the
order gate's close-flatten bypass — on synthetic frames, no network.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import polars as pl
import pytest

from tests.archived_scripts import import_research_script

challenge_sim = import_research_script("run_g6_wp2_challenge_sim")
_slice_windows = challenge_sim._slice_windows


def _lake_frame(n: int, start: datetime | None = None) -> pl.DataFrame:
    base = start or datetime(2020, 1, 1)
    rows = []
    price = 3000.0
    for i in range(n):
        ts = base + timedelta(days=i)
        rows.append(
            {
                "timestamp": ts,
                "open": price - 2,
                "high": price + 5,
                "low": price - 5,
                "close": price,
                "volume": 1_000_000,
                "symbol": "ES",
                "source": "test",
            }
        )
        price += 1.0
    return pl.DataFrame(rows)


class TestSliceWindows:
    def test_exact_fit_takes_tail_windows(self) -> None:
        df = _lake_frame(300)
        windows = _slice_windows(df, 5, 60)
        assert len(windows) == 5
        # tail-end: last window ends at the last bar
        assert windows[-1][1][-1, "timestamp"] == df[-1, "timestamp"]
        # non-overlapping and ordered
        starts = [w[1][0, "timestamp"] for _, w in windows]
        assert starts == sorted(starts)

    def test_more_windows_than_available_slides_from_front(self) -> None:
        df = _lake_frame(150)
        windows = _slice_windows(df, 10, 60)
        assert len(windows) == 2  # floor(150/60)
        assert windows[0][1][0, "timestamp"] == df[0, "timestamp"]

    def test_dataset_too_small_raises(self) -> None:
        df = _lake_frame(30)
        with pytest.raises(SystemExit):
            _slice_windows(df, 1, 60)


class TestChallengeGate:
    """The order gate must allow close-flatten orders even after failure."""

    def test_gate_bypasses_status_check_for_close_sources(self) -> None:
        from policy.prop_firm.fixtures import TOPSTEP_TC_50K
        from policy.prop_firm.governor import ChallengeStatus, PropFirmRiskGovernor

        make_challenge_gate = challenge_sim.make_challenge_gate

        gov = PropFirmRiskGovernor(profile=TOPSTEP_TC_50K, initial_balance=50_000.0)
        gov.status = ChallengeStatus.FAILED_OVERALL
        breaches: list[dict] = []
        gate = make_challenge_gate(
            gov, breach_log=breaches, bar_ref=[0], point_value=Decimal("50.0")
        )

        class Req:
            price = Decimal("6000")
            quantity = Decimal("1")
            side = "sell"
            source = "g6_wp3_flat"

        import asyncio

        assert asyncio.run(gate.check_order(Req())) is True

    def test_gate_rejects_entry_after_failure(self) -> None:
        from policy.prop_firm.fixtures import TOPSTEP_TC_50K
        from policy.prop_firm.governor import ChallengeStatus, PropFirmRiskGovernor

        make_challenge_gate = challenge_sim.make_challenge_gate

        gov = PropFirmRiskGovernor(profile=TOPSTEP_TC_50K, initial_balance=50_000.0)
        gov.status = ChallengeStatus.FAILED_OVERALL
        breaches: list[dict] = []
        gate = make_challenge_gate(
            gov, breach_log=breaches, bar_ref=[0], point_value=Decimal("50.0")
        )

        class Req:
            price = Decimal("6000")
            quantity = Decimal("1")
            side = "buy"
            source = "g6_wp3_challenge"

        import asyncio

        assert asyncio.run(gate.check_order(Req())) is False
        assert breaches and breaches[0]["type"] == "ORDER_REJECTED"
