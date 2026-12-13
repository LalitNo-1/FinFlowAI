from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from app.api.deps import DB, require
from app.core.security import Permission
from app.services import metrics

router = APIRouter(prefix="/dashboard", tags=["Dashboard"], dependencies=[Depends(require(Permission.VIEW_DASHBOARD))])


@router.get("/overview", summary="KPI tiles")
async def overview(db: DB) -> dict[str, Any]:
    return await metrics.overview(db)


@router.get("/metrics", summary="Chart series: alert trend, risk distribution, case status, agent performance")
async def chart_metrics(db: DB, days: Annotated[int, Query(ge=1, le=90)] = 14) -> dict[str, Any]:
    return await metrics.charts(db, days)
