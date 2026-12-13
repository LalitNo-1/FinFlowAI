"""Dashboard KPIs and chart series — all computed from the database."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.base import ALL_AGENTS
from app.database.base import utcnow
from app.models import AgentExecution, Approval, AuditLog, InvestigationCase, RiskAlert
from app.models.enums import AlertInvestigationStatus, ApprovalStatus, CaseStatus


async def overview(s: AsyncSession) -> dict[str, Any]:
    total_alerts = (await s.execute(select(func.count()).select_from(RiskAlert))).scalar_one()
    dup = (await s.execute(select(func.count()).select_from(RiskAlert).where(
        RiskAlert.investigation_status == AlertInvestigationStatus.DUPLICATE.value))).scalar_one()
    since = utcnow() - timedelta(hours=24)
    alerts_24h = (await s.execute(select(func.count()).select_from(RiskAlert).where(RiskAlert.received_at >= since))).scalar_one()
    status_counts = dict((await s.execute(select(InvestigationCase.status, func.count()).group_by(InvestigationCase.status))).all())
    total_cases = sum(status_counts.values())
    open_cases = total_cases - status_counts.get(CaseStatus.VERIFIED.value, 0)
    avg_ev = (await s.execute(select(func.avg(InvestigationCase.evidence_completeness)))).scalar_one()
    incomplete = (await s.execute(select(func.count()).select_from(InvestigationCase).where(InvestigationCase.is_evidence_complete.is_(False)))).scalar_one()
    rows = (await s.execute(select(InvestigationCase.investigation_started_at, InvestigationCase.investigation_completed_at).where(
        InvestigationCase.investigation_started_at.is_not(None), InvestigationCase.investigation_completed_at.is_not(None)))).all()
    durations = [(b - a).total_seconds() for a, b in rows if b >= a]
    avg_inv = round(sum(durations) / len(durations), 1) if durations else None
    blocked = (await s.execute(select(func.count()).select_from(Approval).where(Approval.status == ApprovalStatus.BLOCKED.value))).scalar_one()
    verified_writes = (await s.execute(select(func.count()).select_from(AuditLog).where(
        AuditLog.action.in_(["CASE_VERIFIED", "CASE_UPDATE_VERIFIED"])))).scalar_one()
    disp = dict((await s.execute(select(InvestigationCase.disposition, func.count()).where(InvestigationCase.disposition.is_not(None))
                                 .group_by(InvestigationCase.disposition))).all())
    dispositioned = sum(disp.values())
    return {
        "total_alerts": total_alerts,
        "alerts_last_24h": alerts_24h,
        "duplicate_alerts": dup,
        "duplicate_rate": round(dup / total_alerts, 3) if total_alerts else 0,
        "total_cases": total_cases,
        "open_cases": open_cases,
        "awaiting_review": status_counts.get(CaseStatus.AWAITING_APPROVAL.value, 0),
        "verified_cases": status_counts.get(CaseStatus.VERIFIED.value, 0),
        "escalated_cases": status_counts.get(CaseStatus.ESCALATED.value, 0),
        "avg_investigation_seconds": avg_inv,
        "evidence_completeness": round(float(avg_ev or 0) * 100, 1),
        "incomplete_cases": incomplete,
        "blocked_actions": blocked,
        "verified_writes": verified_writes,
        "false_positive_rate": round(disp.get("FALSE_POSITIVE", 0) / dispositioned, 3) if dispositioned else None,
        "dispositions": disp,
    }


async def charts(s: AsyncSession, days: int = 14) -> dict[str, Any]:
    start = (utcnow() - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    alerts = (await s.execute(select(RiskAlert.occurred_at, RiskAlert.investigation_status).where(RiskAlert.occurred_at >= start))).all()
    trend: dict[str, dict[str, int]] = {}
    for i in range(days):
        d = (start + timedelta(days=i)).strftime("%Y-%m-%d")
        trend[d] = {"alerts": 0, "duplicates": 0}
    for at, st in alerts:
        k = at.strftime("%Y-%m-%d")
        if k in trend:
            trend[k]["alerts"] += 1
            if st == AlertInvestigationStatus.DUPLICATE.value:
                trend[k]["duplicates"] += 1
    risk = dict((await s.execute(select(InvestigationCase.risk_level, func.count()).group_by(InvestigationCase.risk_level))).all())
    status = dict((await s.execute(select(InvestigationCase.status, func.count()).group_by(InvestigationCase.status))).all())
    agent_rows = (await s.execute(
        select(AgentExecution.agent_name, func.count(), func.avg(AgentExecution.duration_ms),
               func.sum(case((AgentExecution.status == "FAILED", 1), else_=0)))
        .where(AgentExecution.agent_name.in_(ALL_AGENTS)).group_by(AgentExecution.agent_name))).all()
    return {
        "alert_trend": [{"date": k, **v} for k, v in trend.items()],
        "risk_distribution": [{"level": lvl, "count": risk.get(lvl, 0)} for lvl in ("LOW", "MEDIUM", "HIGH", "CRITICAL")],
        "case_status": [{"status": st.value, "count": status.get(st.value, 0)} for st in CaseStatus],
        "agent_performance": [{"agent": a, "executions": n, "avg_duration_ms": round(float(d or 0), 1), "failures": int(f or 0)}
                              for a, n, d, f in agent_rows],
    }
