"""Oracle CLI — command line entry point."""

from __future__ import annotations

import argparse
import sys
from decimal import Decimal
from importlib.metadata import version
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    import polars as pl


def main() -> None:
    """Oracle CLI entry point.

    Starts with a mode guard: only RESEARCH and PAPER are allowed for
    CLI operations today.  Set ``ORACLE_MODE`` env var explicitly.
    """
    from core.domain.guard import current_mode, guard

    mode = current_mode()
    guard(mode)
    parser = argparse.ArgumentParser(
        prog="oracle", description="Systematic Trading Intelligence Platform"
    )
    parser.add_argument("--version", action="store_true", help="Show version and exit")

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    manifest_parser = subparsers.add_parser("manifest", help="Read-only promotion evidence")
    manifest_sub = manifest_parser.add_subparsers(dest="manifest_action", required=True)
    verify = manifest_sub.add_parser("verify", help="Verify canonical manifest JSON")
    verify.add_argument("--manifest", required=True, help="Path to the sealed manifest JSON")
    verify.add_argument("--runtime", action="store_true", help="Also compare measured runtime")

    research_parser = subparsers.add_parser("research", help="Offline research verification")
    research_sub = research_parser.add_subparsers(dest="research_action", required=True)
    research_sub.add_parser("ac07-verify-spec", help="Validate unfrozen drafts without data access")
    crypto_sync = research_sub.add_parser(
        "crypto-sync", help="Download Binance Vision USD-M data, then pin both partitions"
    )
    crypto_sync.add_argument("--root", default=None, help="Dataset directory")
    crypto_sync.add_argument("--pin", default=None, help="Pin JSON path")
    crypto_sync.add_argument("--start", default=None, help="First month, YYYY-MM")
    crypto_sync.add_argument(
        "--symbols", default=None, help="Comma separated subset of the declared basket"
    )
    crypto_sync.add_argument("--workers", type=int, default=6, help="Concurrent downloads")
    discovery_run = research_sub.add_parser(
        "discovery-run", help="Run a pre-registered discovery sprint on DISCOVERY only"
    )
    discovery_run.add_argument("--spec", required=True, help="Hypothesis spec (JSON or YAML)")
    discovery_run.add_argument("--pin", default=None, help="Dataset pin JSON")
    discovery_run.add_argument("--data-root", default=None, help="Dataset directory")
    discovery_run.add_argument(
        "--registry", default="experiments/research_registry.db", help="Trial registry"
    )
    discovery_run.add_argument(
        "--prereg-dir", default="docs/research/prereg", help="Frozen manifest directory"
    )
    discovery_run.add_argument(
        "--report-dir", default="docs/reports/g5-crypto", help="Report directory"
    )
    discovery_run.add_argument("--stem", default=None, help="Report file stem")
    discovery_run.add_argument("--repo-root", default=".", help="Git work tree")
    discovery_run.add_argument("--no-ga", action="store_true", help="Skip the bounded GA")
    discovery_run.add_argument(
        "--no-tree-verify", action="store_true", help="Skip the clean-tree check (tests only)"
    )

    discovery_summary = research_sub.add_parser(
        "discovery-summary", help="Read trials back from the registry"
    )
    discovery_summary.add_argument(
        "--registry", default="experiments/research_registry.db", help="Trial registry"
    )
    discovery_summary.add_argument("--limit", type=int, default=50, help="Trials (max 200)")

    # config validate
    config_parser = subparsers.add_parser("config", help="Configuration management")
    config_sub = config_parser.add_subparsers(dest="config_action")
    validate_parser = config_sub.add_parser("validate", help="Validate config file")
    validate_parser.add_argument("--file", type=str, default=None, help="Path to config file")

    # nats ping
    nats_parser = subparsers.add_parser("nats", help="NATS event bus")
    nats_sub = nats_parser.add_subparsers(dest="nats_action")
    nats_sub.add_parser("ping", help="Test NATS connection")

    # backtest run / list / compare
    bt_parser = subparsers.add_parser("backtest", help="Backtesting operations")
    bt_sub = bt_parser.add_subparsers(dest="backtest_action", help="Backtest command")

    # backtest run
    run_parser = bt_sub.add_parser("run", help="Run a single backtest")
    run_parser.add_argument("--instrument", type=str, default="SPY", help="Instrument symbol")
    run_parser.add_argument(
        "--engine",
        type=str,
        default="vectorized",
        choices=["vectorized", "nautilus"],
        help="Backtest engine",
    )
    run_parser.add_argument(
        "--from", dest="from_", type=str, default=None, help="Start date (YYYY-MM-DD or YYYY)"
    )
    run_parser.add_argument("--fast", type=int, default=50, help="SMA fast period")
    run_parser.add_argument(
        "--to", dest="to_", type=str, default=None, help="End date (YYYY-MM-DD or YYYY)"
    )
    run_parser.add_argument("--slow", type=int, default=200, help="SMA slow period")

    # backtest list
    list_parser = bt_sub.add_parser("list", help="List previous backtests")
    list_parser.add_argument("--status", type=str, default=None, help="Filter by status")

    # backtest compare
    compare_parser = bt_sub.add_parser("compare", help="Compare two backtest results")
    compare_parser.add_argument("id1", type=str, help="First result ID")
    compare_parser.add_argument("id2", type=str, help="Second result ID")

    # Read-only Desk (agent remains an alias for the familiar CLI grouping).
    agent_parser = subparsers.add_parser("agent", aliases=["desk"], help="Read-only Desk reports")
    agent_sub = agent_parser.add_subparsers(dest="agent_action", help="Desk command")
    agent_run_parser = agent_sub.add_parser("run", help="Analyze explicit evidence; output JSON")
    agent_run_parser.add_argument(
        "--evidence", required=True, help="Path to a DeskEvidence JSON document"
    )
    agent_sub.add_parser("status", help="Check gateway configuration without connecting")

    # trade submit / list / cancel / status / kill
    trade_parser = subparsers.add_parser("trade", help="Trade execution")
    trade_sub = trade_parser.add_subparsers(dest="trade_action", help="Trade command")

    # trade submit
    trade_submit_parser = trade_sub.add_parser("submit", help="Submit an order")
    trade_submit_parser.add_argument(
        "--instrument", type=str, required=True, help="Instrument symbol"
    )
    trade_submit_parser.add_argument(
        "--side", type=str, required=True, choices=["buy", "sell"], help="Order side"
    )
    trade_submit_parser.add_argument("--qty", type=Decimal, required=True, help="Order quantity")
    trade_submit_parser.add_argument(
        "--algo", type=str, default=None, help="Execution algo (vwap, twap, iceberg)"
    )
    trade_submit_parser.add_argument("--price", type=float, default=None, help="Limit price")
    trade_submit_parser.add_argument(
        "--reference-price", type=Decimal, help="Simulated quote for a new paper order"
    )
    trade_submit_parser.add_argument(
        "--client-order-id", help="Stable idempotency key, required when submitting to paper"
    )
    trade_submit_parser.add_argument(
        "--order-type",
        type=str,
        default="market",
        choices=["market", "limit", "stop"],
        help="Order type",
    )
    trade_submit_parser.add_argument(
        "--time-in-force",
        type=str,
        default="day",
        choices=["day", "gtc", "ioc", "fok"],
        help="Time in force",
    )
    trade_submit_parser.add_argument(
        "--broker",
        type=str,
        default="paper",
        choices=["paper", "ibkr", "ccxt"],
        help="Broker to use",
    )
    trade_submit_parser.add_argument(
        "--dry-run", action="store_true", help="Print order without submitting"
    )
    trade_submit_parser.add_argument(
        "--algo-config", type=str, default=None, help="JSON algo config (EXPERIMENTAL)"
    )
    trade_submit_parser.add_argument(
        "--risk-adapter",
        type=str,
        default="paper",
        choices=["paper", "propfirm"],
        help="Risk adapter: 'paper' (basic) or 'propfirm' (full Topstep compliance, "
        "requires --stop-price and replay context)",
    )
    trade_submit_parser.add_argument(
        "--stop-price",
        type=float,
        default=None,
        help="Protective stop price (required for --risk-adapter=propfirm)",
    )
    trade_sub.add_parser("list", help="List open orders")

    # trade cancel
    trade_cancel_parser = trade_sub.add_parser("cancel", help="Cancel an order")
    trade_cancel_parser.add_argument("order_id", type=str, help="Internal order ID")

    # trade status
    trade_status_parser = trade_sub.add_parser("status", help="Check order status")
    trade_status_parser.add_argument("order_id", type=str, help="Internal order ID")

    # trade kill
    trade_sub.add_parser("kill", help="Cancel ALL open orders")

    # trade reconcile — runs ReconciliationEngine (broker ↔ OMS ↔ ledger)
    trade_reconcile_parser = trade_sub.add_parser(
        "reconcile", help="Run broker↔OMS↔ledger reconciliation and report mismatches"
    )
    trade_reconcile_parser.add_argument(
        "--broker",
        type=str,
        default="paper",
        choices=["paper", "ibkr", "ccxt"],
        help="Broker to reconcile against",
    )
    trade_reconcile_parser.add_argument(
        "--fail-on-mismatch",
        action="store_true",
        help="Exit non-zero if any mismatch (fatal or recoverable) is found",
    )

    # paper run — canonical spec-driven paper runner (BL-615)
    paper_parser = subparsers.add_parser(
        "paper", help="Canonical paper session runs (spec-driven, reproducible)"
    )
    paper_sub = paper_parser.add_subparsers(dest="paper_action", help="Paper command")
    paper_run_parser = paper_sub.add_parser(
        "run", help="Run paper sessions from a versioned spec file (YAML/JSON)"
    )
    paper_run_parser.add_argument(
        "--spec",
        type=str,
        required=True,
        help="Path to the run spec (YAML or JSON) — see apps/cli/paper_commands.py",
    )

    paper_crypto = paper_sub.add_parser(
        "crypto", help="Simulated perpetual paper book (no broker, no orders by default)"
    )
    paper_crypto.add_argument("--ledger", default=None, help="Local JSON of symbol -> mark")
    paper_crypto.add_argument("--equity", default="1000", help="Starting paper equity")
    paper_crypto.add_argument("--max-gross", default="2.0", help="Gross leverage cap (<= 2.0)")
    paper_crypto.add_argument("--max-net", default="1.0", help="Net leverage cap (<= 1.0)")
    paper_crypto.add_argument("--max-drawdown", default="0.15", help="Drawdown stop")

    args = parser.parse_args()

    if args.version:
        try:
            ver = version("oracle")
        except Exception:
            ver = "0.1.0"
        print(f"oracle v{ver}")
        sys.exit(0)

    if args.command == "manifest":
        from apps.cli.manifest_commands import handle_manifest_verify

        sys.exit(handle_manifest_verify(args))
    elif args.command == "research":
        from apps.cli.research_commands import (
            handle_ac07_verify_spec,
            handle_crypto_sync,
            handle_discovery_run,
            handle_discovery_summary,
        )

        if args.research_action == "crypto-sync":
            sys.exit(handle_crypto_sync(args))
        if args.research_action == "discovery-run":
            sys.exit(handle_discovery_run(args))
        if args.research_action == "discovery-summary":
            sys.exit(handle_discovery_summary(args))
        sys.exit(handle_ac07_verify_spec())
    elif args.command == "config":
        _handle_config(args)
    elif args.command == "nats":
        _handle_nats(args)
    elif args.command == "backtest":
        _handle_backtest(args)
    elif args.command in ("agent", "desk"):
        if args.agent_action == "run":
            _handle_agent_run(args)
        elif args.agent_action == "status":
            _handle_agent_status(args)
        else:
            agent_parser.print_help()
    elif args.command == "trade":
        if args.trade_action == "submit":
            _handle_trade_submit(args)
        elif args.trade_action == "list":
            _handle_trade_list(args)
        elif args.trade_action == "cancel":
            _handle_trade_cancel(args)
        elif args.trade_action == "status":
            _handle_trade_status(args)
        elif args.trade_action == "kill":
            _handle_trade_kill(args)
        elif args.trade_action == "reconcile":
            _handle_trade_reconcile(args)
        else:
            trade_parser.print_help()
    elif args.command == "paper":
        if args.paper_action == "run":
            from apps.cli.paper_commands import handle_paper_run

            sys.exit(handle_paper_run(args))
        if args.paper_action == "crypto":
            from apps.cli.paper_commands import handle_paper_crypto

            sys.exit(handle_paper_crypto(args))
        else:
            paper_parser.print_help()
    else:
        parser.print_help()


