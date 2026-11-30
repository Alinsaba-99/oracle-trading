"""Provision one explicitly identified USD paper account.

Usage requires ORACLE_PAPER_POSTGRES_DSN and ORACLE_PAPER_ACCOUNT_ID in the
process environment. The initial balance is an argument; no default account is
created implicitly by the application runtime.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from decimal import Decimal

from core.config.storage import PostgresDsn, find_dsn
from core.paper_execution_repository import create_paper_account


async def _run() -> int:
    parser = argparse.ArgumentParser(description="Provision a USD paper account")
    parser.add_argument("--initial-cash", required=True, type=Decimal)
    args = parser.parse_args()
    dsn = find_dsn(PostgresDsn.PAPER_WRITER)
    account_id = os.environ.get("ORACLE_PAPER_ACCOUNT_ID", "").strip()
    if not dsn or not account_id:
        print(f"Set explicit {PostgresDsn.PAPER_WRITER} and ORACLE_PAPER_ACCOUNT_ID.")
        return 2
    try:
        await create_paper_account(
            dsn=dsn, account_id=account_id, initial_balance=args.initial_cash
        )
    except Exception as exc:
        print(f"Paper account provisioning failed ({type(exc).__name__}).")
        return 1
    print(f"Provisioned paper account {account_id} with initial cash {args.initial_cash} USD.")
    return 0


def main() -> None:
    raise SystemExit(asyncio.run(_run()))


if __name__ == "__main__":
    main()
