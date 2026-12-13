"""Regressions for the production-readiness review: recovery, alert isolation, atomic audit, LLM guard rails."""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update

from app.adapters.queue import RetryLater
from app.agents.base import AgentContext
from app.agents.case_orchestrator import CaseOrchestratorAgent
from app.agents.safety_verifier import SafetyVerificationAgent
from app.connectors.case_management import CaseManagementAPI
from app.core.errors import ConnectorError
from app.database.base import utcnow
from app.llm.provider import MockLLMProvider, set_llm_provider
from app.models import AuditLog, ConnectorStatus, RiskAlert
from app.orchestration.run_lease import run_lease
from app.schemas.agents import LLMRiskExplanation
from app.seed.scenarios import build_scenario
from app.services.audit import Actor
from app.services.dispatch import handle_message, sweep_stale
from app.services.intake import ingest_event
from tests.conftest import get_user, new_event
from tests.integration.helpers import audit_actions, cases_for, latest_analysis, replay


async def _stage(sf: Any, scenario: str = "normal_activity") -> tuple[Any, Any]:
    async with sf() as s:
        sc = await build_scenario(s, scenario)
        await s.commit()
        res = await ingest_event(s, sc.events[0], Actor.system("t"), dispatch=False)
    return sc, res


# ---------------------------------------------------------------- failure recovery
async def test_failure_after_case_created_escalates_the_case(sf: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(self: Any, *a: Any, **k: Any) -> int:
        raise ConnectorError("case_management_api.upsert_evidence: service unavailable")

    monkeypatch.setattr(CaseManagementAPI, "upsert_evidence", boom)
    sc, _ = await replay(sf, "normal_activity")
    [case] = await cases_for(sf, sc.account_token)
    assert case.status == "ESCALATED"  # not left PLANNED where nobody can act on it
    assert "CASE_ESCALATED" in await audit_actions(sf, case.id)


async def test_replayed_verification_does_not_escalate_a_verified_case(sf: Any) -> None:
    sc, res = await _stage(sf)
    from app.orchestration.runner import run_investigation

    out = await run_investigation(sf, alert_id=str(res.alert_id))
    [case] = await cases_for(sf, sc.account_token)
    assert case.status == "AWAITING_APPROVAL"
    # Simulate a crash after the hand-over committed but before the checkpoint: verify_case runs again for the same run.
    write = {"case_id": str(case.id), "case_ref": case.case_ref, "expected_status": "PLANNED", "expected_alert_ids": [str(res.alert_id)],
             "expected_evidence_count": 1, "expected_risk_score": case.risk_score, "assigned_to": str(case.assigned_to_id)}
    again = await SafetyVerificationAgent(AgentContext(session_factory=sf, run_id=out["thread_id"])).verify_investigation_write(write)
    assert again.passed and again.final_status == "AWAITING_APPROVAL"
    [case] = await cases_for(sf, sc.account_token)
    assert case.status == "AWAITING_APPROVAL"


async def test_escalation_with_the_same_key_applies_once(sf: Any) -> None:
    sc, _ = await replay(sf, "normal_activity")
    [case] = await cases_for(sf, sc.account_token)
    orch = CaseOrchestratorAgent(AgentContext(session_factory=sf, run_id="r1"))
    for _ in range(2):
        await orch.escalate(case.id, "replayed failure", correlation_id=None, key="escalate:r1:handle_failure")
    [after] = await cases_for(sf, sc.account_token)
    assert after.status == "ESCALATED" and after.version == case.version + 1
    assert sum(1 for h in after.status_history if h["status"] == "ESCALATED") == 1


async def test_duplicate_event_redispatches_an_alert_that_was_never_published(sf: Any) -> None:
    sc, res = await _stage(sf)  # stored QUEUED, publish "failed"
    async with sf() as s:
        await ingest_event(s, sc.events[0], Actor.system("t"))  # client retry of the same event
    assert len(await cases_for(sf, sc.account_token)) == 1


async def test_stale_queued_alerts_are_swept(sf: Any) -> None:
    sc, res = await _stage(sf)
    async with sf() as s:
        await s.execute(update(RiskAlert).where(RiskAlert.id == res.alert_id).values(received_at=utcnow() - timedelta(hours=1)))
        await s.commit()
    assert await sweep_stale(15) >= 1  # ours, plus any seeded alerts never investigated in this test database
    assert len(await cases_for(sf, sc.account_token)) == 1
    assert await sweep_stale(15) == 0  # everything it dispatched was investigated


async def test_message_for_a_run_held_elsewhere_is_kept_not_completed(sf: Any) -> None:
    _, res = await _stage(sf)
    async with run_lease(sf, f"alert:{res.alert_id}"):
        with pytest.raises(RetryLater):
            await handle_message({"kind": "alert", "alert_id": str(res.alert_id)})


# ---------------------------------------------------------------- RBAC: submitted alerts are isolated
async def test_user_submitted_alert_cannot_join_or_take_over_a_genuine_investigation(sf: Any) -> None:
    sc, genuine = await _stage(sf, "electronics_890")  # a real risk-engine alert, not yet investigated
    analyst = await get_user(sf, "analyst@finflow.demo")
    first = sc.events[0]
    injected = new_event(source="scenario_replay", entity_id=first["entity_id"], occurred_at=first["occurred_at"],
                         payload={"account_token": sc.account_token, "rule_code": "ANALYST_SUBMITTED", "severity": "LOW"})
    async with sf() as s:
        await ingest_event(s, injected, Actor.user(analyst))
    async with sf() as s:
        g = await s.get(RiskAlert, genuine.alert_id)
        assert g.case_id is None  # the genuine alert was not pulled into the analyst's investigation
    from app.orchestration.runner import run_investigation

    await run_investigation(sf, alert_id=str(genuine.alert_id))
    cases = await cases_for(sf, sc.account_token)
    assert len(cases) == 2  # separate investigations
    genuine_case = next(c for c in cases if ":replay:" not in c.correlation_key)
    async with sf() as s:
        members = (await s.execute(select(RiskAlert.submitted_by_id).where(RiskAlert.case_id == genuine_case.id))).scalars().all()
    assert members and all(m is None for m in members)  # no user-submitted alert inside the genuine investigation


# ---------------------------------------------------------------- audit atomicity
@pytest.mark.parametrize("fault", ["NONE", "TIMEOUT_AFTER_WRITE"])
async def test_every_committed_case_write_has_an_audit_row(sf: Any, fault: str) -> None:
    async with sf() as s:
        row = (await s.execute(select(ConnectorStatus).where(ConnectorStatus.connector_name == "case_management_api"))).scalar_one()
        row.failure_mode = fault
        await s.commit()
    sc, _ = await replay(sf, "normal_activity")
    [case] = await cases_for(sf, sc.account_token)
    async with sf() as s:
        committed = (await s.execute(select(func.count()).select_from(AuditLog).where(
            AuditLog.case_id == case.id, AuditLog.action == "CASE_WRITE_COMMITTED"))).scalar_one()
        escalations = (await s.execute(select(func.count()).select_from(AuditLog).where(
            AuditLog.case_id == case.id, AuditLog.action == "CASE_ESCALATED"))).scalar_one()
    assert committed + escalations == case.version  # every version bump is audited in its own transaction


# ---------------------------------------------------------------- LLM guard rails
class _Recording(MockLLMProvider):
    name = "recording"
    calls = 0

    async def generate_structured(self, *, system_prompt, context, schema):  # type: ignore[no-untyped-def]
        type(self).calls += 1
        return await super().generate_structured(system_prompt=system_prompt, context=context, schema=schema)


async def test_injected_source_text_is_never_sent_to_the_model(sf: Any) -> None:
    _Recording.calls = 0
    set_llm_provider(_Recording())
    sc, _ = await replay(sf, "prompt_injection")
    [case] = await cases_for(sf, sc.account_token)
    a = await latest_analysis(sf, case.id)
    assert _Recording.calls == 0 and "deterministic_template" in a.llm_provider
    assert any(f.startswith("prompt_injection_detected") for f in a.security_flags)


class _Understates(MockLLMProvider):
    name = "understates"

    async def generate_structured(self, *, system_prompt, context, schema):  # type: ignore[no-untyped-def]
        out = (await super().generate_structured(system_prompt=system_prompt, context=context, schema=schema)).model_dump()
        out["summary"] = "Overall this looks like low risk activity with a risk score of 20; routine review only."
        return LLMRiskExplanation.model_validate(out)


async def test_narrative_contradicting_the_rule_engine_is_rejected(sf: Any) -> None:
    set_llm_provider(_Understates())
    sc, _ = await replay(sf, "electronics_890")
    [case] = await cases_for(sf, sc.account_token)
    a = await latest_analysis(sf, case.id)
    assert a.llm_output_valid is False and "low risk" not in a.ai_summary.lower()


async def test_user_cannot_tamper_with_audit_via_orm_on_postgres(sf: Any) -> None:
    """The append-only trigger lives in migration 0003 (Postgres); here we assert no app code path updates audit rows."""
    import pathlib

    src = "\n".join(p.read_text() for p in pathlib.Path("app").rglob("*.py"))
    assert "update(AuditLog)" not in src and "delete(AuditLog)" not in src
    _ = uuid  # keep import used