def _handle_config(args: argparse.Namespace) -> None:
    from core.config import ConfigLoader

    loader = ConfigLoader()
    file_path = args.file
    if file_path:
        try:
            loader.validate(file_path)
            print(f"Config valid: {file_path}")
            sys.exit(0)
        except Exception as e:
            print(f"Config invalid: {e}", file=sys.stderr)
            sys.exit(1)
    else:
        settings = loader.load()
        print(f"Environment: {settings.environment}")
        print(f"Log level: {settings.log_level}")
        print(f"NATS: {settings.nats.url}")
        sys.exit(0)


def _handle_nats(_args: argparse.Namespace) -> None:
    import asyncio

    from core.config import OracleSettings
    from core.events import EventBusClient

    async def ping() -> None:
        settings = OracleSettings()
        client = EventBusClient(settings.nats)
        try:
            await client.connect()
            print(f"Connected to NATS at {settings.nats.url}")
            await client.close()
            sys.exit(0)
        except Exception as e:
            print(f"NATS connection failed: {e}", file=sys.stderr)
            sys.exit(1)

    asyncio.run(ping())


def _handle_backtest(args: argparse.Namespace) -> None:
    """Dispatch backtest subcommands."""
    if args.backtest_action == "run":
        _handle_backtest_run(args)
    elif args.backtest_action == "list":
        _handle_backtest_list(args)
    elif args.backtest_action == "compare":
        _handle_backtest_compare(args)
    else:
        print("Usage: oracle backtest run|list|compare")
        sys.exit(1)


