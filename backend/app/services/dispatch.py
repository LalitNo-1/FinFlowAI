"""Dispatch investigation work to the queue (or run inline for tests/CLI)."""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select, text

from app.adapters.queue import RetryLater, get_queue
from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.base import utcnow
from app.database.session import get_session_factory
from app.models import RiskAlert
from app.models.enums import AlertInvestigationStatus
from app.orchestration.runner import run_investigation
from app.services import controls

log = get_logger("finflow.dispatch")


async def dispatch_alert(alert_id: str) -> None:
    if get_settings().process_inline:
        await run_investigation(get_session_factory(), alert_id=alert_id, trigger="alert")
    else:
        await get_queue().publish({"kind": "alert", "alert_id": alert_id})


async def dispatch_case(case_id: str) -> dict[str, Any] | None:
    if get_settings().process_inline:
        return await run_investigation(get_session_factory(), case_id=case_id, trigger="manual")
    # The thread id is fixed here, so a redelivered message resumes the same checkpointed run instead of starting anew.
    await get_queue().publish({"kind": "case", "case_id": case_id, "thread_id": f"case:{case_id}:{uuid.uuid4().hex[:8]}"})
    return None


async def handle_message(msg: dict[str, Any]) -> None:
    sf = get_session_factory()
    if msg.get("kind") == "case":
        result = await run_investigation(sf, case_id=msg["case_id"], trigger="manual", thread_id=msg.get("thread_id"))
    else:
        result = await run_investigation(sf, alert_id=msg["alert_id"], trigger=msg.get("trigger", "alert"))
    if result.get("outcome") == "ALREADY_RUNNING":
        raise RetryLater(result.get("thread_id"))


async def is_paused() -> bool:
    async with get_session_factory()() as s:
        return await controls.get_control(s, controls.QUEUE_PAUSED)


RECOVERY_LOCK_ID = 7_401_202_614


STALE_SWEEP_LOCK_ID = 7_401_202_615


async def sweep_stale(older_than_minutes: int) -> int:
    """Periodic safety net (not only at startup): re-dispatch alerts left QUEUED/IN_PROGRESS longer than expected —
    e.g. a publish that failed after the alert was stored, or a message lost with its worker. One replica at a time;
    duplicates are harmless because of the run lease."""
    cutoff = utcnow() - timedelta(minutes=older_than_minutes)
    async with get_session_factory()() as s:
        if s.bind.dialect.name == "postgresql":
            if not (await s.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": STALE_SWEEP_LOCK_ID})).scalar():
                return 0
        ids = (await s.execute(select(RiskAlert.id).where(
            RiskAlert.investigation_status.in_((AlertInvestigationStatus.QUEUED.value, AlertInvestigationStatus.IN_PROGRESS.value)),
            RiskAlert.received_at < cutoff).order_by(RiskAlert.received_at).limit(500))).scalars().all()
    for i in ids:
        await dispatch_alert(str(i))
    if ids:
        log.warning("re-dispatched stale alerts", extra={"count": len(ids), "older_than_minutes": older_than_minutes})
    return len(ids)


async def requeue_pending(statuses: tuple[str, ...] | None = None) -> int:
    """Re-dispatch alerts that never finished; IN_PROGRESS runs resume from their checkpoint.

    Startup recovery (``statuses=None``) runs on one replica at a time (advisory lock) and, on a durable
    broker, does not republish QUEUED alerts — their messages are still in the queue. Duplicate dispatches
    are harmless anyway: the per-thread run lease lets only one worker execute a workflow thread.
    """
    startup = statuses is None
    if statuses is None:
        statuses = (AlertInvestigationStatus.IN_PROGRESS.value,)
        if get_settings().queue_backend == "local":
            statuses += (AlertInvestigationStatus.QUEUED.value,)  # the in-memory queue lost them on restart
    async with get_session_factory()() as s:
        if startup and s.bind.dialect.name == "postgresql":
            got = (await s.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": RECOVERY_LOCK_ID})).scalar()
            if not got:
                log.info("startup recovery already running on another replica")
                return 0
        ids = (await s.execute(select(RiskAlert.id).where(RiskAlert.investigation_status.in_(statuses)).order_by(RiskAlert.occurred_at))).scalars().all()
        if AlertInvestigationStatus.PAUSED.value in statuses:
            for a in (await s.execute(select(RiskAlert).where(RiskAlert.id.in_(ids)))).scalars():
                a.investigation_status = AlertInvestigationStatus.QUEUED.value
            await s.commit()
    for i in ids:
        await dispatch_alert(str(i))
    if ids:
        log.info("re-dispatched pending alerts", extra={"count": len(ids)})
    return len(ids)
