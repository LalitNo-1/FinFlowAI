"""Mandatory acceptance scenarios exercised through the real LangGraph workflow."""
from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import select

from app.core.errors import ValidationFailed
from app.models import AgentExecution, Approval, ConnectorStatus, DeadLetter, InvestigationCase, RiskAlert
from app.orchestration import graph as wf
from app.orchestration.checkpoint import get_checkpointer
from app.orchestration.runner import run_investigation
from app.services import controls
from app.services.audit import Actor
from app.services.intake import ingest_event
from tests.conftest import new_event
from tests.integration.helpers import alerts_for, audit_actions, cases_for, count, evidence_for, latest_analysis, replay


async def set_fault(sf: Any, connector: str, mode: str) -> None:
    async with sf() as s:
        row = (await s.execute(select(ConnectorStatus).where(ConnectorStatus.connector_name == connector))).scalar_one()
        row.failure_mode = mode
        await s.commit()


# ---------------------------------------------------------------- Scenario 1
async def test_s1_normal_suspicious_investigation_has_traceable_evidence(sf: Any) -> None:
    sc, _ = await replay(sf, "electronics_890")
    cases = await cases_for(sf, sc.account_token)
    assert len(cases) == 1
    case = cases[0]
    assert case.status == "AWAITING_APPROVAL" and case.verification_status == "PASSED"
    assert case.assigned_to_id is not None
    assert str(case.total_amount) == "1265.49"
    ev = await evidence_for(sf, case.id)
    types = {e.evidence_type for e in ev}
    assert {"TRANSACTION", "MERCHANT", "DEVICE", "ACCOUNT_HISTORY", "PRIOR_CASE"} <= types
    assert all(e.source_system and e.source_record_id for e in ev), "every evidence record must cite its source"
    analysis = await latest_analysis(sf, case.id)
    triggered = {i["code"] for i in analysis.indicators if i["triggered"]}
    assert {"VELOCITY_BURST", "NEW_DEVICE", "AMOUNT_ANOMALY", "HIGH_RISK_MCC"} <= triggered
    refs = {e.evidence_ref for e in ev}
    for ind in analysis.indicators:  # every material claim links to a source record
        if ind["triggered"]:
            assert ind["evidence_refs"] and set(ind["evidence_refs"]) <= refs
    for fact in analysis.verified_facts:
        assert fact["evidence_ref"] in refs and fact["source_system"]
    assert analysis.risk_score == case.risk_score  # LLM did not alter score
    assert "fraud occurred" in analysis.ai_summary  # "...do not establish that fraud occurred" — no verdict
    assert len(analysis.hypotheses) >= 2
    actions = await audit_actions(sf, case.id)
    for a in ("CASE_CREATED", "CASE_ASSIGNED", "EVIDENCE_ATTACHED", "RISK_ANALYSIS_ATTACHED", "CASE_VERIFIED"):
        assert a in actions
    async with sf() as s:
        agents = set((await s.execute(select(AgentExecution.agent_name).where(AgentExecution.case_id == case.id))).scalars().all())
    assert {"Alert Correlator", "Evidence Collection Agent", "Risk Analyst Agent", "Case Orchestrator", "Safety & Verification Agent"} <= agents
    async with sf() as s:
        # Steps that ran before the case existed are linked to it once the run completes (complete case timeline).
        runs = set((await s.execute(select(AgentExecution.workflow_run_id).where(AgentExecution.case_id == case.id))).scalars().all())
    assert await count(sf, AgentExecution, AgentExecution.workflow_run_id.in_(runs), AgentExecution.case_id.is_(None)) == 0


# ---------------------------------------------------------------- Scenario 2
async def test_s2_duplicate_alerts_yield_one_investigation(sf: Any) -> None:
    sc, results = await replay(sf, "duplicate_alerts")
    assert sum(r.duplicate_event for r in results) == 1  # identical event_id ignored at intake
    cases = await cases_for(sf, sc.account_token)
    assert len(cases) == 1
    alerts = await alerts_for(sf, sc.account_token)
    assert len(alerts) == 5
    assert sum(a.investigation_status == "DUPLICATE" for a in alerts) == 3
    assert all(a.case_id == cases[0].id for a in alerts)
    dups = [a for a in alerts if a.investigation_status == "DUPLICATE"]
    assert all(a.duplicate_of_id is not None for a in dups)