def _synthetic_ohlcv(
    n_periods: int = 1260, start_price: float = 100.0, start_date: str | None = None
) -> pl.DataFrame:
    """Generate synthetic OHLCV for demo / development backtests."""
    from datetime import UTC, datetime

    import numpy as np
    import polars as pl

    if start_date is not None:
        from datetime import timedelta

        # Accept "2015" or "2015-01-01"
        if len(start_date) == 4 and start_date.isdigit():
            start_date = f"{start_date}-01-01"
        dt = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=UTC)
        end_dt = dt + timedelta(days=n_periods)
        dates = pl.datetime_range(start=dt, end=end_dt, interval="1d", eager=True, closed="left")
    else:
        dates = _n_dates(n_periods)
    sine = np.sin(np.linspace(0, 4 * np.pi, n_periods))
    price = start_price + sine * start_price * 0.15
    noise = np.random.default_rng(42).normal(0, start_price * 0.005, n_periods)
    close = price + noise
    return pl.DataFrame(
        {
            "timestamp": dates,
            "open": price,
            "high": price * 1.02,
            "low": price * 0.98,
            "close": close,
            "volume": np.full(n_periods, 1_000_000),
        }
    )


def _n_dates(n: int) -> pl.Series:
    """Return a Polars datetime series with *n* daily intervals (UTC)."""
    from datetime import UTC, datetime, timedelta

    import polars as pl

    dt = datetime(2020, 1, 1, tzinfo=UTC)
    end = dt + timedelta(days=n)
    return pl.datetime_range(start=dt, end=end, interval="1d", eager=True, closed="left")


