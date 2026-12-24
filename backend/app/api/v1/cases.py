from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import aliased

from app.adapters.blob import get_blob_store
from app.api.deps import DB, CurrentUser, IdempotencyKey, PageParams, require
from app.api.sorting import CASE_STATUS_ORDER, SEVERITY_ORDER, rank  # noqa: E402
from app.api.v1.serializers import alerts_for_case
from app.core.errors import NotFoundError
from app.core.security import Permission
from app.database.base import utcnow
from app.database.session import get_session_factory
from app.models import (
    AgentExecution,
    Approval,
    AuditLog,
    Device,
    Evidence,
    InvestigationCase,
    Merchant,
    RiskAlert,
    RiskAnalysis,
    Transaction,
    User,
)
from app.schemas.api import (
    ActionRequest,
    ApprovalOut,
    AssignRequest,
    AuditOut,
    CaseDetail,
    CaseListItem,
    CreateCaseRequest,
    DispositionApprovalRequest,
    DispositionRequest,
    EvidenceOut,
    ExecutionOut,
    InvestigateResponse,
    OperationResponse,
    Page,
    PendingDisposition,
    RiskAnalysisOut,
)
from app.services import case_service
from app.services.audit import Actor, record_audit
from app.services.dispatch import dispatch_case

router = APIRouter(prefix="/cases", tags=["Investigations"])

SORTS = {"created_at": InvestigationCase.created_at, "risk_score": InvestigationCase.risk_score, "total_amount": InvestigationCase.total_amount,
         "priority": rank(InvestigationCase.priority, SEVERITY_ORDER), "status": rank(InvestigationCase.status, CASE_STATUS_ORDER), "updated_at": InvestigationCase.updated_at,
         "evidence_completeness": InvestigationCase.evidence_completeness}


def _list_query() -> Any:
    alert_count = select(RiskAlert.case_id, func.count().label("n")).where(RiskAlert.investigation_status != "DUPLICATE") \
        .group_by(RiskAlert.case_id).subquery()
    pending = exists().where(*case_service.open_proposal_filter(utcnow())).correlate(InvestigationCase)
    return (select(InvestigationCase, User.full_name, func.coalesce(alert_count.c.n, 0), pending.label("pending_approval"))
            .outerjoin(User, User.id == InvestigationCase.assigned_to_id)
            .outerjoin(alert_count, alert_count.c.case_id == InvestigationCase.id))


def _item(row: Any) -> CaseListItem:
    c, name, n, pending = row
    item = CaseListItem.model_validate(c)
    item.assignee_name, item.alert_count, item.pending_approval = name, n, bool(pending)
    return item


