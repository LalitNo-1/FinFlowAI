from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, status
from sqlalchemy import func, or_, select, update

from app.api.deps import DB, PageParams, require
from app.api.sorting import SEVERITY_ORDER, rank  # noqa: E402
from app.api.v1.serializers import alert_out, alert_query
from app.core.config import get_settings
from app.core.errors import NotFoundError, ValidationFailed
from app.core.security import Permission
from app.database.session import get_session_factory
from app.models import DeadLetter, RiskAlert, Transaction
from app.models.enums import AuditResult
from app.schemas.api import AlertDetail, AlertOut, IngestResponse, Page, ReplayRequest, ReplayResponse
from app.seed.scenarios import SCENARIOS, build_scenario
from app.services.audit import Actor, record_audit
from app.services.dispatch import dispatch_alert
from app.services.intake import ingest_event

router = APIRouter(prefix="/alerts", tags=["Alerts"])

SORTS = {"occurred_at": RiskAlert.occurred_at, "received_at": RiskAlert.received_at, "severity": rank(RiskAlert.severity, SEVERITY_ORDER),
         "amount": Transaction.amount, "alert_ref": RiskAlert.alert_ref}


@router.get("", response_model=Page[AlertOut], dependencies=[Depends(require(Permission.VIEW_ALERTS))])
async def list_alerts(
    db: DB, pg: PageParams,
    q: Annotated[str | None, Query(max_length=100, description="Search alert ref, transaction, account token, rule")] = None,
    severity: Annotated[str | None, Query()] = None,
    investigation_status: Annotated[str | None, Query()] = None,
    correlation_status: Annotated[str | None, Query()] = None,
    case_id: Annotated[uuid.UUID | None, Query()] = None,
    date_from: Annotated[datetime | None, Query()] = None,
    date_to: Annotated[datetime | None, Query()] = None,
    sort: Annotated[str, Query(pattern=r"^-?(occurred_at|received_at|severity|amount|alert_ref)$")] = "-received_at",
) -> Page[AlertOut]:
    query = alert_query()
    if q:
        like = f"%{q.strip()}%"
        query = query.where(or_(RiskAlert.alert_ref.ilike(like), RiskAlert.transaction_ref.ilike(like),
                                RiskAlert.account_token.ilike(like), RiskAlert.rule_code.ilike(like)))
    if severity:
        query = query.where(RiskAlert.severity.in_(severity.split(",")))
    if investigation_status:
        query = query.where(RiskAlert.investigation_status.in_(investigation_status.split(",")))
    if correlation_status:
        query = query.where(RiskAlert.correlation_status.in_(correlation_status.split(",")))
    if case_id:
        query = query.where(RiskAlert.case_id == case_id)
    if date_from:
        query = query.where(RiskAlert.occurred_at >= date_from)
    if date_to:
        query = query.where(RiskAlert.occurred_at <= date_to)
    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    col = SORTS[sort.lstrip("-")]
    query = query.order_by(col.desc().nulls_last() if sort.startswith("-") else col.asc().nulls_last(), RiskAlert.id)
    rows = (await db.execute(query.offset(pg.offset).limit(pg.page_size))).all()
    return Page(items=[alert_out(r) for r in rows], total=total, page=pg.page, page_size=pg.page_size)


@router.get("/scenarios", dependencies=[Depends(require(Permission.VIEW_ALERTS))], summary="Available synthetic replay scenarios")
async def scenarios() -> list[dict[str, str]]:
    if not get_settings().seed_on_start:
        return []
    return [{"key": k, **v} for k, v in SCENARIOS.items()]


@router.get("/dead-letters", dependencies=[Depends(require(Permission.VIEW_ALERTS))], summary="Rejected (dead-lettered) events")
async def dead_letters(db: DB, pg: PageParams) -> Page[dict[str, Any]]:
    total = (await db.execute(select(func.count()).select_from(DeadLetter))).scalar_one()
    rows = (await db.execute(select(DeadLetter).order_by(DeadLetter.created_at.desc()).offset(pg.offset).limit(pg.page_size))).scalars().all()
    items = [{"id": str(d.id), "event_id": d.event_id, "reason": d.reason, "errors": d.errors, "replayed": d.replayed,
              "source": (d.payload or {}).get("source"), "event_type": (d.payload or {}).get("event_type"),
              "created_at": d.created_at.isoformat()} for d in rows]
    return Page(items=items, total=total, page=pg.page, page_size=pg.page_size)


