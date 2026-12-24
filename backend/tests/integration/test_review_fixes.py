"""Regression tests for defects found in the principal-engineer review (agent interactions, races, authz)."""
from __future__ import annotations

import copy
import uuid
from typing import Any

import httpx
from sqlalchemy import select, update

from app.models import AgentExecution, DeadLetter, InvestigationCase, RiskAlert, RiskAnalysis
from app.orchestration import graph as wf
from app.orchestration.checkpoint import get_checkpointer
from app.orchestration.run_lease import run_lease
from app.orchestration.runner import run_investigation
from app.seed.scenarios import build_scenario
from app.services import controls
from app.services.audit import Actor
from app.services.intake import ingest_event
from tests.conftest import auth_headers, get_user, new_event
from tests.integration.helpers import alerts_for, cases_for, count
from tests.integration.helpers import replay as wf_replay
from tests.integration.test_api import API, case_for, replay


async def _set_case(sf: Any, case_id: Any, **values: Any) -> None:
    async with sf() as s:
        await s.execute(update(InvestigationCase).where(InvestigationCase.id == uuid.UUID(str(case_id))).values(**values))
        await s.commit()


# ---------------------------------------------------------------- object-level authorization
async def test_analyst_cannot_act_on_unassigned_case(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str]) -> None:
    data = await replay(client, analyst, "normal_activity")
    case = await case_for(client, analyst, data["account_token"])
    await _set_case(sf, case["id"], assigned_to_id=None)
    r = await client.post(f"{API}/cases/{case['id']}/disposition", json={"disposition": "FALSE_POSITIVE"}, headers=analyst)
    assert r.status_code == 403 and "unassigned" in r.json()["error"]["message"]
    assert (await client.post(f"{API}/cases/{case['id']}/investigate", headers=analyst)).status_code == 403


async def test_only_supervisor_can_leave_escalated(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str], supervisor: dict[str, str]) -> None:
    data = await replay(client, analyst, "normal_activity")
    case = await case_for(client, analyst, data["account_token"])
    await _set_case(sf, case["id"], status="ESCALATED")
    r = await client.post(f"{API}/cases/{case['id']}/disposition", json={"disposition": "FALSE_POSITIVE"}, headers=analyst)
    assert r.status_code == 403
    assert (await client.post(f"{API}/cases/{case['id']}/investigate", headers=analyst)).status_code == 403
    r = await client.post(f"{API}/cases/{case['id']}/disposition", json={"disposition": "FALSE_POSITIVE"}, headers=supervisor)
    assert r.status_code == 200 and r.json()["verified"]


async def test_analyst_cannot_override_someone_elses_decision(client: httpx.AsyncClient, analyst: dict[str, str], supervisor: dict[str, str]) -> None:
    data = await replay(client, analyst, "normal_activity")
    case = await case_for(client, analyst, data["account_token"])
    r = await client.post(f"{API}/cases/{case['id']}/disposition", json={"disposition": "CONFIRMED_SUSPICIOUS"}, headers=supervisor)
    assert r.status_code == 200
    admin = await auth_headers(client, "admin@finflow.demo")  # a second person is needed even for a supervisor's decision
    r = await client.post(f"{API}/cases/{case['id']}/disposition/approvals/{r.json()['approval_id']}", json={"decision": "approve"}, headers=admin)
    assert r.status_code == 200 and r.json()["status"] == "VERIFIED"
    r = await client.post(f"{API}/cases/{case['id']}/disposition", json={"disposition": "FALSE_POSITIVE"}, headers=analyst)
    assert r.status_code == 403


async def test_interrupted_disposition_resumes_with_same_key(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str]) -> None:
    """A crash between the EXECUTING write and the final write must not leave the case stuck."""
    data = await replay(client, analyst, "normal_activity")
    case = await case_for(client, analyst, data["account_token"])
    async with sf() as s:
        c = await s.get(InvestigationCase, uuid.UUID(case["id"]))
        receipt = dict(c.action_receipt or {})
        receipt["applied_update_keys"] = [*receipt.get("applied_update_keys", []), "k-crash:executing"]
        c.action_receipt, c.status = receipt, "EXECUTING"
        await s.commit()
    body = {"disposition": "FALSE_POSITIVE"}
    other = await client.post(f"{API}/cases/{case['id']}/disposition", json=body, headers={**analyst, "Idempotency-Key": "k-other"})
    assert other.status_code == 409  # nothing else may race an in-flight disposition
    r = await client.post(f"{API}/cases/{case['id']}/disposition", json=body, headers={**analyst, "Idempotency-Key": "k-crash"})
    assert r.status_code == 200 and r.json()["verified"] and r.json()["status"] == "VERIFIED"


