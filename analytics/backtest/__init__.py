"""Backtest engines and result artifacts. Imports are lazy by design."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from analytics.backtest.benchmarks import BenchmarkFactory
    from analytics.backtest.bias import BiasCorrector
    from analytics.backtest.config import BacktestConfig
    from analytics.backtest.data import BacktestDataProvider
    from analytics.backtest.engines import VectorizedEngine, sma_crossover_signal
    from analytics.backtest.metrics import MetricsCalculator
    from analytics.backtest.orchestrator import BacktestOrchestrator
    from analytics.backtest.portfolio import BacktestPortfolio
    from analytics.backtest.portfolio_opt import PortfolioOptimizer
    from analytics.backtest.protocol import BacktestSignal
    from analytics.backtest.result import BacktestResult

__all__ = [
    "BacktestConfig",
    "BacktestDataProvider",
    "BacktestOrchestrator",
    "BacktestPortfolio",
    "BacktestResult",
    "BacktestSignal",
    "BenchmarkFactory",
    "BiasCorrector",
    "MetricsCalculator",
    "PortfolioOptimizer",
    "VectorizedEngine",
    "sma_crossover_signal",
]

_EXPORTS = {
    "BacktestConfig": "config",
    "BacktestDataProvider": "data",
    "BacktestOrchestrator": "orchestrator",
    "BacktestPortfolio": "portfolio",
    "BacktestResult": "result",
    "BacktestSignal": "protocol",
    "BenchmarkFactory": "benchmarks",
    "BiasCorrector": "bias",
    "MetricsCalculator": "metrics",
    "PortfolioOptimizer": "portfolio_opt",
    "VectorizedEngine": "engines",
    "sma_crossover_signal": "engines",
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"{__name__!r} has no attribute {name!r}")
    return getattr(import_module(f".{module_name}", __name__), name)
