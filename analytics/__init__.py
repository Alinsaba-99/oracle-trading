"""Research analytics. Optional numerical dependencies load on demand."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from analytics.common import (
        AnalyticsError,
        AnalyticsSettings,
        IndicatorError,
        IngestionError,
        MacroError,
        RegimeError,
        StoreError,
        UTCModel,
        from_numpy,
        to_numpy_2d,
        to_pandas,
        to_polars,
        validate_frame,
    )

__all__ = [
    "AnalyticsError",
    "AnalyticsSettings",
    "IndicatorError",
    "IngestionError",
    "MacroError",
    "RegimeError",
    "StoreError",
    "UTCModel",
    "from_numpy",
    "to_numpy_2d",
    "to_pandas",
    "to_polars",
    "validate_frame",
]


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(f"{__name__!r} has no attribute {name!r}")
    from analytics import common

    return getattr(common, name)