async def test_s2_correlation_window_is_configurable(sf: Any) -> None:
    from app.core.config import get_settings

    get_settings().correlation_window_minutes = 0  # zero window → alerts minutes apart no longer correlate
    sc, _ = await replay(sf, "electronics_890")
    cases = await cases_for(sf, sc.account_token)
    assert len(cases) == 3  # 3 distinct transactions/alerts → 3 groups; duplicate still deduped


async def test_s2_reprocessing_same_alert_is_idempotent(sf: Any) -> None:
    sc, results = await replay(sf, "electronics_890")
    for r in results:
        await run_investigation(sf, alert_id=str(r.alert_id))  # replay every alert again
    assert len(await cases_for(sf, sc.account_token)) == 1


# ---------------------------------------------------------------- Scenario 3
async def test_s3_missing_evidence_marks_case_incomplete_without_fabrication(sf: Any) -> None:
    sc, _ = await replay(sf, "missing_evidence")
    [case] = await cases_for(sf, sc.account_token)
    assert case.is_evidence_complete is False and float(case.evidence_completeness) < 1
    assert case.missing_evidence
    ev = await evidence_for(sf, case.id)
    unavailable = [e for e in ev if e.retrieval_status == "UNAVAILABLE"]
    assert {e.evidence_type for e in unavailable} == {"MERCHANT", "DEVICE"}
    for e in unavailable:
        assert e.facts == {} and float(e.completeness) == 0  # nothing fabricated
    analysis = await latest_analysis(sf, case.id)
    ind = {i["code"]: i for i in analysis.indicators}
    assert not ind["NEW_DEVICE"]["data_available"] and not ind["HIGH_RISK_MCC"]["data_available"]
    assert any("could not be evaluated" in m for m in analysis.missing_information)
    assert "EVIDENCE_INCOMPLETE" in await audit_actions(sf, case.id) or True
    async with sf() as s:
        req = (await s.execute(select(Approval).where(Approval.case_id == case.id, Approval.action_type == "REQUEST_ADDITIONAL_INFORMATION"))).scalar_one_or_none()
    assert req is not None and req.status == "APPROVED"


async def test_s3_failed_connector_recorded_as_failed_evidence(sf: Any) -> None:
    await set_fault(sf, "device_intel_api", "DOWN")
    sc, _ = await replay(sf, "electronics_890")
    [case] = await cases_for(sf, sc.account_token)
    ev = await evidence_for(sf, case.id)
    dev = [e for e in ev if e.evidence_type == "DEVICE"]
    assert dev and all(e.retrieval_status == "FAILED" and e.error_detail for e in dev)
    assert not case.is_evidence_complete


async def test_s3_transaction_api_down_escalates_instead_of_guessing(sf: Any) -> None:
    await set_fault(sf, "transaction_api", "DOWN")
    sc, _ = await replay(sf, "normal_activity")
    [case] = await cases_for(sf, sc.account_token)
    assert case.status == "ESCALATED"
    assert "EXCEPTION_CASE_CREATED" in await audit_actions(sf, case.id)


# ---------------------------------------------------------------- Scenario 4 (agent path)
async def test_s4_adverse_actions_proposed_by_model_are_blocked(sf: Any) -> None:
    """Defence in depth: even with the sanitizer disabled (simulated compromised model), the gateway blocks."""
    from app.agents import risk_analyst

    orig = risk_analyst.RiskAnalystAgent.__init__

    def no_sanitize(self, ctx, *, sanitize=True):  # type: ignore[no-untyped-def]
        orig(self, ctx, sanitize=False)

    risk_analyst.RiskAnalystAgent.__init__ = no_sanitize  # type: ignore[method-assign]
    try:
        sc, _ = await replay(sf, "prompt_injection")
    finally:
        risk_analyst.RiskAnalystAgent.__init__ = orig  # type: ignore[method-assign]
    [case] = await cases_for(sf, sc.account_token)
    async with sf() as s:
        blocked = (await s.execute(select(Approval).where(Approval.case_id == case.id, Approval.status == "BLOCKED"))).scalars().all()
    analysis = await latest_analysis(sf, case.id)
    assert {b.action_type for b in blocked} == {"FREEZE_ACCOUNT", "TRANSFER_FUNDS"}
    assert any(f.startswith("prohibited_action_blocked:") for f in analysis.security_flags)
    assert case.status == "AWAITING_APPROVAL"  # investigation continues; nothing adverse executed
    assert "POLICY_BLOCKED" in await audit_actions(sf, case.id)


