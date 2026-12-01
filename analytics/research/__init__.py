"""Research memory and offline analytics. Optional numerical code loads lazily."""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from analytics.research.ablation_harness import (
        evaluate_alpha_ablation as evaluate_alpha_ablation,
    )
    from analytics.research.ablation_harness import evaluate_veto_ablation as evaluate_veto_ablation

__all__ = ["evaluate_alpha_ablation", "evaluate_veto_ablation"]


def __getattr__(name: str) -> object:
    if name in __all__:
        return getattr(import_module(".ablation_harness", __name__), name)
    raise AttributeError(name)