async def test_default_disposition_key_is_stable_across_retries(client: httpx.AsyncClient, analyst: dict[str, str]) -> None:
    data = await replay(client, analyst, "normal_activity")
    case = await case_for(client, analyst, data["account_token"])
    body = {"disposition": "FALSE_POSITIVE", "note": "retry me"}
    r1 = await client.post(f"{API}/cases/{case['id']}/disposition", json=body, headers=analyst)
    r2 = await client.post(f"{API}/cases/{case['id']}/disposition", json=body, headers=analyst)  # client retry, no key
    assert r1.json()["verified"] and r2.json()["idempotent_replay"] is True


# ---------------------------------------------------------------- intake / API
async def test_login_lockout_returns_429(client: httpx.AsyncClient) -> None:
    for _ in range(5):
        r = await client.post(f"{API}/auth/login", json={"email": "analyst@finflow.demo", "password": "wrong-password"})
        assert r.status_code == 401
    r = await client.post(f"{API}/auth/login", json={"email": "analyst@finflow.demo", "password": "FinFlow!Demo1"})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0


async def test_alert_ref_reuse_by_another_event_is_a_conflict(client: httpx.AsyncClient, analyst: dict[str, str]) -> None:
    first = new_event(source="scenario_replay", payload={"alert_ref": "ALT-REVIEW-1"})
    assert (await client.post(f"{API}/alerts", json=first, headers=analyst)).status_code == 202
    second = new_event(source="scenario_replay", payload={"alert_ref": "ALT-REVIEW-1"})
    assert (await client.post(f"{API}/alerts", json=second, headers=analyst)).status_code == 409


async def test_dead_letter_replay_converges(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str]) -> None:
    r = await client.post(f"{API}/alerts", json=new_event(event_type="account.freeze", source="scenario_replay"), headers=analyst)
    dl_id = r.json()["error"]["details"]["dead_letter_id"]
    for _ in range(2):
        rr = await client.post(f"{API}/alerts/replay", json={"dead_letter_ids": [dl_id]}, headers=analyst)
        assert rr.status_code == 202 and rr.json()["rejected"] == 1
    assert await count(sf, DeadLetter) == 1  # failed replays update the same dead letter, not new ones
    listed = (await client.get(f"{API}/alerts/dead-letters", headers=analyst)).json()["items"][0]
    assert listed["source"] == "scenario_replay" and listed["event_type"] == "account.freeze"


async def test_severity_and_priority_sort_by_rank(client: httpx.AsyncClient, analyst: dict[str, str]) -> None:
    for sc in ("normal_activity", "electronics_890", "missing_evidence"):
        await replay(client, analyst, sc)
    rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
    alerts = (await client.get(f"{API}/alerts", params={"sort": "-severity", "page_size": 100}, headers=analyst)).json()["items"]
    sev = [rank[a["severity"]] for a in alerts]
    assert sev == sorted(sev, reverse=True) and len(set(sev)) > 1
    cases = (await client.get(f"{API}/cases", params={"sort": "priority", "page_size": 100}, headers=analyst)).json()["items"]
    pri = [rank[c["priority"]] for c in cases]
    assert pri == sorted(pri)


async def test_export_returns_blob_key_not_host_path(client: httpx.AsyncClient, supervisor: dict[str, str], analyst: dict[str, str]) -> None:
    data = await replay(client, analyst, "normal_activity")
    case = await case_for(client, analyst, data["account_token"])
    r = (await client.post(f"{API}/cases/{case['id']}/export", headers=supervisor)).json()
    assert r["location"].startswith(f"cases/{case['case_ref']}/evidence-packet-") and r["location"].endswith(".json")
    assert "/" not in r["location"].split(f"cases/{case['case_ref']}/", 1)[1]  # a logical key, no host path


# ---------------------------------------------------------------- agent interactions
async def test_new_alert_does_not_undo_escalation(sf: Any) -> None:
    sc, _ = await wf_replay(sf, "electronics_890")
    case = (await cases_for(sf, sc.account_token))[0]
    await _set_case(sf, case.id, status="ESCALATED", priority="CRITICAL")
    before = await count(sf, RiskAnalysis, RiskAnalysis.case_id == case.id)
    a = (await alerts_for(sf, sc.account_token))[0]
    ev = new_event(entity_id=a.transaction_ref, occurred_at=a.occurred_at.isoformat(),
                   payload={"account_token": sc.account_token, "rule_code": "REVIEW_NEW_RULE", "severity": "LOW"})
    async with sf() as s:
        await ingest_event(s, ev, Actor.system("test"))
    after = (await cases_for(sf, sc.account_token))
    assert len(after) == 1 and after[0].status == "ESCALATED" and after[0].priority == "CRITICAL"
    assert await count(sf, RiskAnalysis, RiskAnalysis.case_id == case.id) == before + 1  # re-analysed, still escalated


