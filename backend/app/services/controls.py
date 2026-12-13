"""Operational controls: investigation kill switch and queue pause (persisted in DB)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import SystemControl

KILL_SWITCH = "investigation_kill_switch"
QUEUE_PAUSED = "queue_paused"
CONTROL_KEYS = (KILL_SWITCH, QUEUE_PAUSED)


async def get_control(session: AsyncSession, key: str) -> bool:
    row = (await session.execute(select(SystemControl).where(SystemControl.key == key))).scalar_one_or_none()
    return bool(row and row.enabled)


async def set_control(session: AsyncSession, key: str, enabled: bool, *, reason: str | None, updated_by: str) -> SystemControl:
    if key not in CONTROL_KEYS:
        raise ValueError(f"unknown control {key}")
    row = (await session.execute(select(SystemControl).where(SystemControl.key == key))).scalar_one_or_none()
    if row is None:
        row = SystemControl(key=key)
        session.add(row)
    row.enabled = enabled
    row.reason = reason
    row.updated_by = updated_by
    await session.flush()
    return row


async def all_controls(session: AsyncSession) -> dict[str, dict]:
    rows = (await session.execute(select(SystemControl))).scalars().all()
    out = {k: {"enabled": False, "reason": None, "updated_by": None, "updated_at": None} for k in CONTROL_KEYS}
    for r in rows:
        out[r.key] = {"enabled": r.enabled, "reason": r.reason, "updated_by": r.updated_by, "updated_at": r.updated_at}
    return out
