"""Regression tests for the M32 real-data paper-session runner."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from unittest.mock import patch

import pandas as pd
import pytest

from tests.archived_scripts import import_research_script

paper_replay = import_research_script("run_paper_sessions_reale")
_apply_fill = paper_replay._apply_fill
_evaluate_gate = paper_replay._evaluate_gate
_run_one_session = paper_replay._run_one_session


class _DeterministicRandom:
    """Stub for ``PaperBroker`` instance RNG (BL-OPC seed refactor).

    ``PaperBroker`` draws slippage, partial fills and latency jitter from
    ``random.Random`` instances instead of module-level ``random`` functions,
    so patching the module no longer reaches the fills. The stub returns
    fixed draws: ``uniform(...) -> 0.0`` kills slippage and latency jitter,
    ``random() -> 1.0`` keeps partial fills out, mirroring the intent of the
    original module-level patch while leaving commissions observable.
    """

    def __init__(self, seed: int) -> None:
        self.seed = seed

    def getstate(self) -> list[Any]:
        return [3, (0, 0), None]

    def setstate(self, state: Any) -> None:  # noqa: ARG002 — interface parity
        return None

    def uniform(self, a: float, b: float) -> float:  # noqa: ARG002 — interface parity
        return 0.0

    def random(self) -> float:
        return 1.0


def test_apply_fill_reversal_realizes_es_point_value() -> None:
    position, entry, realized, closed = _apply_fill(
        position=Decimal("1"),
        entry_price=Decimal("100"),
        side="sell",
        quantity=Decimal("2"),
        fill_price=Decimal("110"),
        point_value=Decimal("50"),
    )

    assert position == Decimal("-1")
    assert entry == Decimal("110")
    assert realized == Decimal("500")
    assert closed == Decimal("1")


@pytest.mark.parametrize(
    ("closes", "expected_pnl"),
    [([6.0, 5.0, 4.0, 3.0, 6.0, 8.0], 100.0), ([3.0, 4.0, 5.0, 6.0, 3.0, 1.0], 100.0)],
)
async def test_session_realizes_long_and_short_pnl(
    closes: list[float], expected_pnl: float
) -> None:
    timestamps = list(pd.date_range("2026-01-01", periods=len(closes), freq="h", tz="UTC"))

    result = await _run_one_session(
        session_id=1,
        trading_date=date(2026, 1, 1),
        closes=closes,
        timestamps=timestamps,
        fast=2,
        slow=3,
        capital=Decimal("100000"),
        realistic=False,
    )

    assert result["gross_realized_pnl"] == expected_pnl
    assert result["total_commission"] == 0.0
    assert result["total_pnl"] == expected_pnl
    assert result["final_equity"] == 100000.0 + expected_pnl
    assert result["final_position"] == 0.0
    assert result["fill_rate"] == 1.0


async def test_flatten_commission_is_included_in_net_pnl() -> None:
    closes = [6.0, 5.0, 4.0, 3.0, 6.0, 8.0]
    timestamps = list(pd.date_range("2026-01-01", periods=len(closes), freq="h", tz="UTC"))

    with patch("execution.brokers.paper.random.Random", _DeterministicRandom):
        result = await _run_one_session(
            session_id=1,
            trading_date=date(2026, 1, 1),
            closes=closes,
            timestamps=timestamps,
            fast=2,
            slow=3,
            capital=Decimal("100000"),
            realistic=True,
        )

    assert result["total_commission"] == 1.7
    assert result["gross_realized_pnl"] == 99.5
    assert result["total_pnl"] == 97.8
    assert result["final_position"] == 0.0


def test_gate_rejects_hard_incidents_across_all_windows() -> None:
    result = {
        "passed": False,
        "hard_incidents": ["max_dd_exceeded"],
        "sharpe": 1.0,
        "max_drawdown_pct": 6.0,
    }

    gate = _evaluate_gate([result] * 60)

    assert gate["decision"] == "rejected"
    assert gate["failed_windows"] == 60
    assert gate["hard_incidents"] == 60