def _parse_date(date_str: str | None) -> datetime | None:
    """Parse a date string (YYYY or YYYY-MM-DD) into a UTC datetime."""
    if date_str is None:
        return None
    from datetime import UTC, datetime

    parts = date_str.split("-")
    if len(parts) == 1:
        return datetime(int(parts[0]), 1, 1, tzinfo=UTC)
    if len(parts) == 3:
        return datetime(int(parts[0]), int(parts[1]), int(parts[2]), tzinfo=UTC)
    raise ValueError(f"Invalid date format: {date_str!r} (use YYYY or YYYY-MM-DD)")


def _handle_backtest_run(args: argparse.Namespace) -> None:
    """Run a single backtest (``oracle backtest run``)."""
    from analytics.backtest.engines.vectorized import sma_crossover_signal
    from analytics.backtest.orchestrator import BacktestOrchestrator

    start = _parse_date(args.from_)
    end = _parse_date(args.to_)
    instrument = args.instrument

    print(f"Running backtest: instrument={instrument} engine={args.engine}")
    print(f"  SMA crossover ({args.fast}/{args.slow})")
    print(f"  Period: {args.from_ or 'earliest'} → {args.to_ or 'latest'}")

    # Generate synthetic data for the requested period
    n_periods = 1260
    if start and end:
        n_periods = max((end - start).days, 252)

    data = _synthetic_ohlcv(n_periods=n_periods, start_date=args.from_ or "2015-01-01")

    orchestrator = BacktestOrchestrator()
    signal = sma_crossover_signal(fast=args.fast, slow=args.slow)
    result = orchestrator.run(
        signal=signal, engine=args.engine, instrument_id=instrument, data=data
    )

    print(f"\n── Results: {result.run_id[:8]} ──")
    print(f"  Total Return:  {result.total_return:.2%}")
    print(f"  Sharpe Ratio:  {result.sharpe_ratio:.4f}")
    print(f"  Sortino Ratio: {result.sortino_ratio:.4f}")
    print(f"  Calmar Ratio:  {result.calmar_ratio:.4f}")
    print(f"  Max Drawdown:  {result.max_drawdown:.2%}")
    print(f"  CAGR:          {result.cagr:.2%}")
    print(f"  Volatility:    {result.volatility:.2%}")
    print(f"  Total Trades:  {result.total_trades}")
    print(f"  Win Rate:      {result.win_rate:.2%}")
    print(f"  Profit Factor: {result.profit_factor:.4f}")
    print(f"  Final Equity:  ${result.final_equity:,.2f}")
    sys.exit(0)