@router.get("/{alert_id}", response_model=AlertDetail, dependencies=[Depends(require(Permission.VIEW_ALERTS))])
async def get_alert(alert_id: uuid.UUID, db: DB) -> AlertDetail:
    row = (await db.execute(alert_query().where(RiskAlert.id == alert_id))).first()
    if row is None:
        raise NotFoundError("alert not found")
    base = alert_out(row)
    a = row[0]
    txn = (await db.execute(select(Transaction).where(Transaction.transaction_ref == a.transaction_ref))).scalar_one_or_none()
    related_q = alert_query().where(RiskAlert.id != a.id)
    related_q = related_q.where(RiskAlert.case_id == a.case_id) if a.case_id else related_q.where(
        RiskAlert.account_token == a.account_token)
    related = (await db.execute(related_q.order_by(RiskAlert.occurred_at).limit(20))).all()
    return AlertDetail(
        **base.model_dump(),
        transaction={"transaction_ref": txn.transaction_ref, "amount": str(txn.amount), "currency": txn.currency, "merchant_ref": txn.merchant_ref,
                     "device_ref": txn.device_ref, "channel": txn.channel, "status": txn.status, "ip_country": txn.ip_country,
                     "occurred_at": txn.occurred_at.isoformat()} if txn else None,
        related_alerts=[alert_out(r) for r in related],
    )


@router.post("", response_model=IngestResponse, status_code=status.HTTP_202_ACCEPTED,
             summary="Ingest a risk alert event (standard envelope)")
async def create_alert(db: DB, user: Annotated[Any, Depends(require(Permission.INGEST_ALERTS))],
                       event: Annotated[dict[str, Any], Body(examples=[{
                           "event_id": "8a4c1f8e-2d55-4a8e-9a39-0f1f3a8d1c11", "source": "risk_engine", "event_type": "transaction.risk_alert",
                           "entity_id": "TXN-L0001", "occurred_at": "2026-12-08T10:15:00Z", "schema_version": "1.0",
                           "correlation_id": "f2b8c9a0-1b3c-4d5e-8f70-112233445566",
                           "payload": {"account_token": "tok_d9e0f1a2b3c40004", "rule_code": "VELOCITY_3_IN_5M", "severity": "HIGH",
                                       "risk_signals": ["velocity"]}}])]) -> IngestResponse:
    res = await ingest_event(db, event, Actor.user(user))
    return IngestResponse(**res.model_dump())


@router.post("/replay", response_model=ReplayResponse, status_code=status.HTTP_202_ACCEPTED,
             summary="Replay a synthetic scenario, re-process existing alerts, or replay dead-lettered events")
