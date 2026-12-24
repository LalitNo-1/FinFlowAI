"""Base class for typed, allowlisted connectors with health tracking and fault injection.

Locally, connectors are mocks backed by the synthetic dataset in PostgreSQL. Each connector
declares the exact operations it allows; anything else is refused. Fault injection
(DOWN / TIMEOUT_AFTER_WRITE / VERIFY_MISMATCH) is driven by the `connector_statuses` table so
failure scenarios can be demonstrated and tested deterministically.
"""
from __future__ import annotations

import time
from typing import ClassVar

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConnectorError
from app.database.base import utcnow
from app.models import ConnectorStatus
from app.models.enums import ConnectorHealth, FailureMode

CONNECTOR_CATALOG: dict[str, str] = {
    "risk_feed": "Risk Feed",
    "transaction_api": "Transaction API",
    "merchant_api": "Merchant API",
    "device_intel_api": "Device Intelligence API",
    "case_management_api": "Case Management API",
    "postgresql": "PostgreSQL",
    "llm_provider": "LLM Provider",
}


async def register_connectors(session: AsyncSession) -> None:
    """Make sure every known connector has a status row. Safe to run from several replicas at once."""
    have = set((await session.execute(select(ConnectorStatus.connector_name))).scalars().all())
    for key, display in CONNECTOR_CATALOG.items():
        if key in have:
            continue
        try:
            async with session.begin_nested():
                session.add(ConnectorStatus(connector_name=key, display_name=display, is_mock=key != "postgresql"))
        except IntegrityError:
            pass  # another replica registered it first
    await session.commit()


class BaseConnector:
    name: ClassVar[str]
    allowed_operations: ClassVar[frozenset[str]]

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _status_row(self) -> ConnectorStatus | None:
        return (
            await self.session.execute(select(ConnectorStatus).where(ConnectorStatus.connector_name == self.name))
        ).scalar_one_or_none()

    async def failure_mode(self) -> FailureMode:
        row = await self._status_row()
        return FailureMode(row.failure_mode) if row else FailureMode.NONE

    def _check_operation(self, operation: str) -> None:
        if operation not in self.allowed_operations:
            raise ConnectorError(f"operation '{operation}' is not allowlisted on connector '{self.name}'")

    async def _begin(self, operation: str) -> float:
        self._check_operation(operation)
        if await self.failure_mode() == FailureMode.DOWN:
            await self._record(False, 0, f"{self.name} unavailable (injected DOWN)")
            raise ConnectorError(f"{CONNECTOR_CATALOG.get(self.name, self.name)} is unavailable")
        return time.perf_counter()

    async def _end(self, started: float, ok: bool = True, error: str | None = None) -> None:
        await self._record(ok, int((time.perf_counter() - started) * 1000), error)

    async def _record(self, ok: bool, latency_ms: int, error: str | None) -> None:
        row = await self._status_row()
        if row is None:
            return
        row.last_checked_at = utcnow()
        row.latency_ms = latency_ms
        if ok:
            row.success_count += 1
            if row.failure_mode == FailureMode.NONE.value:
                row.status = ConnectorHealth.HEALTHY.value
                row.last_error = None
        else:
            row.failure_count += 1
            row.last_error = error
            row.status = ConnectorHealth.DOWN.value if row.failure_mode == FailureMode.DOWN.value else ConnectorHealth.DEGRADED.value
        await self.session.flush()
