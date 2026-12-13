from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.agents.base import AGENT_SUPERVISOR, ALL_AGENTS
from app.api.deps import DB, PageParams, require
from app.core.errors import NotFoundError
from app.core.security import Permission
from app.models import AgentExecution, InvestigationCase
from app.schemas.api import ExecutionOut, Page

router = APIRouter(prefix="/agents", tags=["Agent Execution"], dependencies=[Depends(require(Permission.VIEW_AGENTS))])


@router.get("/summary", summary="Per-agent status summary")
async def summary(db: DB) -> list[dict[str, Any]]:
    out = []
    for name in (*ALL_AGENTS, AGENT_SUPERVISOR):
        stats = (await db.execute(select(func.count(), func.avg(AgentExecution.duration_ms), func.max(AgentExecution.started_at),
                                         func.sum(AgentExecution.retry_count))
                                  .where(AgentExecution.agent_name == name))).one()
        by_status = dict((await db.execute(select(AgentExecution.status, func.count()).where(AgentExecution.agent_name == name)
                                           .group_by(AgentExecution.status))).all())
        last = (await db.execute(select(AgentExecution).where(AgentExecution.agent_name == name)
                                 .order_by(AgentExecution.started_at.desc()).limit(1))).scalar_one_or_none()
        out.append({"agent_name": name, "executions": stats[0], "avg_duration_ms": round(float(stats[1] or 0), 1),
                    "last_execution_at": stats[2], "total_retries": int(stats[3] or 0), "by_status": by_status,
                    "last_status": last.status if last else None, "last_error": last.error if last else None})
    return out


@router.get("/executions", response_model=Page[ExecutionOut])
async def executions(
    db: DB, pg: PageParams,
    agent_name: Annotated[str | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
    case_id: Annotated[uuid.UUID | None, Query()] = None,
    correlation_id: Annotated[uuid.UUID | None, Query()] = None,
    workflow_run_id: Annotated[str | None, Query(max_length=120)] = None,
) -> Page[ExecutionOut]:
    q = select(AgentExecution, InvestigationCase.case_ref).outerjoin(InvestigationCase, InvestigationCase.id == AgentExecution.case_id)
    if agent_name:
        q = q.where(AgentExecution.agent_name == agent_name)
    if status:
        q = q.where(AgentExecution.status.in_(status.split(",")))
    if case_id:
        q = q.where(AgentExecution.case_id == case_id)
    if correlation_id:
        q = q.where(AgentExecution.correlation_id == correlation_id)
    if workflow_run_id:
        q = q.where(AgentExecution.workflow_run_id == workflow_run_id)
    total = (await db.execute(select(func.count()).select_from(q.subquery()))).scalar_one()
    rows = (await db.execute(q.order_by(AgentExecution.started_at.desc()).offset(pg.offset).limit(pg.page_size))).all()
    items = []
    for e, ref in rows:
        o = ExecutionOut.model_validate(e)
        o.case_ref = ref
        items.append(o)
    return Page(items=items, total=total, page=pg.page, page_size=pg.page_size)


@router.get("/executions/{execution_id}")
async def execution_detail(execution_id: uuid.UUID, db: DB) -> dict[str, Any]:
    e = await db.get(AgentExecution, execution_id)
    if e is None:
        raise NotFoundError("execution not found")
    run = (await db.execute(select(AgentExecution).where(AgentExecution.workflow_run_id == e.workflow_run_id)
                            .order_by(AgentExecution.started_at))).scalars().all()
    case_ref = None
    if e.case_id:
        c = await db.get(InvestigationCase, e.case_id)
        case_ref = c.case_ref if c else None
    out = ExecutionOut.model_validate(e)
    out.case_ref = case_ref
    return {"execution": out.model_dump(mode="json"), "workflow_steps": [ExecutionOut.model_validate(r).model_dump(mode="json") for r in run]}