async def replay(body: ReplayRequest, db: DB, user: Annotated[Any, Depends(require(Permission.REPLAY_ALERTS))]) -> ReplayResponse:
    actor = Actor.user(user)
    if body.scenario:
        if not get_settings().seed_on_start:
            raise ValidationFailed("Synthetic scenarios are available only when demo data is turned on")
        sc = await build_scenario(db, body.scenario)
        await record_audit(db, actor=actor, action="SCENARIO_REPLAYED", entity_type="scenario", entity_id=body.scenario,
                           detail={"account_token": sc.account_token, "events": len(sc.events), "transactions": sc.transaction_refs})
        await db.commit()
        ids, acc, dup, rej = [], 0, 0, 0
        for ev in sc.events:
            try:
                r = await ingest_event(db, ev, actor)
            except ValidationFailed:
                rej += 1
                continue
            if r.duplicate_event:
                dup += 1
            else:
                acc += 1
                ids.append(r.alert_id)
        return ReplayResponse(mode="scenario", scenario=body.scenario, account_token=sc.account_token, submitted=len(sc.events),
                              accepted=acc, duplicate_events=dup, rejected=rej, alert_ids=ids, notes=sc.notes)
    if body.alert_ids:
        found = (await db.execute(select(RiskAlert.id).where(RiskAlert.id.in_(body.alert_ids)))).scalars().all()
        await record_audit(db, actor=actor, action="ALERTS_REPLAYED", entity_type="alert", detail={"alert_ids": [str(i) for i in found]})
        await db.commit()
        for i in found:
            await dispatch_alert(str(i))
        return ReplayResponse(mode="alerts", submitted=len(body.alert_ids), accepted=len(found), duplicate_events=0,
                              rejected=len(body.alert_ids) - len(found), alert_ids=list(found))
    if body.dead_letter_ids:
        # Read everything first: ingest_event may roll the session back, which would expire loaded rows.
        rows = (await db.execute(select(DeadLetter).where(DeadLetter.id.in_(body.dead_letter_ids),
                                                          DeadLetter.replayed.is_(False)))).scalars().all()
        pending = [(d.id, d.reason, dict(d.payload or {})) for d in rows]
        await record_audit(db, actor=actor, action="DEAD_LETTERS_REPLAY_REQUESTED", entity_type="dead_letter",
                           detail={"requested": [str(i) for i in body.dead_letter_ids], "eligible": [str(p[0]) for p in pending]})
        await db.commit()
        ids, acc, dup, rej = [], 0, 0, 0
        outcomes: list[dict[str, Any]] = []
        for dl_id, reason, payload in pending:
            if reason == "WORKFLOW_VALIDATION_FAILED" and payload.get("alert_id"):
                # The event itself was stored; the workflow rejected it. Re-run the investigation for that alert.
                await dispatch_alert(str(payload["alert_id"]))
                await db.execute(update(DeadLetter).where(DeadLetter.id == dl_id).values(replayed=True))
                await db.commit()
                ids.append(uuid.UUID(str(payload["alert_id"])))
                acc += 1
                outcomes.append({"dead_letter_id": str(dl_id), "outcome": "INVESTIGATION_REDISPATCHED", "alert_id": str(payload["alert_id"])})
                continue
            try:
                # The payload was stored by the platform (from the original feed), so its source label is trusted.
                # A replay that fails again updates this dead letter rather than creating a new one per attempt.
                r = await ingest_event(db, payload, actor, trusted_payload=True, dead_letter_on_invalid=False)
            except ValidationFailed as exc:
                await db.rollback()
                await db.execute(update(DeadLetter).where(DeadLetter.id == dl_id).values(errors=(exc.details or {}).get("errors", [])))
                await db.commit()
                rej += 1
                outcomes.append({"dead_letter_id": str(dl_id), "outcome": "REJECTED_AGAIN"})
                continue
            await db.execute(update(DeadLetter).where(DeadLetter.id == dl_id).values(replayed=True))
            await db.commit()
            ids.append(r.alert_id)
            dup += int(r.duplicate_event)
            acc += int(not r.duplicate_event)
            outcomes.append({"dead_letter_id": str(dl_id), "outcome": "DUPLICATE" if r.duplicate_event else "ACCEPTED",
                             "alert_id": str(r.alert_id) if r.alert_id else None})
        await record_audit(db, actor=actor, action="DEAD_LETTERS_REPLAYED", entity_type="dead_letter",
                           result=AuditResult.SUCCESS if rej == 0 else AuditResult.FAILURE,
                           detail={"accepted": acc, "duplicates": dup, "rejected": rej, "outcomes": outcomes})
        await db.commit()
        return ReplayResponse(mode="dead_letters", submitted=len(body.dead_letter_ids), accepted=acc, duplicate_events=dup,
                              rejected=rej, alert_ids=ids)
    raise ValidationFailed("Provide one of: scenario, alert_ids, dead_letter_ids")


_ = get_session_factory  # re-exported for tests
