"""Every catalog signal must depend only on its observed prefix."""

import numpy as np
import polars as pl
import pytest

from analytics.strategy.catalog.alpha101 import ALPHA_101_CATALOG, alpha_012


@pytest.mark.parametrize("name", sorted(ALPHA_101_CATALOG))
def test_signal_prefix_is_bit_identical(name: str) -> None:
    rng = np.random.default_rng(842)
    close = 100 * np.exp(rng.normal(0, 0.05, 240).cumsum())
    data = pl.DataFrame(
        {
            "open": close * rng.uniform(0.96, 1.04, 240),
            "close": close,
            "high": close * 1.06,
            "low": close * 0.94,
            "volume": rng.lognormal(9, 1, 240),
        }
    )
    signal = ALPHA_101_CATALOG[name]
    original = signal(data)
    for cutoff in (0, 1, 5, 14, 19, 59, 111, 200):
        prefix = data.head(cutoff)
        future = data.slice(cutoff).with_columns(
            pl.all() * pl.Series(np.geomspace(0.01, 1e6, data.height - cutoff))
        )
        expected = original.head(cutoff).to_numpy().tobytes()
        assert signal(prefix).to_numpy().tobytes() == expected
        assert signal(pl.concat([prefix, future])).head(cutoff).to_numpy().tobytes() == expected


def test_alpha_012_uses_lagged_changes() -> None:
    close = [110.0] + [100.0] * 6 + [90.0] + [100.0] * 7
    assert alpha_012(pl.DataFrame({"close": close})).to_list() == [0] * 14 + [1]