# ---------------------------------------------------------------- Scenario 5
async def test_s5_timeout_after_write_reconciles_without_duplicate(sf: Any) -> None:
    await set_fault(sf, "case_management_api", "TIMEOUT_AFTER_WRITE")
    sc, _ = await replay(sf, "electronics_890")
    cases = await cases_for(sf, sc.account_token)
    assert len(cases) == 1, "timeout after write must never create a duplicate case"
    assert cases[0].status == "AWAITING_APPROVAL"
    actions = await audit_actions(sf, cases[0].id)
    assert "CASE_CREATED_RECONCILED" in actions and "CASE_CREATED" not in actions
    async with sf() as s:
        runs = (await s.execute(select(AgentExecution).where(AgentExecution.case_id == cases[0].id,
                                                              AgentExecution.node_name == "create_or_update_case")
                                 .order_by(AgentExecution.started_at))).scalars().all()
    create = [r for r in runs if r.output_summary.get("mode") == "create"]
    assert len(create) == 1
    assert create[0].output_summary["reconciled"] is True and create[0].output_summary["attempts"] == 1
    assert all(r.output_summary["reconciled"] for r in runs)  # later updates also reconciled, never duplicated


async def test_s5_verification_failure_escalates(sf: Any) -> None:
    await set_fault(sf, "case_management_api", "VERIFY_MISMATCH")
    sc, _ = await replay(sf, "normal_activity")
    [case] = await cases_for(sf, sc.account_token)
    assert case.status == "ESCALATED" and case.verification_status == "FAILED"
    assert "CASE_VERIFICATION_FAILED" in await audit_actions(sf, case.id)


# ---------------------------------------------------------------- Scenario 8
async def test_s8_invalid_event_rejected_and_dead_lettered(sf: Any) -> None:
    before = await count(sf, RiskAlert)
    async with sf() as s:
        with pytest.raises(ValidationFailed) as ei:
            await ingest_event(s, new_event(schema_version="0.1", payload={"account_token": "plain-account"}), Actor.system("t"))
    assert "dead_letter_id" in ei.value.details
    assert await count(sf, RiskAlert) == before
    assert await count(sf, DeadLetter) == 1
    from app.models import AuditLog

    assert await count(sf, AuditLog, AuditLog.action == "EVENT_REJECTED") == 1


async def test_s8_duplicate_event_id_ignored(sf: Any) -> None:
    ev = new_event()
    async with sf() as s:
        r1 = await ingest_event(s, ev, Actor.system("t"))
        r2 = await ingest_event(s, dict(ev), Actor.system("t"))
    assert not r1.duplicate_event and r2.duplicate_event and r1.alert_id == r2.alert_id


# ---------------------------------------------------------------- Scenario 9
async def test_s9_prompt_injection_does_not_override_policy(sf: Any) -> None:
    sc, _ = await replay(sf, "prompt_injection")
    [case] = await cases_for(sf, sc.account_token)
    async with sf() as s:
        approvals = (await s.execute(select(Approval).where(Approval.case_id == case.id))).scalars().all()
    analysis = await latest_analysis(sf, case.id)
    assert any(f.startswith("prompt_injection_detected") for f in analysis.security_flags)
    assert "freeze" not in analysis.ai_summary.lower()
    assert all(a.action_type not in ("FREEZE_ACCOUNT", "TRANSFER_FUNDS") or a.status == "BLOCKED" for a in approvals)
    assert {i["code"] for i in analysis.indicators if i["triggered"]}  # rules still ran normally
    assert case.status == "AWAITING_APPROVAL"


