"""BL-023 T2 — price regimes never substitute for missing macro coverage."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from analytics.backtest import providers
from analytics.qualification.models import MacroSurpriseEvent, ReplayRegime
from analytics.qualification.periods import select_replay_periods
from tests.fixtures.normalized_lake import daily_bars, write_normalized_partitions


@pytest.fixture
def lake_bars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> pl.DataFrame:
    root = tmp_path / "lake"
    write_normalized_partitions(root, daily_bars(240, start=datetime(2020, 1, 1)), symbol="ES")
    monkeypatch.setattr(providers, "NORM_ROOT", root / "normalized")
    bars = providers.read_from_lake("ES", "1d")
    assert bars is not None
    assert bars.height == 240
    return bars


@pytest.mark.parametrize("future_event", [False, True], ids=["no-events", "out-of-range-event"])
def test_replay_periods_without_usable_macro_events_are_blocked(
    lake_bars: pl.DataFrame, future_event: bool
) -> None:
    # Even a large, well-formed surprise outside the replay data cannot fill the gap.
    release = datetime(2021, 1, 4, 13, 30, tzinfo=UTC)
    events = (
        [
            MacroSurpriseEvent(
                event_time=release,
                available_at=release + timedelta(minutes=1),
                indicator="Synthetic CPI",
                actual=9.0,
                consensus=2.0,
                source="synthetic-fixture",
            )
        ]
        if future_event
        else []
    )
    selection = select_replay_periods(lake_bars, window_bars=40, macro_events=events)
    assert len(selection.periods) == 5
    price_regimes = set(ReplayRegime) - {ReplayRegime.MACRO_SURPRISE}
    assert {period.regime for period in selection.periods} == price_regimes
    assert len(selection.blockers) == 1
    assert selection.blockers[0].startswith("Macro surprise regime missing:")
