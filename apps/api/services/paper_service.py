"""Paper read model: use only the explicitly configured read-only DB identity."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import asyncpg

from core.paper_execution_repository import PaperExecutionRepository, PaperStateError

PAPER_READ_ERRORS = (
    PaperStateError,
    asyncpg.PostgresError,
    asyncpg.InterfaceError,
    OSError,
    TimeoutError,
    ValueError,
)


@dataclass(frozen=True)
class PaperReader:
    dsn: str = field(repr=False)
    account_id: str

    @asynccontextmanager
    async def repository(self) -> AsyncIterator[PaperExecutionRepository]:
        if not self.dsn or not self.account_id:
            raise PaperStateError("Paper read-only database and account must be configured")
        async with asyncio.timeout(5):
            repository = await PaperExecutionRepository.create(
                dsn=self.dsn, account_id=self.account_id, readonly=True, require_reader_role=True
            )
            try:
                yield repository
            finally:
                await repository.close()
