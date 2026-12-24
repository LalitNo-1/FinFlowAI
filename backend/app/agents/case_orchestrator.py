"""Agent 4 — Case Orchestrator.

Creates or updates the investigation case, associates correlated alerts, attaches evidence and the
risk analysis, assigns an analyst and persists case history. All writes go through the Case
Management API connector with idempotency keys and reconcile-before-retry semantics, so retries or
timeouts can never create a duplicate case.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select, update

from app.agents.base import AGENT_CASE_ORCHESTRATOR, AgentContext
from app.agents.risk_rules import priority_for
from app.connectors.case_management import (
    CaseCreateCommand,
    CaseManagementAPI,
    WriteReceipt,
    add_update_receipt,
    has_update_receipt,
    lock_case,
    write_with_reconciliation,
)
from app.core.security import Role
from app.database.base import utcnow
from app.models import Approval, InvestigationCase, RiskAlert, User
from app.models.enums import AlertInvestigationStatus, AuditResult, CaseStatus
from app.services.audit import Actor, record_audit

ACTOR = Actor.agent(AGENT_CASE_ORCHESTRATOR)
OPEN_STATUSES = [s.value for s in CaseStatus if s != CaseStatus.VERIFIED]


class CaseWriteOutput(BaseModel):
    case_id: str
    case_ref: str
    mode: str
    attempts: int
    reconciled: bool
    assigned_to: str | None
    expected_alert_ids: list[str]
    expected_evidence_count: int
    expected_risk_score: int
    expected_status: str
    version: int
    analysis_version: int | None = None  # the analysis this run attached (or had attached before a resume)


PRIORITY_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}


def _parse(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v) if v else None


def history(status: CaseStatus, by: str, note: str | None = None) -> dict[str, Any]:
    return {"status": status.value, "at": utcnow().isoformat(), "by": by, "note": note}


class CaseOrchestratorAgent:
    def __init__(self, ctx: AgentContext) -> None:
        self.ctx = ctx
        self.api = CaseManagementAPI(ctx.session_factory, actor=ACTOR)

    async def pick_analyst(self, alert_ids: list[uuid.UUID] | None = None) -> uuid.UUID | None:
        """Route to the analyst who submitted/replayed the alerts if any; else least-loaded active analyst
        (deterministic tie-break on email)."""
        async with self.ctx.session_factory() as s:
            if alert_ids:
                submitter = (
                    await s.execute(
                        select(User.id).join(RiskAlert, RiskAlert.submitted_by_id == User.id)
                        .where(RiskAlert.id.in_(alert_ids), User.role == Role.ANALYST.value, User.is_active.is_(True))
                        .order_by(RiskAlert.received_at).limit(1)
                    )
                ).scalar_one_or_none()
                if submitter:
                    return submitter
            open_count = (
                select(InvestigationCase.assigned_to_id, func.count().label("n"))
                .where(InvestigationCase.status.in_(OPEN_STATUSES))
                .group_by(InvestigationCase.assigned_to_id)
                .subquery()
            )
            row = (
                await s.execute(
                    select(User.id)
                    .outerjoin(open_count, open_count.c.assigned_to_id == User.id)
                    .where(User.role == Role.ANALYST.value, User.is_active.is_(True))
                    .order_by(func.coalesce(open_count.c.n, 0), User.email)
                    .limit(1)
                )
            ).scalar_one_or_none()
            return row

    async def create_or_update(self, state: Any) -> CaseWriteOutput:
        analysis: dict[str, Any] = state.analysis
        evidence: list[dict[str, Any]] = state.evidence
        alert_ids = [uuid.UUID(a) for a in state.alert_ids]
        level = analysis["risk_level"]
        priority = priority_for(level, state.evidence_complete)
        attempts, reconciled = 1, False

        async def on_retry(attempt: int, exc: Exception) -> None:
            async with self.ctx.session_factory() as s:
                await record_audit(s, actor=ACTOR, action="CASE_WRITE_RETRY", entity_type="case", entity_id=state.idempotency_key,
                                   result=AuditResult.FAILURE, correlation_id=state.correlation_id,
                                   detail={"attempt": attempt, "error": str(exc)[:300]})
                await s.commit()

        if state.mode == "create":
            assignee = await self.pick_analyst(alert_ids)
            cmd = CaseCreateCommand(
                idempotency_key=state.idempotency_key, correlation_id=uuid.UUID(state.correlation_id),
                correlation_key=state.correlation_key, account_token=state.account_token, status=CaseStatus.PLANNED.value,
                priority=priority, risk_score=analysis["risk_score"], risk_level=level,
                total_amount=Decimal(state.total_amount or "0"), currency=state.currency or "USD",
                primary_transaction_ref=state.primary_transaction_ref,
                window_start=datetime.fromisoformat(state.window_start) if state.window_start else None,
                window_end=datetime.fromisoformat(state.window_end) if state.window_end else None,
                summary=analysis["ai_summary"], assigned_to_id=assignee, policy_version=self.ctx.settings.policy_version,
                evidence_completeness=Decimal(str(state.evidence_completeness)), is_evidence_complete=state.evidence_complete,
                missing_evidence=state.missing_evidence,
                status_history=[history(CaseStatus.RECEIVED, "Event Intake", f"{len(alert_ids)} alert(s) received"),
                                history(CaseStatus.VALIDATED, "Alert Correlator", "event schema and identifiers validated"),
                                history(CaseStatus.PLANNED, AGENT_CASE_ORCHESTRATOR, "evidence collected, risk analysed, actions approved by policy gateway")],
                investigation_started_at=datetime.fromisoformat(state.started_at) if state.started_at else utcnow(),
            )

            async def reconcile() -> WriteReceipt | None:
                snap = await self.api.find_by_idempotency_key(cmd.idempotency_key)
                if snap is None:
                    return None
                return WriteReceipt(case_id=snap.id, case_ref=snap.case_ref, operation="create_case", version=snap.version,
                                    reconciled=True, key=cmd.idempotency_key)

            receipt, attempts, reconciled = await write_with_reconciliation(lambda: self.api.create_case(cmd), reconcile, on_retry=on_retry)
            case_id = receipt.case_id
            first_write = receipt.created or reconciled
            async with self.ctx.session_factory() as s:
                if not first_write:
                    # Keep the assignee the case was created with; re-picking on resume could choose someone else
                    # (the new case now counts toward the original assignee's load) and fail verification.
                    stored = await s.get(InvestigationCase, case_id)
                    if stored is not None:
                        assignee = stored.assigned_to_id
                    # Resumed run or concurrent sibling: the case was created by an earlier attempt that already audited it.
                    await record_audit(s, actor=ACTOR, action="CASE_CREATE_ALREADY_APPLIED", entity_type="case", entity_id=case_id,
                                       case_id=case_id, correlation_id=state.correlation_id,
                                       detail={"idempotency_key": cmd.idempotency_key, "case_ref": receipt.case_ref})
                    await s.commit()
            assigned = assignee
            expected_status = CaseStatus.PLANNED.value
        if state.mode == "create" and first_write:
            async with self.ctx.session_factory() as s:
                await record_audit(
                    s, actor=ACTOR, action="CASE_CREATED_RECONCILED" if reconciled else "CASE_CREATED", entity_type="case",
                    entity_id=case_id, case_id=case_id, previous_state=None,
                    new_state={"status": CaseStatus.PLANNED.value, "risk_score": analysis["risk_score"], "priority": priority,
                               "assigned_to_id": str(assignee) if assignee else None},
                    correlation_id=state.correlation_id,
                    detail={"idempotency_key": cmd.idempotency_key, "attempts": attempts, "reconciled": reconciled, "case_ref": receipt.case_ref},
                )
                if assignee:
                    await record_audit(s, actor=ACTOR, action="CASE_ASSIGNED", entity_type="case", entity_id=case_id, case_id=case_id,
                                       new_state={"assigned_to_id": str(assignee)}, correlation_id=state.correlation_id,
                                       detail={"strategy": "submitting_analyst_or_least_loaded"})
                await s.commit()
        elif state.mode != "create":
            case_id = uuid.UUID(state.case_id)
            async with self.ctx.session_factory() as s:
                case = await s.get(InvestigationCase, case_id)
                assert case is not None
                prev = {"status": case.status, "risk_score": case.risk_score, "priority": case.priority,
                        "evidence_completeness": str(case.evidence_completeness)}
                assigned = case.assigned_to_id or await self.pick_analyst(alert_ids)
                expected_version = case.version
                # An automated run (e.g. a new correlated alert) must never undo a human or safety escalation, nor lower a
                # priority someone raised. Only a manual re-investigation — which the API restricts to supervisors for
                # escalated cases — may hand the case back to the analyst queue.
                keep_escalated = case.status == CaseStatus.ESCALATED.value and state.trigger != "manual"
                priority = max(priority, case.priority, key=lambda p: PRIORITY_RANK.get(p, 0))
                started = _parse(state.started_at) or utcnow()  # this run's start: durations measure the latest investigation
                window_start = min(filter(None, [case.window_start, _parse(state.window_start)]), default=None)
            expected_status = CaseStatus.ESCALATED.value if keep_escalated else CaseStatus.PLANNED.value
            changes = {
                "status": expected_status, "priority": priority, "risk_score": analysis["risk_score"], "risk_level": level,
                "investigation_started_at": started, "window_start": window_start,
                "summary": analysis["ai_summary"], "evidence_completeness": Decimal(str(state.evidence_completeness)),
                "is_evidence_complete": state.evidence_complete, "missing_evidence": state.missing_evidence,
                "total_amount": Decimal(state.total_amount or "0"), "assigned_to_id": assigned,
                "primary_transaction_ref": state.primary_transaction_ref,
                "window_end": datetime.fromisoformat(state.window_end) if state.window_end else None,
                "policy_version": self.ctx.settings.policy_version,
            }
            ukey = f"investigate:{self.ctx.run_id}"

            async def reconcile_u() -> WriteReceipt | None:
                snap = await self.api.get_case(case_id)
                if ukey in snap.applied_update_keys:
                    return WriteReceipt(case_id=snap.id, case_ref=snap.case_ref, operation="update_case", version=snap.version, reconciled=True, key=ukey)
                return None

            receipt, attempts, reconciled = await write_with_reconciliation(
                lambda: self.api.update_case(case_id, changes, update_key=ukey, expected_version=expected_version,
                                             history_entry=history(CaseStatus(expected_status), AGENT_CASE_ORCHESTRATOR,
                                                                   "re-investigation with updated evidence" + (" (remains escalated)" if keep_escalated else ""))),
                reconcile_u, on_retry=on_retry,
            )
            async with self.ctx.session_factory() as s:
                await record_audit(s, actor=ACTOR, action="CASE_UPDATED", entity_type="case", entity_id=case_id, case_id=case_id,
                                   previous_state=prev, new_state={"status": expected_status, "risk_score": analysis["risk_score"],
                                                                   "priority": priority},
                                   correlation_id=state.correlation_id, detail={"update_key": ukey, "attempts": attempts, "reconciled": reconciled})
                await s.commit()

        # Associate alerts, evidence and analysis (idempotent upserts).
        await self.api.attach_alerts(case_id, alert_ids, uuid.UUID(state.correlation_id), state.correlation_key)
        await self.api.upsert_evidence(case_id, [self._evidence_row(e) for e in evidence])
        version, analysis_created = await self.api.add_analysis(case_id, self._analysis_row(analysis), analysis_key=self.ctx.run_id)
        async with self.ctx.session_factory() as s:
            # Bind this run's policy decisions to the case.
            await s.execute(update(Approval).where(Approval.case_id.is_(None), Approval.idempotency_key.like(f"{self.ctx.run_id}:%"))
                            .values(case_id=case_id))
            await s.commit()
        if not analysis_created:  # resumed run: evidence/analysis attachments were already audited
            return CaseWriteOutput(
                case_id=str(case_id), case_ref=receipt.case_ref, mode=state.mode, attempts=attempts, reconciled=reconciled,
                assigned_to=str(assigned) if assigned else None, expected_alert_ids=[str(a) for a in alert_ids],
                expected_evidence_count=len(evidence), expected_risk_score=analysis["risk_score"],
                expected_status=expected_status, version=receipt.version, analysis_version=version,
            )
        async with self.ctx.session_factory() as s:
            await record_audit(s, actor=ACTOR, action="EVIDENCE_ATTACHED", entity_type="case", entity_id=case_id, case_id=case_id,
                               new_state={"evidence_count": len(evidence), "alerts": len(alert_ids),
                                          "evidence_completeness": state.evidence_completeness},
                               correlation_id=state.correlation_id,
                               detail={"evidence_refs": [e["evidence_ref"] for e in evidence]})
            await record_audit(s, actor=ACTOR, action="RISK_ANALYSIS_ATTACHED", entity_type="risk_analysis", entity_id=f"{case_id}:v{version}",
                               case_id=case_id, new_state={"risk_score": analysis["risk_score"], "risk_level": level, "version": version},
                               correlation_id=state.correlation_id, detail={"llm_provider": analysis["llm_provider"],
                                                                            "llm_output_valid": analysis["llm_output_valid"]})
            await s.commit()
        return CaseWriteOutput(
            case_id=str(case_id), case_ref=receipt.case_ref, mode=state.mode, attempts=attempts, reconciled=reconciled,
            assigned_to=str(assigned) if assigned else None, expected_alert_ids=[str(a) for a in alert_ids],
            expected_evidence_count=len(evidence), expected_risk_score=analysis["risk_score"],
            expected_status=expected_status, version=receipt.version, analysis_version=version,
        )

    @staticmethod
    def _evidence_row(e: dict[str, Any]) -> dict[str, Any]:
        return {
            "evidence_ref": e["evidence_ref"], "evidence_type": e["evidence_type"], "source_system": e["source_system"],
            "source_record_id": e["source_record_id"], "description": e["description"], "facts": e["facts"],
            "observed_at": datetime.fromisoformat(e["observed_at"]), "completeness": Decimal(str(e["completeness"])),
            "transaction_ref": e.get("transaction_ref"), "retrieval_status": e["retrieval_status"], "error_detail": e.get("error_detail"),
        }

    @staticmethod
    def _analysis_row(a: dict[str, Any]) -> dict[str, Any]:
        keys = ("risk_score", "risk_level", "rule_set_version", "indicators", "verified_facts", "ai_summary", "ai_interpretations",
                "hypotheses", "missing_information", "recommended_actions", "security_flags", "llm_provider", "llm_model", "llm_output_valid")
        return {k: a[k] for k in keys}

    async def escalate(self, case_id: uuid.UUID, reason: str, *, correlation_id: str | None, actor: Actor | None = None,
                       verification: dict[str, Any] | None = None, key: str | None = None) -> None:
        """Route a case to the staff exception queue. Uses a direct write (independent of the case API path
        that may be failing) so escalation itself cannot be lost."""
        actor = actor or ACTOR
        async with self.ctx.session_factory() as s:
            case = await lock_case(s, case_id)  # serialise with concurrent case-API writes (no lost history/version)
            if case is None:
                return
            applied = list((case.action_receipt or {}).get("applied_update_keys", []))
            if key and (key in applied or await has_update_receipt(s, case_id, key)):
                return  # this escalation was already applied by an earlier attempt of the same run (resume/replay)
            if key:
                add_update_receipt(s, case_id, key)
                case.action_receipt = {**(case.action_receipt or {}), "applied_update_keys": [*applied, key][-50:]}
            prev = {"status": case.status}
            case.status = CaseStatus.ESCALATED.value
            case.priority = "CRITICAL" if case.priority in ("HIGH", "CRITICAL") else "HIGH"
            case.status_history = [*(case.status_history or []), history(CaseStatus.ESCALATED, actor.name, reason)]
            if verification is not None:
                case.verification_status = "FAILED"
                case.verification_detail = verification
            case.version += 1
            await record_audit(s, actor=actor, action="CASE_ESCALATED", entity_type="case", entity_id=case_id, case_id=case_id,
                               previous_state=prev, new_state={"status": CaseStatus.ESCALATED.value}, correlation_id=correlation_id,
                               result=AuditResult.SUCCESS, detail={"reason": reason[:500]})
            await s.commit()

    async def create_exception_case(self, state: Any, reason: str) -> uuid.UUID | None:
        """When the workflow fails before a case exists, open an ESCALATED case so the alert is never silently lost."""
        if not state.alert_ids or not state.account_token:
            return None
        key = state.idempotency_key or f"exception:{state.run_id}"
        cmd = CaseCreateCommand(
            idempotency_key=key, correlation_id=uuid.UUID(state.correlation_id) if state.correlation_id else uuid.uuid4(),
            correlation_key=state.correlation_key or f"acct:{state.account_token}", account_token=state.account_token,
            status=CaseStatus.ESCALATED.value, priority="HIGH", policy_version=self.ctx.settings.policy_version,
            summary=f"Automated investigation could not complete: {reason[:300]}. Manual investigation required.",
            missing_evidence=state.missing_evidence, total_amount=Decimal(state.total_amount or "0"),
            primary_transaction_ref=state.primary_transaction_ref,
            window_start=datetime.fromisoformat(state.window_start) if state.window_start else None,
            window_end=datetime.fromisoformat(state.window_end) if state.window_end else None,
            assigned_to_id=await self.pick_analyst([uuid.UUID(x) for x in state.alert_ids]),
            status_history=[history(CaseStatus.RECEIVED, "Event Intake"), history(CaseStatus.ESCALATED, AGENT_CASE_ORCHESTRATOR, reason[:300])],
        )
        async with self.ctx.session_factory() as s:
            existing = (await s.execute(select(InvestigationCase).where(InvestigationCase.idempotency_key == key))).scalar_one_or_none()
            created = existing is None
            if existing is None:
                existing = InvestigationCase(case_ref=f"CASE-{utcnow():%Y%m%d}-{uuid.uuid4().hex[:6].upper()}", **cmd.model_dump())
                s.add(existing)
                await s.flush()
            for a in (await s.execute(select(RiskAlert).where(RiskAlert.id.in_([uuid.UUID(x) for x in state.alert_ids])))).scalars():
                a.case_id = existing.id
                a.investigation_status = AlertInvestigationStatus.FAILED.value
            case_id = existing.id
            if created:
                await record_audit(s, actor=ACTOR, action="EXCEPTION_CASE_CREATED", entity_type="case", entity_id=case_id, case_id=case_id,
                                   new_state={"status": CaseStatus.ESCALATED.value}, correlation_id=state.correlation_id,
                                   result=AuditResult.SUCCESS, detail={"reason": reason[:500]})
            await s.commit()
        if not created:
            # The case was already written by this run before a later step failed (e.g. evidence attach after
            # create_case committed). It must not be left PLANNED where no one can act on it: escalate it.
            await self.escalate(case_id, f"Investigation failed after the case was created: {reason}"[:500],
                                correlation_id=state.correlation_id, key=f"escalate:{state.run_id}:handle_failure")
        return case_id
