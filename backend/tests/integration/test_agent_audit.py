"""Agent-responsibility audit: each agent's checks must be able to fail, and approved plans must be carried out."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.agents.base import AgentContext
from app.agents.safety_verifier import SafetyVerificationAgent
from app.llm.provider import MockLLMProvider, set_llm_provider
from app.models import RiskAlert
from app.schemas.agents import LLMRiskExplanation
from tests.integration.helpers import audit_actions, cases_for, latest_analysis, replay


async def _write_for(sf: Any, case: Any, **overrides: Any) -> dict[str, Any]:
    async with sf() as s:
        alert_ids = [str(a) for a in (await s.execute(select(RiskAlert.id).where(RiskAlert.case_id == case.id))).scalars()]
    analysis = await latest_analysis(sf, case.id)
    w = {"case_id": str(case.id), "case_ref": case.case_ref, "expected_status": case.status, "expected_alert_ids": alert_ids,
         "expected_evidence_count": 1, "expected_risk_score": case.risk_score, "assigned_to": str(case.assigned_to_id),
         "analysis_version": analysis.version}
    w.update(overrides)
    return w


async def test_read_back_verification_detects_each_mismatch(sf: Any) -> None:
    sc, _ = await replay(sf, "electronics_890")
    [case] = await cases_for(sf, sc.account_token)
    agent = SafetyVerificationAgent(AgentContext(session_factory=sf, run_id="verify-test"))
    ok = await agent.verify_investigation_write(await _write_for(sf, case, expected_status="ESCALATED"))
    assert ok.passed is False  # case is AWAITING_APPROVAL, so status_written fails
    for override, check in [({"case_ref": "CASE-WRONG"}, "case_exists"),
                            ({"analysis_version": 999}, "risk_analysis_attached"),
                            ({"expected_risk_score": 1}, "risk_score_matches"),
                            ({"assigned_to": "00000000-0000-0000-0000-000000000000"}, "analyst_assigned"),
                            ({"expected_evidence_count": 999}, "evidence_attached")]:
        r = await agent.verify_investigation_write(await _write_for(sf, case, expected_status=case.status, **override))
        assert not r.passed and check in r.failed_checks(), (override, r.failed_checks())


class _Ungrounded(MockLLMProvider):
    name = "ungrounded"

    async def generate_structured(self, *, system_prompt, context, schema):  # type: ignore[no-untyped-def]
        out = (await super().generate_structured(system_prompt=system_prompt, context=context, schema=schema)).model_dump()
        out["hypotheses"][0]["supporting_indicators"] = ["CUSTOMER_ADMITTED_FRAUD"]  # invented evidence
        return LLMRiskExplanation.model_validate(out)


async def test_hypotheses_citing_invented_indicators_are_rejected(sf: Any) -> None:
    set_llm_provider(_Ungrounded())
    sc, _ = await replay(sf, "electronics_890")
    [case] = await cases_for(sf, sc.account_token)
    a = await latest_analysis(sf, case.id)
    assert a.llm_output_valid is False and "deterministic_template" in a.llm_provider
    assert all("CUSTOMER_ADMITTED_FRAUD" not in h["supporting_indicators"] for h in a.hypotheses)


class _RecommendsEscalation(MockLLMProvider):
    name = "escalating"

    async def generate_structured(self, *, system_prompt, context, schema):  # type: ignore[no-untyped-def]
        out = (await super().generate_structured(system_prompt=system_prompt, context=context, schema=schema)).model_dump()
        out["recommended_actions"].append({"action_type": "ESCALATE_CASE", "rationale": "Pattern matches a known mule ring."})
        return LLMRiskExplanation.model_validate(out)


async def test_policy_approved_escalation_recommendation_is_carried_out(sf: Any) -> None:
    set_llm_provider(_RecommendsEscalation())
    sc, _ = await replay(sf, "electronics_890")
    [case] = await cases_for(sf, sc.account_token)
    assert case.status == "ESCALATED"
    actions = await audit_actions(sf, case.id)
    assert "POLICY_ALLOWED" in actions and "CASE_VERIFIED" in actions and "CASE_ESCALATED" in actions
    assert any("Risk Analyst recommended escalation" in (h.get("note") or "") for h in case.status_history)
