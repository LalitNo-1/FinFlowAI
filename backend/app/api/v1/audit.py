from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select

from app.api.deps import DB, PageParams, require
from app.core.security import Permission
from app.models import AuditLog, InvestigationCase
from app.schemas.api import AuditOut, Page

router = APIRouter(prefix="/audit", tags=["Audit"], dependencies=[Depends(require(Permission.VIEW_AUDIT))])


@router.get("", response_model=Page[AuditOut])
async def list_audit(
    db: DB, pg: PageParams,
    q: Annotated[str | None, Query(max_length=100)] = None,
    actor_type: Annotated[str | None, Query()] = None,
    action: Annotated[str | None, Query()] = None,
    result: Annotated[str | None, Query()] = None,
    correlation_id: Annotated[str | None, Query(max_length=80)] = None,
    date_from: Annotated[datetime | None, Query()] = None,
    date_to: Annotated[datetime | None, Query()] = None,
) -> Page[AuditOut]:
    query = select(AuditLog, InvestigationCase.case_ref).outerjoin(InvestigationCase, InvestigationCase.id == AuditLog.case_id)
    if q:
        like = f"%{q.strip()}%"
        query = query.where(or_(AuditLog.action.ilike(like), AuditLog.actor_name.ilike(like), AuditLog.entity_id.ilike(like),
                                InvestigationCase.case_ref.ilike(like), AuditLog.correlation_id.ilike(like)))
    if actor_type:
        query = query.where(AuditLog.actor_type.in_(actor_type.split(",")))
    if action:
        query = query.where(AuditLog.action.in_(action.split(",")))
    if result:
        query = query.where(AuditLog.result.in_(result.split(",")))
    if correlation_id:
        query = query.where(AuditLog.correlation_id == correlation_id)
    if date_from:
        query = query.where(AuditLog.occurred_at >= date_from)
    if date_to:
        query = query.where(AuditLog.occurred_at <= date_to)
    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    rows = (await db.execute(query.order_by(AuditLog.occurred_at.desc(), AuditLog.id).offset(pg.offset).limit(pg.page_size))).all()
    items = []
    for a, ref in rows:
        o = AuditOut.model_validate(a)
        o.case_ref = ref
        items.append(o)
    return Page(items=items, total=total, page=pg.page, page_size=pg.page_size)


@router.get("/actions", summary="Distinct audit action names (for filters)")
async def actions(db: DB) -> list[str]:
    return list((await db.execute(select(AuditLog.action).distinct().order_by(AuditLog.action))).scalars().all())
