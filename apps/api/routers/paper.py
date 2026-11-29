"""Read-only paper account projection backed by the reconciled PostgreSQL ledger."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from apps.api.auth import require_permission
from apps.api.services.paper_service import PAPER_READ_ERRORS, PaperReader

router = APIRouter(prefix="/paper", tags=["paper"])


@router.get(
    "/account",
    dependencies=[Depends(require_permission("paper_account", "read", allow_keyless_dev=False))],
)
async def get_account(request: Request) -> dict[str, object]:
    """Return reconciled cash, positions and recent simulated orders."""
    reader: PaperReader = request.app.state.paper_reader
    try:
        async with reader.repository() as repository, repository.account_transaction() as tx:
            state = await tx.state()
            orders = await tx.orders()
    except PAPER_READ_ERRORS:
        raise HTTPException(503, "Paper account unavailable") from None
    return {
        "source": "postgresql",
        "cash": str(state.cash),
        "initial_cash": str(state.initial_cash),
        "last_account_update_at": state.updated_at.isoformat(),
        "positions": [
            {
                "instrument_id": symbol,
                "quantity": str(quantity),
                "entry_price": str(state.entry_prices[symbol]),
            }
            for symbol, quantity in sorted(state.positions.items())
        ],
        "recent_orders": [
            {key: str(value) if value is not None else None for key, value in row.items()}
            for row in orders
        ],
    }
