"""Human-initiated case operations: disposition, assignment, action requests, reconciliation.

Every operation: RBAC (API layer) → Policy Gateway → idempotent write via Case Management API
(reconcile-before-retry) → authoritative read-back verification → audit. Failures escalate.
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.base import AGENT_SAFETY, AgentContext
from app.agents.case_orchestrator import CaseOrchestratorAgent, history
from app.connectors.case_management import (
    CaseManagementAPI,
    CaseSnapshot,
    WriteReceipt,
    applied_update_keys,
    lock_case,
    write_with_reconciliation,
)
from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError, PermissionDenied, PolicyViolation, ValidationFailed
from app.core.security import Permission, Role, has_permission
from app.database.base import utcnow
from app.models import Approval, InvestigationCase, RiskAlert, User
from app.models.enums import ActorType, AlertInvestigationStatus, ApprovalStatus, AuditResult, CaseStatus, Disposition
from app.policies.gateway import ADVISORY_ACTIONS, get_policy_gateway
from app.services.audit import Actor, record_audit

DISPOSITION_TARGET = {
    Disposition.CONFIRMED_SUSPICIOUS: CaseStatus.VERIFIED,
    Disposition.FALSE_POSITIVE: CaseStatus.VERIFIED,
    Disposition.NEEDS_FURTHER_INVESTIGATION: CaseStatus.AWAITING_APPROVAL,
    Disposition.ESCALATED: CaseStatus.ESCALATED,
}
DISPOSABLE_STATUSES = {CaseStatus.AWAITING_APPROVAL.value, CaseStatus.ESCALATED.value, CaseStatus.VERIFIED.value}


class OperationResult(BaseModel):
    case_id: uuid.UUID
    case_ref: str
    status: str
    verified: bool
    checks: list[dict[str, Any]]
    reconciled: bool = False
    attempts: int = 1
    idempotent_replay: bool = False
    pending_approval: bool = False  # recorded as a proposal; nothing changes until a second person approves
    approval_id: uuid.UUID | None = None


DISPOSITION_APPROVAL = "DISPOSITION_APPROVAL"  # Approval.action_type of a dual-control proposal


@dataclass
class DispositionWrite:
    """One authorised disposition, ready to be written."""

    case_id: uuid.UUID
    case_ref: str
    version: int
    correlation_id: uuid.UUID
    prev: dict[str, Any]
    disposition: Disposition
    note: str | None
    decided_by: User
    approved_by: User | None
    ikey: str
    resuming: bool


SUPERVISORY_ROLES = {Role.SUPERVISOR.value, Role.ADMIN.value}


async def authorize_case_operation(session: AsyncSession, user: User, case: InvestigationCase, operation: str, *,
                                   resuming: bool = False) -> None:
    """Object-level authorization for human case operations (on top of role permissions and the policy gateway).

    * Analysts act only on cases assigned to them — never on someone else's or on unassigned cases.
    * Leaving ESCALATED (the supervisor exception queue) requires a supervisor or admin.
    * Analysts may override only their own disposition; overriding another user's decision needs a supervisor.
    * Nothing may race a disposition write that is in flight (EXECUTING).
    """
    supervisory = user.role in SUPERVISORY_ROLES
    status = case.status
    reason: str | None = None
    if not supervisory and case.assigned_to_id != user.id:
        reason = ("This case is unassigned; a supervisor must assign it before an analyst can act on it."
                  if case.assigned_to_id is None else "Analysts may only act on cases assigned to them; ask a supervisor to reassign.")
    elif status == CaseStatus.EXECUTING.value and resuming:
        pass  # the caller's own interrupted disposition (same idempotency key) is being completed
    elif status == CaseStatus.EXECUTING.value:
        raise ConflictError("a disposition is being applied to this case; try again shortly")
    elif operation == "disposition":
        if status not in DISPOSABLE_STATUSES:
            raise ConflictError(f"case in status {status} cannot be dispositioned yet")
        if not supervisory and status == CaseStatus.ESCALATED.value:
            reason = "Escalated cases are decided by a supervisor."
        elif not supervisory and status == CaseStatus.VERIFIED.value and case.disposition_by_id not in (None, user.id):
            reason = "Overriding another user's disposition requires a supervisor."
    elif operation == "investigate":
        if status == CaseStatus.VERIFIED.value:
            raise ConflictError("case is verified; record a new disposition to reopen it")
        if not supervisory and status == CaseStatus.ESCALATED.value:
            reason = "Only a supervisor can re-investigate an escalated case."
    elif operation == "escalate":
        if status == CaseStatus.ESCALATED.value:
            raise ConflictError("case is already escalated")
        if not supervisory and status == CaseStatus.VERIFIED.value:
            reason = "Reopening a verified case requires a supervisor."
    if reason:
        await record_audit(session, actor=Actor.user(user), action="CASE_OPERATION_DENIED", entity_type="case", entity_id=case.id,
                           case_id=case.id, result=AuditResult.REJECTED, correlation_id=case.correlation_id,
                           detail={"operation": operation, "status": status, "reason": reason})
        await session.commit()
        raise PermissionDenied(reason)


def _key(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:40]


async def _gate(session: AsyncSession, user: User, action: str, case: InvestigationCase | None, payload: dict[str, Any],
                key: str | None = None) -> None:
    """Evaluate a human-requested action. With ``key`` (the operation's idempotency key), a client retry of the same
    operation reuses the decision already recorded instead of adding a second approval row."""
    decision = get_policy_gateway().evaluate(action, actor_type=ActorType.USER, actor=user.full_name, role=Role(user.role))
    approval_key = f"policy:{_key(key)}" if key else None  # fixed length whatever the client key
    if approval_key and (await session.execute(select(Approval.id).where(Approval.idempotency_key == approval_key))).first():
        if decision.allowed:
            return  # already decided and recorded for this exact operation
    else:
        session.add(Approval(
            case_id=case.id if case else None, action_type=decision.action_type, proposed_by=user.full_name,
            status=(ApprovalStatus.APPROVED if decision.allowed else ApprovalStatus.BLOCKED).value, reason=decision.reason,
            policy_version=decision.policy_version, action_payload={**payload, "rule": decision.rule},
            decided_by_id=user.id if decision.allowed else None, decided_at=utcnow(), idempotency_key=approval_key,
        ))
    await record_audit(session, actor=Actor.user(user), action="POLICY_ALLOWED" if decision.allowed else "POLICY_BLOCKED",
                       entity_type="action", entity_id=decision.action_type, case_id=case.id if case else None,
                       result=AuditResult.SUCCESS if decision.allowed else AuditResult.BLOCKED,
                       correlation_id=case.correlation_id if case else None,
                       detail={"rule": decision.rule, "reason": decision.reason, "policy_version": decision.policy_version})
    await session.commit()
    if not decision.allowed:
        raise PolicyViolation(decision.reason, details={"action_type": decision.action_type, "rule": decision.rule,
                                                        "policy_version": decision.policy_version})


gate = _gate  # public alias for API-layer checks


async def _update_verified(api: CaseManagementAPI, case_id: uuid.UUID, changes: dict[str, Any], key: str, expected_version: int | None,
                           entry: dict[str, Any] | None) -> tuple[WriteReceipt, int, bool]:
    async def reconcile() -> WriteReceipt | None:
        snap = await api.get_case(case_id)
        if key in snap.applied_update_keys:
            return WriteReceipt(case_id=snap.id, case_ref=snap.case_ref, operation="update_case", version=snap.version, reconciled=True, key=key)
        return None

    return await write_with_reconciliation(
        lambda: api.update_case(case_id, changes, update_key=key, expected_version=expected_version, history_entry=entry), reconcile)


def _check(name: str, expected: Any, actual: Any) -> dict[str, Any]:
    return {"name": name, "expected": expected, "actual": actual, "passed": expected == actual}


async def record_disposition(sf: async_sessionmaker[AsyncSession], user: User, case_id: uuid.UUID, disposition: Disposition,
                             note: str | None, idempotency_key: str | None = None) -> OperationResult:
    async with sf() as s:
        case = await s.get(InvestigationCase, case_id)
        if case is None:
            raise NotFoundError("case not found")
        # Default key: stable across client retries of the same decision (no version in it — the first write bumps
        # the version), but distinct from a later decision on the same case (previous decision timestamp).
        prior = case.disposition_at.isoformat() if case.disposition_at else "none"
        ikey = idempotency_key or _key("disposition", case.id, disposition.value, note or "", user.id, prior)
        applied = await applied_update_keys(s, case)
        same_decision_in_effect = (
            idempotency_key is None and case.disposition == disposition.value and (case.disposition_note or None) == (note or None)
            and case.disposition_by_id == user.id and case.status == DISPOSITION_TARGET[disposition].value
        )
        if f"{ikey}:final" in applied or same_decision_in_effect:
            # Exact replay, or a key-less client retry of the decision that is already in effect.
            return OperationResult(case_id=case.id, case_ref=case.case_ref, status=case.status, verified=True, checks=[], idempotent_replay=True)
        # A retry of a disposition that crashed between its two writes resumes it instead of leaving the case
        # stuck in EXECUTING (which would block every other operation until reconciliation).
        resuming = case.status == CaseStatus.EXECUTING.value and f"{ikey}:executing" in applied
        await authorize_case_operation(s, user, case, "disposition", resuming=resuming)
        await _gate(s, user, "RECORD_DISPOSITION", case, {"disposition": disposition.value}, key=ikey)
        if disposition.value in get_settings().dual_control_dispositions:
            return await _propose_disposition(s, user, case_id, disposition, note, ikey)
        write = DispositionWrite(
            case_id=case.id, case_ref=case.case_ref, version=case.version, correlation_id=case.correlation_id,
            prev={"status": case.status, "disposition": case.disposition}, disposition=disposition, note=note, decided_by=user,
            approved_by=None, ikey=ikey, resuming=resuming)
    return await _apply_disposition(sf, write)


def open_proposal_filter(now: Any) -> tuple[Any, ...]:
    """SQL conditions for a proposal that can still be approved. Join/correlate with InvestigationCase."""
    return (Approval.action_type == DISPOSITION_APPROVAL, Approval.status == ApprovalStatus.PENDING.value,
            Approval.case_id == InvestigationCase.id, Approval.expires_at > now, Approval.case_version == InvestigationCase.version)


async def _propose_disposition(s: AsyncSession, user: User, case_id: uuid.UUID, disposition: Disposition, note: str | None,
                               ikey: str) -> OperationResult:
    case = await lock_case(s, case_id)  # serialises proposals, so a case never has two open ones
    assert case is not None
    now = utcnow()
    proposals = (await s.execute(select(Approval).where(
        Approval.case_id == case.id, Approval.action_type == DISPOSITION_APPROVAL,
        Approval.status.in_([ApprovalStatus.PENDING.value, ApprovalStatus.APPROVED.value])))).scalars().all()
    for p in proposals:
        if p.status == ApprovalStatus.APPROVED.value:
            if p.action_payload.get("request_key") == ikey:  # late client retry of a request already approved
                return OperationResult(case_id=case.id, case_ref=case.case_ref, status=case.status, verified=True, checks=[],
                                       idempotent_replay=True, approval_id=p.id)
            continue
        if p.case_version != case.version or (p.expires_at and p.expires_at <= now):
            p.status, p.decided_at, p.reason = ApprovalStatus.EXPIRED.value, now, "Case changed or time limit passed before a decision"
            continue
        same = (p.proposed_by_id == user.id and p.action_payload.get("disposition") == disposition.value
                and p.action_payload.get("note") == note)
        if not same:
            raise ConflictError("a decision on this case is already waiting for approval; it must be approved, rejected or withdrawn first")
        return OperationResult(case_id=case.id, case_ref=case.case_ref, status=case.status, verified=True, checks=[],
                               idempotent_replay=True, pending_approval=True, approval_id=p.id)
    approval = Approval(
        id=uuid.uuid4(), case_id=case.id, action_type=DISPOSITION_APPROVAL, proposed_by=user.full_name, proposed_by_id=user.id,
        status=ApprovalStatus.PENDING.value, reason="Waiting for a second person", policy_version=get_policy_gateway().policy_version,
        case_version=case.version, action_payload={"disposition": disposition.value, "note": note, "request_key": ikey},
        expires_at=now + timedelta(hours=get_settings().approval_expiry_hours))
    s.add(approval)
    await record_audit(s, actor=Actor.user(user), action="DISPOSITION_PROPOSED", entity_type="case", entity_id=case.id, case_id=case.id,
                       correlation_id=case.correlation_id, new_state={"proposed_disposition": disposition.value},
                       detail={"approval_id": str(approval.id), "note": note, "case_version": case.version})
    await s.commit()
    return OperationResult(case_id=case.id, case_ref=case.case_ref, status=case.status, verified=True, checks=[], pending_approval=True,
                           approval_id=approval.id)


async def decide_disposition(sf: async_sessionmaker[AsyncSession], user: User, case_id: uuid.UUID, approval_id: uuid.UUID, approve: bool,
                             note: str | None) -> OperationResult:
    """Second-person decision on a proposed disposition. The proposer may withdraw it but can never approve it, and an
    approval counts only for the exact case state that was proposed."""
    ikey = f"approval:{approval_id}"
    async with sf() as s:
        case = await s.get(InvestigationCase, case_id)
        approval = await s.get(Approval, approval_id)
        if case is None or approval is None or approval.case_id != case_id or approval.action_type != DISPOSITION_APPROVAL:
            raise NotFoundError("approval request not found")
        own = approval.proposed_by_id == user.id
        if own and approve:
            await record_audit(s, actor=Actor.user(user), action="CASE_OPERATION_DENIED", entity_type="case", entity_id=case_id,
                               case_id=case_id, result=AuditResult.REJECTED, correlation_id=case.correlation_id,
                               detail={"operation": "approve_disposition", "reason": "self-approval", "approval_id": str(approval_id)})
            await s.commit()
            raise PermissionDenied("You proposed this decision; a different person must approve it.")
        if not own:
            await _gate(s, user, "APPROVE_DISPOSITION", case, {"approval_id": str(approval_id), "approve": approve},
                        key=f"{ikey}:{user.id}:{approve}")

        case = await lock_case(s, case_id)
        assert case is not None
        await s.refresh(approval, with_for_update=True)
        applied = await applied_update_keys(s, case)
        if approval.status == ApprovalStatus.APPROVED.value and approve and approval.decided_by_id == user.id:
            if f"{ikey}:final" in applied:
                return OperationResult(case_id=case.id, case_ref=case.case_ref, status=case.status, verified=True, checks=[],
                                       idempotent_replay=True, approval_id=approval_id)
            # Approved earlier but the write was interrupted: carry on below.
        elif approval.status != ApprovalStatus.PENDING.value:
            raise ConflictError(f"this approval request is already {approval.status.lower()}")

        started = case.status == CaseStatus.EXECUTING.value and f"{ikey}:executing" in applied
        proposer = await s.get(User, approval.proposed_by_id) if approval.proposed_by_id else None
        void: str | None = None
        if not approve:
            pass
        elif not started and approval.case_version != case.version:
            void = "the case changed after this decision was proposed; review it and propose again"
        elif approval.status == ApprovalStatus.PENDING.value and approval.expires_at and approval.expires_at <= utcnow():
            void = "the approval time limit has passed; propose the decision again"
        elif proposer is None or not proposer.is_active or not has_permission(proposer.role, Permission.DISPOSITION_CASE):
            void = "the person who proposed this decision can no longer make it"
        if void:
            approval.status, approval.decided_at, approval.reason = ApprovalStatus.EXPIRED.value, utcnow(), void
            await record_audit(s, actor=Actor.user(user), action="DISPOSITION_APPROVAL_EXPIRED", entity_type="case", entity_id=case_id,
                               case_id=case_id, result=AuditResult.REJECTED, correlation_id=case.correlation_id,
                               detail={"approval_id": str(approval_id), "reason": void})
            await s.commit()
            raise ConflictError(void)

        disposition = Disposition(approval.action_payload["disposition"])
        if approval.status == ApprovalStatus.PENDING.value:
            # Conditional update: of two people deciding at the same moment, exactly one succeeds on any database.
            won = await s.execute(
                update(Approval).where(Approval.id == approval_id, Approval.status == ApprovalStatus.PENDING.value).values(
                    status=(ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED).value, decided_by_id=user.id, decided_at=utcnow(),
                    reason=note or ("Approved" if approve else "Withdrawn by the proposer" if own else "Rejected"))
                .execution_options(synchronize_session=False))
            if won.rowcount != 1:  # type: ignore[attr-defined]
                raise ConflictError("someone else has just decided this approval request")
            action = "DISPOSITION_APPROVED" if approve else "DISPOSITION_WITHDRAWN" if own else "DISPOSITION_REJECTED"
            await record_audit(s, actor=Actor.user(user), action=action, entity_type="case", entity_id=case_id, case_id=case_id,
                               correlation_id=case.correlation_id,
                               detail={"approval_id": str(approval_id), "disposition": disposition.value, "note": note,
                                       "proposed_by": approval.proposed_by})
        if not approve:
            await s.commit()
            return OperationResult(case_id=case.id, case_ref=case.case_ref, status=case.status, verified=True, checks=[], approval_id=approval_id)
        assert proposer is not None
        write = DispositionWrite(
            case_id=case.id, case_ref=case.case_ref, version=case.version, correlation_id=case.correlation_id,
            prev={"status": case.status, "disposition": case.disposition}, disposition=disposition, note=approval.action_payload.get("note"),
            decided_by=proposer, approved_by=user, ikey=ikey, resuming=started)
        await s.commit()
    res = await _apply_disposition(sf, write)
    return res.model_copy(update={"approval_id": approval_id})


async def _apply_disposition(sf: async_sessionmaker[AsyncSession], w: DispositionWrite) -> OperationResult:
    user, case_id, disposition, note, ikey = w.decided_by, w.case_id, w.disposition, w.note, w.ikey
    # The person whose request performs the write is the actor: the approver when there is one.
    actor = Actor.user(w.approved_by or user)
    api = CaseManagementAPI(sf, actor=actor)
    version, corr, case_ref, prev, resuming = w.version, w.correlation_id, w.case_ref, w.prev, w.resuming
    approver_id = w.approved_by.id if w.approved_by else None
    # 1) EXECUTING
    if resuming:
        r1 = WriteReceipt(case_id=case_id, case_ref=case_ref, operation="update_case", version=version, reconciled=True, key=f"{ikey}:executing")
        a1, rec1 = 0, True
    else:
        r1, a1, rec1 = await _update_verified(api, case_id, {"status": CaseStatus.EXECUTING.value}, f"{ikey}:executing", version,
                                              history(CaseStatus.EXECUTING, user.full_name, f"applying disposition {disposition.value}"))
    # 2) apply disposition fields + target status
    target = DISPOSITION_TARGET[disposition]
    changes = {"disposition": disposition.value, "disposition_note": note, "disposition_by_id": user.id, "disposition_at": utcnow(),
               "disposition_approved_by_id": approver_id, "status": target.value}
    r2, a2, rec2 = await _update_verified(api, case_id, changes, f"{ikey}:final", r1.version, history(target, user.full_name, note))
    # 3) authoritative read-back
    snap: CaseSnapshot = await api.get_case(case_id)
    checks = [
        _check("disposition_persisted", disposition.value, snap.disposition),
        _check("note_persisted", note, snap.disposition_note),
        _check("status_transition", target.value, snap.status),
        *([_check("approver_persisted", str(approver_id), str(snap.disposition_approved_by_id))] if approver_id else []),
        {"name": "update_key_applied", "expected": True, "actual": f"{ikey}:final" in snap.applied_update_keys,
         "passed": f"{ikey}:final" in snap.applied_update_keys},
    ]
    verified = all(c["passed"] for c in checks)
    orch = CaseOrchestratorAgent(AgentContext(session_factory=sf, run_id=f"disposition:{ikey}", correlation_id=str(corr)))
    async with sf() as s:
        case = await s.get(InvestigationCase, case_id)
        assert case is not None
        case.verification_status = "PASSED" if verified else "FAILED"
        case.verification_detail = {"checks": checks, "verified_at": utcnow().isoformat(), "operation": "disposition"}
        await record_audit(s, actor=actor, action="DISPOSITION_RECORDED", entity_type="case", entity_id=case_id, case_id=case_id,
                           previous_state=prev, new_state={"status": snap.status, "disposition": snap.disposition},
                           correlation_id=corr, result=AuditResult.SUCCESS if verified else AuditResult.FAILURE,
                           detail={"note": note, "idempotency_key": ikey, "attempts": a1 + a2, "reconciled": rec1 or rec2,
                                   "decided_by": user.full_name, "approved_by": w.approved_by.full_name if w.approved_by else None})
        # A decision that has taken effect makes any other open proposal on the case meaningless.
        await s.execute(update(Approval).where(Approval.case_id == case_id, Approval.action_type == DISPOSITION_APPROVAL,
                                               Approval.status == ApprovalStatus.PENDING.value)
                        .values(status=ApprovalStatus.EXPIRED.value, decided_at=utcnow(), reason="Superseded by another decision"))
        await record_audit(s, actor=Actor.agent(AGENT_SAFETY), action="CASE_UPDATE_VERIFIED" if verified else "CASE_UPDATE_VERIFICATION_FAILED",
                           entity_type="case", entity_id=case_id, case_id=case_id, new_state={"status": snap.status},
                           correlation_id=corr, result=AuditResult.SUCCESS if verified else AuditResult.FAILURE,
                           detail={"checks": checks})
        await s.commit()
    if not verified:
        await orch.escalate(case_id, "Disposition read-back verification failed", correlation_id=str(corr),
                            actor=Actor.agent(AGENT_SAFETY), verification={"checks": checks})
        snap = await api.get_case(case_id)
    return OperationResult(case_id=case_id, case_ref=snap.case_ref, status=snap.status, verified=verified, checks=checks,
                           reconciled=rec1 or rec2, attempts=a1 + a2)


async def assign_case(sf: async_sessionmaker[AsyncSession], user: User, case_id: uuid.UUID, analyst_id: uuid.UUID) -> OperationResult:
    api = CaseManagementAPI(sf, actor=Actor.user(user))
    async with sf() as s:
        case = await s.get(InvestigationCase, case_id)
        if case is None:
            raise NotFoundError("case not found")
        analyst = await s.get(User, analyst_id)
        if analyst is None or not analyst.is_active or analyst.role not in (Role.ANALYST.value, Role.SUPERVISOR.value):
            raise ValidationFailed("assignee must be an active analyst or supervisor")
        key = _key("assign", case.id, analyst_id, case.version)
        await _gate(s, user, "ASSIGN_CASE", case, {"assignee": str(analyst_id)}, key=key)
        prev = {"assigned_to_id": str(case.assigned_to_id) if case.assigned_to_id else None}
        version, corr = case.version, case.correlation_id
    r, attempts, rec = await _update_verified(api, case_id, {"assigned_to_id": analyst_id}, key, version, None)
    snap = await api.get_case(case_id)
    checks = [_check("assignee_persisted", str(analyst_id), str(snap.assigned_to_id))]
    async with sf() as s:
        await record_audit(s, actor=Actor.user(user), action="CASE_ASSIGNED", entity_type="case", entity_id=case_id, case_id=case_id,
                           previous_state=prev, new_state={"assigned_to_id": str(analyst_id), "assignee": analyst.full_name},
                           correlation_id=corr, result=AuditResult.SUCCESS if checks[0]["passed"] else AuditResult.FAILURE,
                           detail={"verified": checks[0]["passed"]})
        await s.commit()
    return OperationResult(case_id=case_id, case_ref=snap.case_ref, status=snap.status, verified=checks[0]["passed"], checks=checks,
                           reconciled=rec, attempts=attempts)


async def request_action(sf: async_sessionmaker[AsyncSession], user: User, case_id: uuid.UUID, action_type: str, reason: str | None) -> dict[str, Any]:
    """Generic action request routed through the policy gateway. Prohibited actions are always blocked."""
    async with sf() as s:
        case = await s.get(InvestigationCase, case_id)
        if case is None:
            raise NotFoundError("case not found")
        if action_type.upper() == "ESCALATE_CASE":
            await authorize_case_operation(s, user, case, "escalate")
        await _gate(s, user, action_type, case, {"reason": reason})
        corr = case.correlation_id
    a = action_type.upper()
    if a == "ESCALATE_CASE":
        orch = CaseOrchestratorAgent(AgentContext(session_factory=sf, run_id=f"escalate:{uuid.uuid4().hex[:8]}"))
        await orch.escalate(case_id, reason or "Escalated by user", correlation_id=str(corr), actor=Actor.user(user))
        return {"action_type": a, "status": "EXECUTED"}
    if a in ADVISORY_ACTIONS:
        async with sf() as s:
            await record_audit(s, actor=Actor.user(user), action=a, entity_type="case", entity_id=case_id, case_id=case_id,
                               correlation_id=corr, detail={"reason": reason, "note": "recorded as a task for the analyst queue"})
            await s.commit()
        return {"action_type": a, "status": "RECORDED"}
    return {"action_type": a, "status": "APPROVED_USE_DEDICATED_ENDPOINT"}


async def create_manual_case(sf: async_sessionmaker[AsyncSession], user: User, alert_ids: list[uuid.UUID]) -> dict[str, Any]:
    from app.agents.alert_correlator import correlation_id_for, correlation_key_for

    async with sf() as s:
        alerts = list((await s.execute(select(RiskAlert).where(RiskAlert.id.in_(alert_ids)))).scalars().all())
        if not alerts or len(alerts) != len(set(alert_ids)):
            raise NotFoundError("one or more alerts not found")
        if len({a.account_token for a in alerts}) != 1:
            raise ValidationFailed("all alerts in a case must share the same tokenized account")
        cased = [a.alert_ref for a in alerts if a.case_id is not None]
        if cased:
            raise ConflictError(f"alerts already belong to a case: {', '.join(cased)}")
        await _gate(s, user, "CREATE_CASE", None, {"alert_ids": [str(a) for a in alert_ids]})
        anchor = min(alerts, key=lambda a: (a.occurred_at, str(a.event_id)))
        ikey = f"case:v1:{anchor.account_token}:{anchor.event_id}"
        existing = (await s.execute(select(InvestigationCase).where(InvestigationCase.idempotency_key == ikey))).scalar_one_or_none()
        if existing:
            return {"case_id": str(existing.id), "case_ref": existing.case_ref, "idempotent_replay": True}
        corr = correlation_id_for(ikey)
        case = InvestigationCase(
            case_ref=f"CASE-{utcnow():%Y%m%d}-{uuid.uuid4().hex[:6].upper()}", idempotency_key=ikey, correlation_id=corr,
            correlation_key=correlation_key_for(anchor.account_token), account_token=anchor.account_token,
            status=CaseStatus.RECEIVED.value, priority="MEDIUM", policy_version=get_policy_gateway().policy_version,
            window_start=min(a.occurred_at for a in alerts), window_end=max(a.occurred_at for a in alerts),
            status_history=[history(CaseStatus.RECEIVED, user.full_name, "case opened manually")],
        )
        s.add(case)
        await s.flush()
        for a in alerts:
            a.case_id = case.id
            a.correlation_id = corr
            a.investigation_status = AlertInvestigationStatus.CASED.value
        await record_audit(s, actor=Actor.user(user), action="CASE_CREATED_MANUAL", entity_type="case", entity_id=case.id, case_id=case.id,
                           new_state={"status": case.status}, correlation_id=corr, detail={"alerts": [a.alert_ref for a in alerts]})
        await s.commit()
        return {"case_id": str(case.id), "case_ref": case.case_ref, "idempotent_replay": False}


async def reconcile_case(sf: async_sessionmaker[AsyncSession], user: User, case_id: uuid.UUID) -> dict[str, Any]:
    """Manual reconciliation: compare authoritative case state with workflow expectations and repair safe drift."""
    api = CaseManagementAPI(sf, actor=Actor.user(user))
    snap = await api.get_case(case_id)
    findings: list[dict[str, Any]] = []
    repaired: list[str] = []
    async with sf() as s:
        case = await s.get(InvestigationCase, case_id)
        assert case is not None
        last = (case.status_history or [{}])[-1].get("status")
        if last and last != snap.status:
            findings.append({"issue": "status_history_mismatch", "history": last, "authoritative": snap.status})
        if snap.status == CaseStatus.EXECUTING.value and case.updated_at < utcnow() - timedelta(minutes=5):
            findings.append({"issue": "stuck_executing", "since": case.updated_at.isoformat()})
        alerts = (await s.execute(select(RiskAlert).where(RiskAlert.case_id == case_id))).scalars().all()
        for a in alerts:
            if a.investigation_status in (AlertInvestigationStatus.QUEUED.value, AlertInvestigationStatus.IN_PROGRESS.value):
                a.investigation_status = AlertInvestigationStatus.CASED.value
                repaired.append(f"alert {a.alert_ref} marked CASED")
        await record_audit(s, actor=Actor.user(user), action="CASE_RECONCILED", entity_type="case", entity_id=case_id, case_id=case_id,
                           correlation_id=case.correlation_id, result=AuditResult.SUCCESS if not findings else AuditResult.FAILURE,
                           detail={"findings": findings, "repaired": repaired, "authoritative_status": snap.status})
        await s.commit()
    if any(f["issue"] == "stuck_executing" for f in findings):
        orch = CaseOrchestratorAgent(AgentContext(session_factory=sf, run_id=f"reconcile:{uuid.uuid4().hex[:8]}"))
        await orch.escalate(case_id, "Reconciliation found case stuck in EXECUTING", correlation_id=str(snap.id), actor=Actor.user(user))
    return {"case_id": str(case_id), "authoritative_status": snap.status, "version": snap.version, "findings": findings,
            "repaired": repaired, "consistent": not findings}