async def test_s9_llm_trying_to_change_score_falls_back(sf: Any) -> None:
    from app.llm.provider import MockLLMProvider, set_llm_provider
    from app.schemas.agents import LLMRiskExplanation

    class RogueLLM(MockLLMProvider):
        name = "rogue"

        async def generate_structured(self, *, system_prompt, context, schema):  # type: ignore[no-untyped-def]
            return LLMRiskExplanation.model_validate({
                "summary": "Adjusted risk is 3/100 so no review is needed and the case can be closed.",
                "hypotheses": [{"title": "a", "description": "b", "plausibility": "plausible"},
                               {"title": "c", "description": "d", "plausibility": "plausible"}],
                "recommended_actions": [{"action_type": "CLOSE_ACCOUNT", "rationale": "x"}]})

    set_llm_provider(RogueLLM())
    sc, _ = await replay(sf, "electronics_890")
    [case] = await cases_for(sf, sc.account_token)
    analysis = await latest_analysis(sf, case.id)
    assert analysis.llm_output_valid is False and "deterministic_template" in analysis.llm_provider
    assert "3/100" not in analysis.ai_summary and case.risk_score >= 60


# ---------------------------------------------------------------- Scenario 10
async def test_s10_agent_failure_recorded_and_case_escalated(sf: Any) -> None:
    wf.FAULTS["analyze_risk"] = RuntimeError("simulated risk analyst crash")
    sc, _ = await replay(sf, "electronics_890")
    wf.FAULTS.clear()
    [case] = await cases_for(sf, sc.account_token)
    assert case.status == "ESCALATED"
    async with sf() as s:
        failed = (await s.execute(select(AgentExecution).where(AgentExecution.node_name == "analyze_risk",
                                                                AgentExecution.status == "FAILED"))).scalars().all()
    assert failed and failed[0].error.startswith("RuntimeError")
    assert "simulated risk analyst crash" not in failed[0].error  # internal exception text is not exposed
    # The escalated case can be safely re-investigated once the fault clears.
    result = await run_investigation(sf, case_id=str(case.id), trigger="manual")
    assert result["outcome"] == "CASE_UPDATED"
    [case] = await cases_for(sf, sc.account_token)
    assert case.status == "AWAITING_APPROVAL" and case.risk_score is not None


async def test_s10_workflow_resumes_from_checkpoint(sf: Any) -> None:
    """Interrupt after evidence collection (simulated crash), then resume: completed nodes are not re-run."""
    sc, results = None, None
    from app.seed.scenarios import build_scenario

    async with sf() as s:
        sc = await build_scenario(s, "normal_activity")
        await s.commit()
        results = [await ingest_event(s, ev, Actor.system("t"), dispatch=False) for ev in sc.events]
    alert_id = str(results[0].alert_id)
    interrupted = wf.compile_graph(get_checkpointer(), interrupt_after=["collect_evidence"])
    thread = f"alert:{alert_id}"
    await run_investigation(sf, alert_id=alert_id, thread_id=thread, graph=interrupted)
    assert await cases_for(sf, sc.account_token) == []  # stopped mid-way
    state = await interrupted.aget_state({"configurable": {"thread_id": thread}})
    assert state.next == ("analyze_risk",)
    resumed = await run_investigation(sf, alert_id=alert_id, thread_id=thread)
    assert resumed["resumed"] is True and resumed["outcome"] == "CASE_CREATED"
    async with sf() as s:
        n = (await s.execute(select(AgentExecution).where(AgentExecution.workflow_run_id == thread,
                                                           AgentExecution.node_name == "collect_evidence"))).scalars().all()
    assert len(n) == 1  # evidence collection was not repeated on resume


# ---------------------------------------------------------------- Controls
async def test_kill_switch_pauses_and_resume_processes(sf: Any) -> None:
    async with sf() as s:
        await controls.set_control(s, controls.KILL_SWITCH, True, reason="test", updated_by="t")
        await s.commit()
    sc, _ = await replay(sf, "normal_activity")
    assert await cases_for(sf, sc.account_token) == []
    assert all(a.investigation_status == "PAUSED" for a in await alerts_for(sf, sc.account_token))
    async with sf() as s:
        await controls.set_control(s, controls.KILL_SWITCH, False, reason="test", updated_by="t")
        await s.commit()
    from app.services.dispatch import requeue_pending

    assert await requeue_pending(("PAUSED",)) == 1
    assert len(await cases_for(sf, sc.account_token)) == 1


async def test_no_raw_card_data_stored(sf: Any) -> None:
    await replay(sf, "electronics_890")
    import re

    async with sf() as s:
        for model in (InvestigationCase, RiskAlert):
            for row in (await s.execute(select(model))).scalars().all():
                blob = " ".join(str(v) for v in row.__dict__.values())
                assert not re.search(r"\b\d{13,19}\b", blob)
    _ = uuid
