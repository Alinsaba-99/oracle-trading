#!/usr/bin/env python3
"""Run a bounded PostgreSQL-backed paper smoke check with no strategy signals."""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

logger = logging.getLogger("oracle.paper_runner")


def _enforce_paper_mode() -> None:
    """Reject startup unless the process is explicitly configured for PAPER."""
    from core.domain.guard import ModeGuardError, check_credential_isolation, guard
    from core.domain.mode import OracleMode

    guard(OracleMode.PAPER)
    if check_credential_isolation():
        raise ModeGuardError("Higher-authority credentials are forbidden in PAPER")


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Oracle — bounded paper smoke check (no strategy)")
    p.add_argument(
        "--config",
        type=Path,
        default=Path("config/paper.yaml"),
        help="Path to YAML config (default: config/paper.yaml).",
    )
    p.add_argument(
        "--db", type=Path, default=None, help="Override db_path (defaults to YAML / stores)."
    )
    p.add_argument(
        "--symbols", type=str, default=None, help="Comma-separated symbols (overrides YAML)."
    )
    p.add_argument(
        "--tick-interval",
        type=float,
        default=None,
        help="Tick interval in seconds (overrides YAML).",
    )
    p.add_argument("--max-cycles", type=int, required=True, help="Stop after N smoke cycles.")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    return p.parse_args()


async def _run(args: argparse.Namespace) -> int:
    """Async entrypoint — separated so tests can re-use the runner directly."""
    _enforce_paper_mode()

    from execution.application_service import (
        PaperExecutionApplicationService,
        open_paper_repository,
    )
    from execution.brokers.paper import PaperBroker
    from execution.runner import PaperRunner, PaperRunnerConfig

    # Build config from YAML; CLI flags override.
    if not args.config.exists():
        cfg = PaperRunnerConfig()
    else:
        cfg = PaperRunnerConfig.from_yaml(args.config)

    if args.db is not None:
        cfg.db_path = str(args.db)
    if args.symbols is not None:
        cfg.symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    if args.tick_interval is not None:
        cfg.tick_interval_s = float(args.tick_interval)
    if args.max_cycles <= 0:
        raise ValueError("--max-cycles must be positive")

    logger.info(
        "paper_runner_starting db=%s symbols=%s tick=%ss max_cycles=%s",
        cfg.db_path,
        cfg.symbols,
        cfg.tick_interval_s,
        args.max_cycles,
    )

    # The smoke entrypoint has no signal source; give it no write transaction.
    async with open_paper_repository(readonly=True) as repository:
        broker = PaperBroker()
        service = PaperExecutionApplicationService(broker, repository=repository)
        runner = PaperRunner(cfg, broker=broker, execution_service=service)
        await runner.setup()
        return await runner.run(max_cycles=args.max_cycles)


def main() -> None:
    args = _parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s :: %(message)s",
    )
    import asyncpg

    from core.domain.guard import ModeGuardError
    from core.paper_execution_repository import PaperStateError

    try:
        code = asyncio.run(_run(args))
    except ModeGuardError as exc:
        logger.error("Paper mode denied: %s", exc)
        code = 2
    except PaperStateError as exc:
        logger.error("Paper runtime denied: %s", exc)
        code = 2
    except ValueError:
        logger.error("Invalid paper smoke configuration.")
        code = 2
    except (asyncpg.PostgresError, OSError, TimeoutError):
        logger.error("Paper smoke runtime unavailable.")
        code = 2
    raise SystemExit(code)


if __name__ == "__main__":
    main()
