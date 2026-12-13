from __future__ import annotations

from typing import Any

from sqlalchemy import func, select

from app.models import AuditLog, Evidence, InvestigationCase, RiskAlert
from app.seed.scenarios import build_scenario
from app.services.audit import Actor
from app.services.intake import ingest_event


async def replay(sf: Any, name: str) -> tuple[Any, list[Any]]:
    """Build a scenario and push its events through intake (processed inline)."""
    async with sf() as s:
        sc = await build_scenario(s, name)
        await s.commit()
        results = [await ingest_event(s, ev, Actor.system("test")) for ev in sc.events]
    return sc, results


async def cases_for(sf: Any, account: str) -> list[InvestigationCase]:
    async with sf() as s:
        return list((await s.execute(select(InvestigationCase).where(InvestigationCase.account_token == account))).scalars().all())


async def alerts_for(sf: Any, account: str) -> list[RiskAlert]:
    async with sf() as s:
        return list((await s.execute(select(RiskAlert).where(RiskAlert.account_token == account))).scalars().all())


async def evidence_for(sf: Any, case_id: Any) -> list[Evidence]:
    async with sf() as s:
        return list((await s.execute(select(Evidence).where(Evidence.case_id == case_id))).scalars().all())


async def audit_actions(sf: Any, case_id: Any) -> list[str]:
    async with sf() as s:
        return list((await s.execute(select(AuditLog.action).where(AuditLog.case_id == case_id))).scalars().all())


async def count(sf: Any, model: Any, *where: Any) -> int:
    async with sf() as s:
        return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def latest_analysis(sf: Any, case_id: Any) -> Any:
    from app.models import RiskAnalysis

    async with sf() as s:
        return (await s.execute(select(RiskAnalysis).where(RiskAnalysis.case_id == case_id).order_by(RiskAnalysis.version.desc()).limit(1))).scalar_one()
