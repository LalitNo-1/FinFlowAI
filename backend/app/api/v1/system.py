from __future__ import annotations

import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select, text

from app.adapters.queue import get_queue
from app.api.deps import DB, require
from app.core.config import get_settings
from app.core.errors import NotFoundError, ValidationFailed
from app.core.security import Permission
from app.database.base import utcnow
from app.llm.provider import get_llm_provider
from app.models import ConnectorStatus, User
from app.models.enums import AlertInvestigationStatus, AuditResult, ConnectorHealth, FailureMode
from app.policies.risk_policy import active_policy
from app.schemas.api import ConnectorFaultRequest, ConnectorOut, ControlRequest
from app.services import controls
from app.services.audit import Actor, record_audit
from app.services.dispatch import requeue_pending

router = APIRouter(tags=["System"])


@router.get("/health", summary="Liveness/readiness")
async def health(db: DB) -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:  # noqa: BLE001
        db_ok = False
    # Unauthenticated (probes): status only — no environment, provider or version fingerprinting.
    return {"status": "ok" if db_ok else "degraded", "database": "ok" if db_ok else "unreachable",
            "db_latency_ms": int((time.perf_counter() - t0) * 1000), "time": utcnow().isoformat()}


@router.get("/health/ready", summary="Readiness: 503 while the database is unreachable")
async def ready(db: DB, response: Response) -> dict[str, str]:
    try:
        await db.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        response.status_code = 503
        return {"status": "unavailable"}
    return {"status": "ok"}


@router.get("/system/info", summary="Platform configuration (authenticated)", dependencies=[Depends(require(Permission.VIEW_CONNECTORS))])
async def system_info(db: DB) -> dict[str, Any]:
    s = get_settings()
    return {"environment": s.environment, "profile": s.profile, "llm_provider": get_llm_provider().name,
            "queue_backend": s.queue_backend, "checkpointer": s.checkpointer, "policy_version": s.policy_version,
            "risk_policy_version": (await active_policy(db)).version}


@router.get("/connectors/status", response_model=list[ConnectorOut], dependencies=[Depends(require(Permission.VIEW_CONNECTORS))])
async def connector_status(db: DB) -> list[ConnectorOut]:
    """Read-only: live probe results are merged into the response, never written back (a GET changes nothing)."""
    rows = {r.connector_name: ConnectorOut.model_validate(r) for r in (await db.execute(select(ConnectorStatus))).scalars().all()}
    now = utcnow()
    pg = rows.get("postgresql")
    if pg:
        t0 = time.perf_counter()
        try:
            await db.execute(text("SELECT 1"))
            pg_status, pg_error = ConnectorHealth.HEALTHY.value, None
        except Exception as exc:  # noqa: BLE001
            pg_status, pg_error = ConnectorHealth.DOWN.value, type(exc).__name__
        rows["postgresql"] = pg.model_copy(update={"status": pg_status, "last_error": pg_error, "last_checked_at": now,
                                                   "latency_ms": int((time.perf_counter() - t0) * 1000)})
    llm = rows.get("llm_provider")
    if llm:
        provider = get_llm_provider()
        update: dict[str, Any] = {"display_name": f"LLM Provider ({provider.name})", "is_mock": provider.name == "mock", "last_checked_at": now}
        if llm.failure_mode == FailureMode.NONE.value:
            update["status"] = ConnectorHealth.HEALTHY.value
        rows["llm_provider"] = llm.model_copy(update=update)
    order = ["risk_feed", "transaction_api", "merchant_api", "device_intel_api", "case_management_api", "postgresql", "llm_provider"]
    return [rows[k] for k in order if k in rows]


@router.post("/connectors/{name}/fault", response_model=ConnectorOut, summary="Inject a connector fault (demo / resilience testing)")
async def inject_fault(name: str, body: ConnectorFaultRequest, db: DB,
                       user: Annotated[User, Depends(require(Permission.MANAGE_SYSTEM))]) -> ConnectorOut:
    row = (await db.execute(select(ConnectorStatus).where(ConnectorStatus.connector_name == name))).scalar_one_or_none()
    if row is None:
        raise NotFoundError("connector not found")
    if name == "postgresql":
        raise ValidationFailed("fault injection is not supported for PostgreSQL")
    prev = row.failure_mode
    row.failure_mode = body.failure_mode
    row.status = {"NONE": "HEALTHY", "DOWN": "DOWN"}.get(body.failure_mode, "DEGRADED")
    row.last_error = None if body.failure_mode == "NONE" else f"fault injected: {body.failure_mode}"
    await record_audit(db, actor=Actor.user(user), action="CONNECTOR_FAULT_SET", entity_type="connector", entity_id=name,
                       previous_state={"failure_mode": prev}, new_state={"failure_mode": body.failure_mode})
    await db.commit()
    return ConnectorOut.model_validate(row)


@router.get("/system/controls", dependencies=[Depends(require(Permission.VIEW_CONNECTORS))])
async def get_controls(db: DB) -> dict[str, Any]:
    q = get_queue()
    return {"controls": await controls.all_controls(db), "queue_depth": q.depth(),
            "processed": getattr(q, "processed", None), "failed": getattr(q, "failed", None)}


@router.put("/system/controls/{key}", summary="Engage/release the kill switch or pause the queue")
async def set_controls(key: str, body: ControlRequest, db: DB, user: Annotated[User, Depends(require(Permission.MANAGE_SYSTEM))]) -> dict[str, Any]:
    if key not in controls.CONTROL_KEYS:
        raise NotFoundError("unknown control")
    prev = await controls.get_control(db, key)
    await controls.set_control(db, key, body.enabled, reason=body.reason, updated_by=user.full_name)
    await record_audit(db, actor=Actor.user(user), action="SYSTEM_CONTROL_CHANGED", entity_type="system_control", entity_id=key,
                       previous_state={"enabled": prev}, new_state={"enabled": body.enabled}, result=AuditResult.SUCCESS,
                       detail={"reason": body.reason})
    await db.commit()
    resumed = 0
    if key == controls.KILL_SWITCH and prev and not body.enabled:
        resumed = await requeue_pending((AlertInvestigationStatus.PAUSED.value,))
    return {"key": key, "enabled": body.enabled, "resumed_alerts": resumed}
