"""Trade CLI command handlers — submit, list, cancel, status, kill."""

from __future__ import annotations

import argparse
from decimal import Decimal


def _resolve_dsn(explicit: str | None) -> str:
    """Resolve the PostgreSQL DSN for durable storage (BL-060).

    Explicit ``--dsn`` wins; otherwise the first configured env var
    (``DATABASE_URL`` → ``ORACLE_POSTGRES__DSN``).  Raises when nothing
    is configured — durable storage was requested but no DSN exists,
    and silently downgrading to memory would lose economic state.
    """
    from core.config.storage import find_dsn

    if explicit:
        return explicit
    dsn = find_dsn()
    if dsn is None:
        raise ValueError(
            "postgres storage requested but no DSN configured "
            "(set DATABASE_URL or ORACLE_POSTGRES__DSN, or pass --dsn)"
        )
    return dsn


async def handle_trade_submit(args: argparse.Namespace) -> int:
    """Submit one simulated market order to the durable paper account."""
    import asyncpg
    from pydantic import ValidationError

    from core.domain.guard import ModeGuardError
    from core.paper_execution_repository import PaperStateError
    from execution.application_service import (
        PaperExecutionApplicationService,
        open_paper_repository,
    )
    from execution.brokers.paper import PaperBroker
    from execution.order_manager.types import OrderRequest

    broker_type: str = getattr(args, "broker", "paper")
    if broker_type != "paper" and not args.dry_run:
        print(
            "Live broker submission is disabled until the certified "
            "risk/OMS/ledger path is available. Use --dry-run or --broker paper."
        )
        return 2

    client_id = getattr(args, "client_order_id", None)
    try:
        req = OrderRequest(
            **({"request_id": client_id} if client_id is not None else {}),
            instrument_id=args.instrument,
            side=args.side,
            quantity=Decimal(str(args.qty)),
            order_type=args.order_type or "market",
            price=Decimal(str(args.price)) if args.price is not None else None,
            time_in_force=args.time_in_force or "day",
            stop_price=(
                Decimal(str(args.stop_price))
                if getattr(args, "stop_price", None) is not None
                else None
            ),
            execution_algo=args.algo,
            algo_config=args.algo_config or {},
            source="cli",
        )
    except (ValidationError, ArithmeticError):
        print("Invalid order arguments.")
        return 2

    if args.dry_run:
        msg = f"DRY RUN: {req.side} {req.quantity} {args.instrument}"
        msg += f" via {req.execution_algo or 'market'} on {broker_type}"
        if getattr(args, "risk_adapter", None) == "propfirm":
            msg += " (risk adapter: PropFirm)"
        print(msg)
        return 0

    if getattr(args, "risk_adapter", "paper") != "paper":
        print("Only the bounded paper risk adapter is enabled for CLI paper submissions.")
        return 2
    if not client_id or not client_id.strip() or len(client_id) > 128:
        print("Pass a stable --client-order-id (1–128 characters) for this order and its retries.")
        return 2

    raw_price = getattr(args, "reference_price", None)
    prices = {req.instrument_id: Decimal(str(raw_price))} if raw_price is not None else {}
    try:
        async with open_paper_repository(readonly=False) as repository:
            service = PaperExecutionApplicationService(PaperBroker(), repository=repository)
            receipt = await service.submit(req, reference_prices=prices)
    except (ModeGuardError, PaperStateError) as exc:
        print(f"Paper submission blocked: {exc}")
        return 2
    except (asyncpg.PostgresError, OSError, TimeoutError):
        print("Paper submission unavailable. Retry with the same --client-order-id.")
        return 2

    result = receipt.order
    print(f"Paper order {result.status.upper()}: {result.order_id or client_id}")
    if result.error:
        print(f"  {result.error}")
    if receipt.replayed:
        print("  Existing receipt returned.")
    for fill in receipt.fills:
        print(f"  Paper fill: {fill.quantity} {req.instrument_id} @ {fill.price}")
    return 0 if result.status == "filled" else 1


async def _read_paper_orders(order_id: str | None = None) -> int:
    from uuid import UUID

    import asyncpg

    from core.domain.guard import ModeGuardError
    from core.paper_execution_repository import PaperStateError
    from execution.application_service import open_paper_repository

    try:
        parsed = UUID(order_id) if order_id is not None else None
    except ValueError:
        print("Invalid paper order id")
        return 1
    try:
        async with open_paper_repository() as repository, repository.account_transaction() as tx:
            rows = await tx.orders(parsed)
    except (ModeGuardError, PaperStateError) as exc:
        print(f"Paper operation blocked: {exc}")
        return 2
    except (asyncpg.PostgresError, OSError, TimeoutError):
        print("Paper operation unavailable.")
        return 2
    if not rows:
        print("Paper order not found" if parsed else "No paper orders")
        return int(parsed is not None)
    for row in rows:
        print(
            f"{row['order_id']} | {row['side']} {row['quantity']} "
            f"{row['instrument_id']} | {row['status']} @ {row['avg_fill_price']}"
        )
    return 0


async def handle_trade_list(_args: argparse.Namespace) -> int:
    return await _read_paper_orders()


async def handle_trade_cancel(_args: argparse.Namespace) -> int:
    print("The simulated market-order path does not support cancellation.")
    return 2


async def handle_trade_status(args: argparse.Namespace) -> int:
    return await _read_paper_orders(args.order_id)


async def handle_trade_kill(_args: argparse.Namespace) -> int:
    print("The simulated market-order path does not implement a kill switch.")
    return 2
