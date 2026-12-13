"""Agent 5 — Safety & Verification Agent.

* Runs every proposed action through the deterministic Policy Gateway and persists the decision
  (Approval record + audit entry). Prohibited actions are blocked and never executed.
* Verifies case writes by reading back the authoritative case state from the Case Management API
  and comparing it field-by-field with what was intended. Failures are escalated.
"""
from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agents.base import AGENT_SAFETY, AgentContext
from app.connectors.case_management import CaseManagementAPI, WriteReceipt, write_with_reconciliation
from app.database.base import utcnow
from app.models import Approval
from app.models.enums import ActorType, ApprovalStatus, AuditResult, CaseStatus
from app.policies.gateway import PolicyDecision, get_policy_gateway
from app.services.audit import Actor, record_audit

ACTOR = Actor.agent(AGENT_SAFETY)


class PolicyEvaluation(BaseModel):
    decisions: list[dict[str, Any]]
    approved: list[str]
    blocked: list[dict[str, Any]]
    required_ok: bool


class VerificationCheck(BaseModel):
    name: str
    passed: bool
    expected: Any = None
    actual: Any = None


class VerificationResult(BaseModel):
    passed: bool
    checks: list[VerificationCheck] = Field(default_factory=list)
    final_status: str | None = None
    verified_at: str

    def failed_checks(self) -> list[str]:
        return [c.name for c in self.checks if not c.passed]