def _handle_backtest_list(args: argparse.Namespace) -> None:
    """List previous backtest experiments (``oracle backtest list``)."""
    from analytics.research.experiment_log import ExperimentRegistry

    registry = ExperimentRegistry()
    try:
        experiments = registry.list_contexts()
    except Exception as exc:
        print(f"Could not read experiment registry: {exc}", file=sys.stderr)
        sys.exit(1)

    if not experiments:
        print("No backtests found in the experiment registry.")
        sys.exit(0)

    # Filter by status if requested
    filtered = experiments
    if args.status:
        filtered = [e for e in experiments if e.tags.get("status") == args.status]

    print(f"Backtest experiments ({len(filtered)}):")
    print(f"  {'ID':<40} {'Date':<26} {'Instrument':<12} {'Sharpe':<10} {'Return':<10}")
    print(f"  {'─' * 40} {'─' * 26} {'─' * 12} {'─' * 10} {'─' * 10}")
    for exp in filtered:
        eid = exp.experiment_id[:36]
        ts = exp.timestamp.strftime("%Y-%m-%d %H:%M") if exp.timestamp else "?"
        instr = exp.tags.get("instrument", "?")
        sharpe = exp.tags.get("sharpe_ratio", "?")
        ret = exp.tags.get("total_return", "?")
        print(f"  {eid:<40} {ts:<26} {instr:<12} {sharpe:<10} {ret:<10}")
    sys.exit(0)