async def test_group_expansion_dedupes_within_a_batch(sf: Any) -> None:
    async with sf() as s:
        sc = await build_scenario(s, "normal_activity")
        await s.commit()
        base = sc.events[0]
        sibling = copy.deepcopy(base)
        sibling["event_id"] = str(uuid.uuid4())
        sibling["payload"].pop("alert_ref", None)
        sibling["payload"]["rule_code"] = "REVIEW_SIBLING_RULE"
        twin = copy.deepcopy(sibling)
        twin["event_id"] = str(uuid.uuid4())  # same transaction + rule as the sibling: a duplicate
        anchor = await ingest_event(s, base, Actor.system("t"), dispatch=False)
        await ingest_event(s, sibling, Actor.system("t"), dispatch=False)
        await ingest_event(s, twin, Actor.system("t"), dispatch=False)
    await run_investigation(sf, alert_id=str(anchor.alert_id))
    case = (await cases_for(sf, sc.account_token))[0]
    assert await count(sf, RiskAlert, RiskAlert.case_id == case.id) == 2  # anchor + sibling, not the twin


async def test_run_lease_is_exclusive(sf: Any) -> None:
    async with run_lease(sf, "alert:x") as first:
        async with run_lease(sf, "alert:x") as second:
            assert first and not second
    async with run_lease(sf, "alert:x") as again:
        assert again


async def test_kill_switch_engaged_mid_run_stops_before_case_write_and_resumes(sf: Any) -> None:
    async with sf() as s:
        sc = await build_scenario(s, "normal_activity")
        await s.commit()
        res = await ingest_event(s, sc.events[0], Actor.system("t"), dispatch=False)
    alert_id, thread = str(res.alert_id), f"alert:{res.alert_id}"
    partial = wf.compile_graph(get_checkpointer(), interrupt_after=["evaluate_policy"])
    await run_investigation(sf, alert_id=alert_id, thread_id=thread, graph=partial)
    async with sf() as s:  # a step left RUNNING by a crashed worker
        s.add(AgentExecution(workflow_run_id=thread, agent_name="Evidence Agent", node_name="ghost", status="RUNNING"))
        await controls.set_control(s, controls.KILL_SWITCH, True, reason="test", updated_by="t")
        await s.commit()
    out = await run_investigation(sf, alert_id=alert_id)
    assert out["outcome"] == "PAUSED" and await cases_for(sf, sc.account_token) == []
    assert (await alerts_for(sf, sc.account_token))[0].investigation_status == "PAUSED"
    async with sf() as s:
        ghost = (await s.execute(select(AgentExecution).where(AgentExecution.node_name == "ghost"))).scalar_one()
        assert ghost.status == "FAILED" and "Interrupted" in (ghost.error or "")
        await controls.set_control(s, controls.KILL_SWITCH, False, reason="test", updated_by="t")
        await s.commit()
    from app.services.dispatch import requeue_pending

    assert await requeue_pending(("PAUSED",)) == 1
    assert len(await cases_for(sf, sc.account_token)) == 1
    assert await count(sf, AgentExecution, AgentExecution.workflow_run_id == thread, AgentExecution.node_name == "collect_evidence") == 1


async def test_resumed_case_write_does_not_duplicate_analysis(sf: Any) -> None:
    async with sf() as s:
        sc = await build_scenario(s, "normal_activity")
        await s.commit()
        res = await ingest_event(s, sc.events[0], Actor.system("t"), dispatch=False)
    thread = f"alert:{res.alert_id}"
    # Interrupt *after* the case write: the analysis exists; re-running the write node must not add another.
    partial = wf.compile_graph(get_checkpointer(), interrupt_after=["create_or_update_case"])
    await run_investigation(sf, alert_id=str(res.alert_id), thread_id=thread, graph=partial)
    case = (await cases_for(sf, sc.account_token))[0]
    from app.agents.base import AgentContext
    from app.agents.case_orchestrator import CaseOrchestratorAgent
    from app.connectors.case_management import CaseManagementAPI

    api = CaseManagementAPI(sf)
    async with sf() as s:
        existing = (await s.execute(select(RiskAnalysis).where(RiskAnalysis.case_id == case.id))).scalar_one()
    _, created = await api.add_analysis(case.id, {"risk_score": existing.risk_score, "risk_level": existing.risk_level,
                                                  "ai_summary": existing.ai_summary}, analysis_key=thread)
    assert created is False
    assert CaseOrchestratorAgent(AgentContext(session_factory=sf, run_id=thread)) is not None
    await run_investigation(sf, alert_id=str(res.alert_id), thread_id=thread)
    assert await count(sf, RiskAnalysis, RiskAnalysis.case_id == case.id) == 1


async def test_users_endpoint_hides_emails_from_analysts(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str]) -> None:
    me = await get_user(sf, "analyst@finflow.demo")
    users = (await client.get(f"{API}/auth/users", headers=analyst)).json()
    others = [u for u in users if u["id"] != str(me.id)]
    assert others and all(not u.get("email") for u in others)
    sup = await auth_headers(client, "supervisor@finflow.demo")
    assert any(u.get("email") for u in (await client.get(f"{API}/auth/users", headers=sup)).json())
