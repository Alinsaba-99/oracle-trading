"""Compatibility import for the canonical backtest signal protocol.

The protocol is owned by ``analytics.backtest``; genetics re-exports it so
legacy imports remain source-compatible without maintaining a duplicate stub.
"""

from analytics.backtest.protocol import BacktestSignal

__all__ = ["BacktestSignal"]