class SafetyVerificationAgent:
    def __init__(self, ctx: AgentContext) -> None:
        self.ctx = ctx
        self.gateway = get_policy_gateway()
        self.api = CaseManagementAPI(ctx.session_factory, actor=ACTOR)

    async def evaluate_actions(self, *, required: list[str], proposed: list[dict[str, Any]], case_id: str | None,
                               proposer: str) -> PolicyEvaluation:
        decisions: list[PolicyDecision] = []
        items = [(a, "workflow plan", "Case Orchestrator") for a in required] + [
            (p.get("action_type", ""), p.get("rationale", ""), proposer) for p in proposed]
        seen: set[str] = set()
        async with self.ctx.session_factory() as s:
            for action, rationale, who in items:
                if action in seen:
                    continue
                seen.add(action)
                d = self.gateway.evaluate(action, actor_type=ActorType.AGENT, actor=who)
                decisions.append(d)
                key = f"{self.ctx.run_id}:{d.action_type}"
                exists = (await s.execute(select(Approval.id).where(Approval.idempotency_key == key))).scalar_one_or_none()
                if exists is None:
                    s.add(Approval(
                        case_id=uuid.UUID(case_id) if case_id else None, action_type=d.action_type, proposed_by=who,
                        status=(ApprovalStatus.APPROVED if d.allowed else ApprovalStatus.BLOCKED).value,
                        reason=d.reason, policy_version=d.policy_version, decided_at=utcnow(), idempotency_key=key,
                        action_payload={"rationale": rationale[:500], "rule": d.rule},
                    ))
                await record_audit(
                    s, actor=ACTOR, action="POLICY_ALLOWED" if d.allowed else "POLICY_BLOCKED", entity_type="action",
                    entity_id=d.action_type, case_id=case_id, result=AuditResult.SUCCESS if d.allowed else AuditResult.BLOCKED,
                    correlation_id=self.ctx.correlation_id,
                    detail={"proposed_by": who, "rule": d.rule, "reason": d.reason, "policy_version": d.policy_version},
                )
            await s.commit()
        approved = [d.action_type for d in decisions if d.allowed]
        blocked = [d.summary() for d in decisions if not d.allowed]
        return PolicyEvaluation(decisions=[d.summary() for d in decisions], approved=approved, blocked=blocked,
                                required_ok=all(r in approved for r in required))

    async def verify_investigation_write(self, write: dict[str, Any]) -> VerificationResult:
        """Read back the case written by the orchestrator, then transition it to AWAITING_APPROVAL and verify that too."""
        case_id = uuid.UUID(write["case_id"])
        snap = await self.api.get_case(case_id)
        ukey = f"await-approval:{self.ctx.run_id}"
        if ukey in snap.applied_update_keys:
            # This run already verified the write and handed the case over, then crashed before the checkpoint was
            # saved. Re-running the checks would compare against the pre-handover state and wrongly escalate.
            stored = [VerificationCheck(**c) for c in (snap.verification_detail or {}).get("checks", [])]
            return VerificationResult(passed=snap.verification_status == "PASSED", checks=stored, final_status=snap.status,
                                      verified_at=utcnow().isoformat())
        checks = [
            VerificationCheck(name="case_exists", passed=snap.id == case_id and snap.case_ref == write["case_ref"],
                              expected=write["case_ref"], actual=snap.case_ref),
            VerificationCheck(name="status_written", passed=snap.status == write["expected_status"], expected=write["expected_status"], actual=snap.status),
            VerificationCheck(name="alerts_attached", passed=set(write["expected_alert_ids"]) <= {str(a) for a in snap.alert_ids},
                              expected=len(write["expected_alert_ids"]), actual=len(snap.alert_ids)),
            VerificationCheck(name="evidence_attached", passed=snap.evidence_count >= write["expected_evidence_count"],
                              expected=write["expected_evidence_count"], actual=snap.evidence_count),
            # This run's analysis specifically — an older version on an existing case must not satisfy the check.
            VerificationCheck(name="risk_analysis_attached",
                              passed=(write.get("analysis_version") in snap.analysis_versions) if write.get("analysis_version")
                              else bool(snap.analysis_versions),
                              expected=write.get("analysis_version") or ">=1", actual=snap.analysis_versions),
            VerificationCheck(name="risk_score_matches", passed=snap.risk_score == write["expected_risk_score"],
                              expected=write["expected_risk_score"], actual=snap.risk_score),
            VerificationCheck(name="analyst_assigned",
                              passed=snap.assigned_to_id is not None and (write.get("assigned_to") in (None, str(snap.assigned_to_id))),
                              expected=write.get("assigned_to") or "assigned", actual=str(snap.assigned_to_id) if snap.assigned_to_id else None),
        ]
        if not all(c.passed for c in checks):
            return VerificationResult(passed=False, checks=checks, final_status=snap.status, verified_at=utcnow().isoformat())

        if write["expected_status"] == CaseStatus.ESCALATED.value:
            # The case was already escalated by a human or the safety layer; new evidence is attached but the case stays
            # in the supervisor queue rather than being handed to the analyst queue.
            result = VerificationResult(passed=True, checks=checks, final_status=snap.status, verified_at=utcnow().isoformat())
            async with self.ctx.session_factory() as s:
                await record_audit(s, actor=ACTOR, action="CASE_VERIFIED", entity_type="case", entity_id=case_id, case_id=case_id,
                                   new_state={"status": snap.status}, correlation_id=self.ctx.correlation_id,
                                   detail={"note": "case remains escalated; evidence and analysis updated"})
                await s.commit()
            return result

        # Hand the case to the analyst queue and verify the transition landed.
        changes = {"status": CaseStatus.AWAITING_APPROVAL.value, "verification_status": "PASSED",
                   "verification_detail": {"checks": [c.model_dump(mode="json") for c in checks], "verified_at": utcnow().isoformat()},
                   "investigation_completed_at": utcnow()}

        async def reconcile() -> WriteReceipt | None:
            s2 = await self.api.get_case(case_id)
            return WriteReceipt(case_id=s2.id, case_ref=s2.case_ref, operation="update_case", version=s2.version, reconciled=True) \
                if ukey in s2.applied_update_keys else None

        await write_with_reconciliation(
            lambda: self.api.update_case(case_id, changes, update_key=ukey, expected_version=snap.version, history_entry={
                "status": CaseStatus.AWAITING_APPROVAL.value, "at": utcnow().isoformat(), "by": AGENT_SAFETY,
                "note": "read-back verification passed; awaiting analyst disposition"}),
            reconcile,
        )
        final = await self.api.get_case(case_id)
        checks.append(VerificationCheck(name="awaiting_approval_transition", passed=final.status == CaseStatus.AWAITING_APPROVAL.value,
                                        expected=CaseStatus.AWAITING_APPROVAL.value, actual=final.status))
        result = VerificationResult(passed=all(c.passed for c in checks), checks=checks, final_status=final.status, verified_at=utcnow().isoformat())
        async with self.ctx.session_factory() as s:
            await record_audit(s, actor=ACTOR, action="CASE_VERIFIED" if result.passed else "CASE_VERIFICATION_FAILED", entity_type="case",
                               entity_id=case_id, case_id=case_id, previous_state={"status": snap.status},
                               new_state={"status": final.status}, correlation_id=self.ctx.correlation_id,
                               result=AuditResult.SUCCESS if result.passed else AuditResult.FAILURE,
                               detail={"failed_checks": result.failed_checks()})
            await s.commit()
        return result