@router.get("", response_model=Page[CaseListItem], dependencies=[Depends(require(Permission.VIEW_CASES))])
async def list_cases(
    db: DB, pg: PageParams, user: CurrentUser,
    status_: Annotated[str | None, Query(alias="status", description="Comma-separated statuses")] = None,
    risk_level: Annotated[str | None, Query()] = None,
    priority: Annotated[str | None, Query()] = None,
    assigned_to: Annotated[str | None, Query(description="User id, 'me' or 'unassigned'")] = None,
    evidence: Annotated[str | None, Query(pattern=r"^(complete|incomplete)$")] = None,
    date_from: Annotated[datetime | None, Query()] = None,
    date_to: Annotated[datetime | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    pending_approval: Annotated[bool | None, Query(description="Only cases with a decision waiting for a second person")] = None,
    include_historical: bool = True,
    sort: Annotated[str, Query(pattern=r"^-?(created_at|risk_score|total_amount|priority|status|updated_at|evidence_completeness)$")] = "-created_at",
) -> Page[CaseListItem]:
    query = _list_query()
    if status_:
        query = query.where(InvestigationCase.status.in_(status_.split(",")))
    if risk_level:
        query = query.where(InvestigationCase.risk_level.in_(risk_level.split(",")))
    if priority:
        query = query.where(InvestigationCase.priority.in_(priority.split(",")))
    if assigned_to == "me":
        query = query.where(InvestigationCase.assigned_to_id == user.id)
    elif assigned_to == "unassigned":
        query = query.where(InvestigationCase.assigned_to_id.is_(None))
    elif assigned_to:
        query = query.where(InvestigationCase.assigned_to_id == uuid.UUID(assigned_to))
    if evidence:
        query = query.where(InvestigationCase.is_evidence_complete.is_(evidence == "complete"))
    if date_from:
        query = query.where(InvestigationCase.created_at >= date_from)
    if date_to:
        query = query.where(InvestigationCase.created_at <= date_to)
    if q:
        like = f"%{q.strip()}%"
        query = query.where(or_(InvestigationCase.case_ref.ilike(like), InvestigationCase.account_token.ilike(like),
                                InvestigationCase.primary_transaction_ref.ilike(like)))
    if pending_approval is not None:
        waiting = exists().where(*case_service.open_proposal_filter(utcnow())).correlate(InvestigationCase)
        query = query.where(waiting if pending_approval else ~waiting)
    if not include_historical:
        query = query.where(InvestigationCase.is_historical.is_(False))
    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    col = SORTS[sort.lstrip("-")]
    query = query.order_by(col.desc().nulls_last() if sort.startswith("-") else col.asc().nulls_last(), InvestigationCase.id)
    rows = (await db.execute(query.offset(pg.offset).limit(pg.page_size))).all()
    return Page(items=[_item(r) for r in rows], total=total, page=pg.page, page_size=pg.page_size)


@router.post("", status_code=status.HTTP_201_CREATED, summary="Open a case manually from alerts (idempotent)")
async def create_case(body: CreateCaseRequest, user: Annotated[User, Depends(require(Permission.CREATE_CASE))]) -> dict[str, Any]:
    return await case_service.create_manual_case(get_session_factory(), user, body.alert_ids)


@router.get("/{case_id}", response_model=CaseDetail, dependencies=[Depends(require(Permission.VIEW_CASES))])
async def get_case(case_id: uuid.UUID, db: DB) -> CaseDetail:
    row = (await db.execute(_list_query().where(InvestigationCase.id == case_id))).first()
    if row is None:
        raise NotFoundError("case not found")
    case: InvestigationCase = row[0]
    base = _item(row)
    disp_by = await db.get(User, case.disposition_by_id) if case.disposition_by_id else None
    approved_by = await db.get(User, case.disposition_approved_by_id) if case.disposition_approved_by_id else None
    open_p = (await db.execute(select(Approval).join(InvestigationCase, InvestigationCase.id == Approval.case_id).where(
        InvestigationCase.id == case_id, *case_service.open_proposal_filter(utcnow())).order_by(Approval.created_at))).scalars().first()
    alerts = await alerts_for_case(db, case.id)
    evidence = (await db.execute(select(Evidence).where(Evidence.case_id == case.id).order_by(Evidence.observed_at))).scalars().all()
    analyses = (await db.execute(select(RiskAnalysis).where(RiskAnalysis.case_id == case.id).order_by(RiskAnalysis.version))).scalars().all()
    txn_refs = sorted({a.transaction_ref for a in alerts})
    txns = (await db.execute(select(Transaction).where(Transaction.transaction_ref.in_(txn_refs)).order_by(Transaction.occurred_at))).scalars().all()
    merchants = (await db.execute(select(Merchant).where(Merchant.merchant_ref.in_({t.merchant_ref for t in txns})))).scalars().all()
    devices = (await db.execute(select(Device).where(Device.device_ref.in_({t.device_ref for t in txns if t.device_ref})))).scalars().all()
    hist = next((e for e in evidence if e.evidence_type == "ACCOUNT_HISTORY"), None)
    prior = next((e for e in evidence if e.evidence_type == "PRIOR_CASE"), None)
    approvals = (await db.execute(select(Approval).where(Approval.case_id == case.id).order_by(Approval.created_at))).scalars().all()
    execs = (await db.execute(select(AgentExecution).where(AgentExecution.case_id == case.id).order_by(AgentExecution.started_at))).scalars().all()
    return CaseDetail(
        **base.model_dump(),
        idempotency_key=case.idempotency_key, correlation_id=case.correlation_id, correlation_key=case.correlation_key, summary=case.summary,
        missing_evidence=case.missing_evidence or [], disposition_note=case.disposition_note,
        disposition_by_name=disp_by.full_name if disp_by else None, disposition_at=case.disposition_at,
        disposition_approved_by_name=approved_by.full_name if approved_by else None,
        pending_disposition=PendingDisposition(
            approval_id=open_p.id, disposition=open_p.action_payload["disposition"], note=open_p.action_payload.get("note"),
            proposed_by_id=open_p.proposed_by_id, proposed_by=open_p.proposed_by, proposed_at=open_p.created_at,
            expires_at=open_p.expires_at) if open_p else None,
        policy_version=case.policy_version,
        verification_detail=case.verification_detail, status_history=case.status_history or [], window_start=case.window_start,
        window_end=case.window_end, version=case.version, investigation_started_at=case.investigation_started_at,
        investigation_completed_at=case.investigation_completed_at, alerts=alerts,
        evidence=[EvidenceOut.model_validate(e) for e in evidence],
        analysis=RiskAnalysisOut.model_validate(analyses[-1]) if analyses else None,
        analysis_history=[{"version": a.version, "risk_score": a.risk_score, "risk_level": a.risk_level, "created_at": a.created_at.isoformat()}
                          for a in analyses],
        transactions=[{"transaction_ref": t.transaction_ref, "amount": str(t.amount), "currency": t.currency, "merchant_ref": t.merchant_ref,
                       "device_ref": t.device_ref, "channel": t.channel, "status": t.status, "ip_country": t.ip_country,
                       "occurred_at": t.occurred_at.isoformat(), "source_system": "transaction_api"} for t in txns],
        merchants=[{"merchant_ref": m.merchant_ref, "name": m.name, "category": m.category, "mcc": m.mcc, "country": m.country,
                    "risk_tier": m.risk_tier, "source_system": "merchant_api"} for m in merchants],
        devices=[{"device_ref": d.device_ref, "device_type": d.device_type, "os": d.os, "geo_country": d.geo_country,
                  "first_seen_at": d.first_seen_at.isoformat(), "last_seen_at": d.last_seen_at.isoformat(), "is_trusted": d.is_trusted,
                  "source_system": "device_intel_api"} for d in devices],
        history={"account_history": hist.facts if hist else None, "prior": prior.facts if prior else None},
        approvals=[ApprovalOut.model_validate(a) for a in approvals],
        executions=[ExecutionOut.model_validate(e) for e in execs],
    )


@router.post("/{case_id}/investigate", response_model=InvestigateResponse, status_code=status.HTTP_202_ACCEPTED,
             summary="Re-run (or resume) the agent investigation for a case")
async def investigate(case_id: uuid.UUID, db: DB, user: Annotated[User, Depends(require(Permission.INVESTIGATE))]) -> InvestigateResponse:
    case = await db.get(InvestigationCase, case_id)
    if case is None:
        raise NotFoundError("case not found")
    # Ownership/status rules, then the policy gateway evaluates the request as the human who made it.
    await case_service.authorize_case_operation(db, user, case, "investigate")
    await case_service.gate(db, user, "UPDATE_CASE", case, {"reason": "re-investigation requested"})
    await record_audit(db, actor=Actor.user(user), action="INVESTIGATION_REQUESTED", entity_type="case", entity_id=case_id, case_id=case_id,
                       correlation_id=case.correlation_id)
    await db.commit()
    result = await dispatch_case(str(case_id))
    return InvestigateResponse(case_id=case_id, queued=result is None, outcome=(result or {}).get("outcome"),
                               thread_id=(result or {}).get("thread_id"))


@router.post("/{case_id}/assign", response_model=OperationResponse)
async def assign(case_id: uuid.UUID, body: AssignRequest, user: Annotated[User, Depends(require(Permission.ASSIGN_CASE))]) -> OperationResponse:
    res = await case_service.assign_case(get_session_factory(), user, case_id, body.analyst_id)
    return OperationResponse(**res.model_dump())


@router.post("/{case_id}/disposition", response_model=OperationResponse, summary="Record analyst disposition (verified by read-back)")
async def disposition(case_id: uuid.UUID, body: DispositionRequest,
                      user: Annotated[User, Depends(require(Permission.DISPOSITION_CASE))], idem: IdempotencyKey = None) -> OperationResponse:
    res = await case_service.record_disposition(get_session_factory(), user, case_id, body.disposition, body.note, idem)
    return OperationResponse(**res.model_dump())


@router.post("/{case_id}/disposition/approvals/{approval_id}", response_model=OperationResponse,
             summary="Approve or reject a proposed disposition (a different person), or withdraw your own")
async def decide_disposition(case_id: uuid.UUID, approval_id: uuid.UUID, body: DispositionApprovalRequest,
                             user: Annotated[User, Depends(require(Permission.DISPOSITION_CASE))]) -> OperationResponse:
    res = await case_service.decide_disposition(get_session_factory(), user, case_id, approval_id, body.decision == "approve", body.note)
    return OperationResponse(**res.model_dump())


@router.post("/{case_id}/actions", summary="Request an action through the policy gateway (prohibited actions are blocked)")
async def request_action(case_id: uuid.UUID, body: ActionRequest,
                         user: Annotated[User, Depends(require(Permission.INVESTIGATE))]) -> dict[str, Any]:
    return await case_service.request_action(get_session_factory(), user, case_id, body.action_type, body.reason)


@router.post("/{case_id}/reconcile", summary="Manual reconciliation against authoritative case state")
async def reconcile(case_id: uuid.UUID, user: Annotated[User, Depends(require(Permission.RECONCILE))]) -> dict[str, Any]:
    return await case_service.reconcile_case(get_session_factory(), user, case_id)


@router.get("/{case_id}/evidence", response_model=list[EvidenceOut], dependencies=[Depends(require(Permission.VIEW_CASES))])
async def case_evidence(case_id: uuid.UUID, db: DB) -> list[EvidenceOut]:
    if await db.get(InvestigationCase, case_id) is None:
        raise NotFoundError("case not found")
    rows = (await db.execute(select(Evidence).where(Evidence.case_id == case_id).order_by(Evidence.observed_at))).scalars().all()
    return [EvidenceOut.model_validate(e) for e in rows]


@router.get("/{case_id}/audit", response_model=list[AuditOut], dependencies=[Depends(require(Permission.VIEW_AUDIT))])
async def case_audit(case_id: uuid.UUID, db: DB) -> list[AuditOut]:
    case = await db.get(InvestigationCase, case_id)
    if case is None:
        raise NotFoundError("case not found")
    alert_ids = [str(i) for i in (await db.execute(select(RiskAlert.id).where(RiskAlert.case_id == case_id))).scalars().all()]
    rows = (await db.execute(select(AuditLog).where(or_(AuditLog.case_id == case_id, AuditLog.correlation_id == str(case.correlation_id),
                                                        (AuditLog.entity_type == "alert") & AuditLog.entity_id.in_(alert_ids)))
                             .order_by(AuditLog.occurred_at))).scalars().all()
    out = []
    for r in rows:
        a = AuditOut.model_validate(r)
        a.case_ref = case.case_ref
        out.append(a)
    return out


@router.post("/{case_id}/export", summary="Export the evidence packet to blob storage")
async def export(case_id: uuid.UUID, db: DB, user: Annotated[User, Depends(require(Permission.EXPORT_EVIDENCE))]) -> dict[str, Any]:
    detail = await get_case(case_id, db)
    audit = await case_audit(case_id, db)
    analyses = (await db.execute(select(RiskAnalysis).where(RiskAnalysis.case_id == case_id).order_by(RiskAnalysis.version))).scalars().all()
    exported_at = utcnow()
    export_id = uuid.uuid4()
    packet = {"case": detail.model_dump(mode="json"),
              # Every analysis version in full, each with the evidence it was based on, not only the latest.
              "analyses": [RiskAnalysisOut.model_validate(a).model_dump(mode="json") for a in analyses],
              "audit": [a.model_dump(mode="json") for a in audit], "exported_by": user.full_name,
              "exported_at": exported_at.isoformat(), "export_id": str(export_id)}
    # One object per export: earlier packets are never overwritten, so each export stays a fixed record.
    key = f"cases/{detail.case_ref}/evidence-packet-{exported_at.strftime('%Y%m%dT%H%M%SZ')}-{export_id.hex[:8]}.json"
    store = get_blob_store()
    await store.put_json(key, packet)
    await record_audit(db, actor=Actor.user(user), action="EVIDENCE_PACKET_EXPORTED", entity_type="case", entity_id=case_id, case_id=case_id,
                       detail={"location": key, "store": store.name, "export_id": str(export_id), "analysis_versions": len(analyses)})
    await db.commit()
    # Only the logical blob key: no host file paths or storage-account URLs leave the API.
    return {"case_ref": detail.case_ref, "location": key, "store": store.name, "export_id": str(export_id)}


_ = aliased