def _handle_backtest_compare(args: argparse.Namespace) -> None:
    """Compare two backtest results (``oracle backtest compare``)."""
    from analytics.research.experiment_log import ExperimentRegistry

    registry = ExperimentRegistry()

    def _load(id_: str) -> dict[str, str] | None:
        try:
            exp = registry.get(id_)
            if exp is None:
                return None
            return {"id": exp.experiment_id, **exp.tags}
        except Exception:
            return None

    r1 = _load(args.id1)
    r2 = _load(args.id2)

    if r1 is None:
        print(f"Experiment not found: {args.id1}", file=sys.stderr)
        sys.exit(1)
    if r2 is None:
        print(f"Experiment not found: {args.id2}", file=sys.stderr)
        sys.exit(1)

    metrics = ["sharpe_ratio", "sortino_ratio", "total_return", "total_trades"]
    print(f"Comparison: {args.id1[:8]} vs {args.id2[:8]}")
    print(f"  {'Metric':<20} {'Result 1':<20} {'Result 2':<20}")
    print(f"  {'─' * 20} {'─' * 20} {'─' * 20}")
    for m in metrics:
        v1 = r1.get(m, "?")
        v2 = r2.get(m, "?")
        print(f"  {m:<20} {v1!s:<20} {v2!s:<20}")


def _handle_agent_run(args: argparse.Namespace) -> None:
    """Run read-only desk analysis (``oracle agent run``)."""
    import asyncio

    from apps.cli.agent_commands import handle_agent_run

    sys.exit(asyncio.run(handle_agent_run(args)))


def _handle_agent_status(args: argparse.Namespace) -> None:
    """Show configured agents (``oracle agent status``)."""
    from apps.cli.agent_commands import handle_agent_status

    sys.exit(handle_agent_status(args))


def _handle_trade_submit(args: argparse.Namespace) -> None:
    """Submit a trade order."""
    import asyncio

    from apps.cli.trade_commands import handle_trade_submit

    sys.exit(asyncio.run(handle_trade_submit(args)))


def _handle_trade_list(args: argparse.Namespace) -> None:
    """List open orders."""
    import asyncio

    from apps.cli.trade_commands import handle_trade_list

    sys.exit(asyncio.run(handle_trade_list(args)))


def _handle_trade_cancel(args: argparse.Namespace) -> None:
    """Cancel an order."""
    import asyncio

    from apps.cli.trade_commands import handle_trade_cancel

    sys.exit(asyncio.run(handle_trade_cancel(args)))


def _handle_trade_status(args: argparse.Namespace) -> None:
    """Check order status."""
    import asyncio

    from apps.cli.trade_commands import handle_trade_status

    sys.exit(asyncio.run(handle_trade_status(args)))


def _handle_trade_kill(args: argparse.Namespace) -> None:
    """Cancel all open orders."""
    import asyncio

    from apps.cli.trade_commands import handle_trade_kill

    sys.exit(asyncio.run(handle_trade_kill(args)))


def _handle_trade_reconcile(args: argparse.Namespace) -> None:
    """Reconcile the configured durable paper account."""
    import asyncio

    import asyncpg

    from core.domain.guard import ModeGuardError
    from core.paper_execution_repository import PaperStateError
    from execution.application_service import open_paper_repository

    async def run() -> int:
        if args.broker != "paper":
            print("Only the simulated paper account is supported.", file=sys.stderr)
            return 2
        try:
            async with open_paper_repository():
                pass  # Opening the repository checks the canonical account invariants.
        except (ModeGuardError, PaperStateError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        except (asyncpg.PostgresError, OSError, TimeoutError):
            print("Paper reconciliation unavailable.", file=sys.stderr)
            return 2
        print("Paper reconciliation clean (PostgreSQL orders, fills, cash, positions, outbox).")
        return 0

    sys.exit(asyncio.run(run()))


if __name__ == "__main__":
    main()
