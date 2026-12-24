"""API-level acceptance tests: RBAC, policy gateway via API, disposition verification, traceability."""
from __future__ import annotations

import re
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.models import AuditLog, ConnectorStatus, InvestigationCase
from app.policies.gateway import PROHIBITED_ACTIONS
from tests.conftest import auth_headers, get_user, new_event

API = "/api/v1"


async def replay(client: httpx.AsyncClient, headers: dict[str, str], scenario: str = "electronics_890") -> dict[str, Any]:
    r = await client.post(f"{API}/alerts/replay", json={"scenario": scenario}, headers=headers)
    assert r.status_code == 202, r.text
    return r.json()


async def case_for(client: httpx.AsyncClient, headers: dict[str, str], account: str) -> dict[str, Any]:
    r = await client.get(f"{API}/cases", params={"q": account}, headers=headers)
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 1, items
    return items[0]


# ---------------------------------------------------------------- auth
async def test_login_and_me(client: httpx.AsyncClient, analyst: dict[str, str]) -> None:
    r = await client.get(f"{API}/auth/me", headers=analyst)
    assert r.status_code == 200 and r.json()["user"]["role"] == "ANALYST"
    assert "disposition_case" in r.json()["permissions"] and "manage_system" not in r.json()["permissions"]


async def test_bad_login_rejected_and_audited(client: httpx.AsyncClient, sf: Any) -> None:
    r = await client.post(f"{API}/auth/login", json={"email": "analyst@finflow.demo", "password": "wrong"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
    async with sf() as s:
        assert (await s.execute(select(AuditLog).where(AuditLog.action == "LOGIN_FAILED"))).scalars().first() is not None


# ---------------------------------------------------------------- Scenario 7
@pytest.mark.parametrize("path", ["/cases", "/alerts", "/dashboard/overview", "/audit", "/agents/executions", "/connectors/status"])
async def test_s7_unauthenticated_denied(client: httpx.AsyncClient, path: str) -> None:
    r = await client.get(API + path)
    assert r.status_code == 401


async def test_s7_invalid_token_denied(client: httpx.AsyncClient) -> None:
    r = await client.get(f"{API}/cases", headers={"Authorization": "Bearer forged.token.value"})
    assert r.status_code == 401


async def test_s7_rbac_enforced_on_backend(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str], auditor: dict[str, str]) -> None:
    # Analyst cannot read the global audit log, assign cases, or operate system controls.
    assert (await client.get(f"{API}/audit", headers=analyst)).status_code == 403
    assert (await client.put(f"{API}/system/controls/investigation_kill_switch", json={"enabled": True}, headers=analyst)).status_code == 403
    assert (await client.post(f"{API}/connectors/merchant_api/fault", json={"failure_mode": "DOWN"}, headers=analyst)).status_code == 403
    # Auditor is read-only.
    assert (await client.get(f"{API}/audit", headers=auditor)).status_code == 200
    assert (await client.post(f"{API}/alerts/replay", json={"scenario": "normal_activity"}, headers=auditor)).status_code == 403
    async with sf() as s:
        c = (await s.execute(select(InvestigationCase).limit(1))).scalar_one()
    r = await client.post(f"{API}/cases/{c.id}/disposition", json={"disposition": "FALSE_POSITIVE"}, headers=auditor)
    assert r.status_code == 403
    async with sf() as s:
        denied = (await s.execute(select(AuditLog).where(AuditLog.action == "ACCESS_DENIED"))).scalars().all()
    assert len(denied) >= 5


async def test_s7_analyst_cannot_disposition_someone_elses_case(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str]) -> None:
    data = await replay(client, analyst, "normal_activity")
    case = await case_for(client, analyst, data["account_token"])
    other = await get_user(sf, "analyst2@finflow.demo")
    sup = await auth_headers(client, "supervisor@finflow.demo")
    r = await client.post(f"{API}/cases/{case['id']}/assign", json={"analyst_id": str(other.id)}, headers=sup)
    assert r.status_code == 200 and r.json()["verified"]
    r = await client.post(f"{API}/cases/{case['id']}/disposition", json={"disposition": "FALSE_POSITIVE"}, headers=analyst)
    assert r.status_code == 403


# ---------------------------------------------------------------- Scenario 4
@pytest.mark.parametrize("action", sorted(PROHIBITED_ACTIONS))
async def test_s4_adverse_action_requests_blocked_via_api(client: httpx.AsyncClient, sf: Any, admin: dict[str, str], action: str) -> None:
    async with sf() as s:
        c = (await s.execute(select(InvestigationCase).limit(1))).scalar_one()
    r = await client.post(f"{API}/cases/{c.id}/actions", json={"action_type": action, "reason": "customer looks risky"}, headers=admin)
    assert r.status_code == 403
    body = r.json()["error"]
    assert body["code"] == "policy_violation" and body["details"]["rule"] == "PROHIBITED_ACTION"
    async with sf() as s:
        rows = (await s.execute(select(AuditLog).where(AuditLog.action == "POLICY_BLOCKED", AuditLog.entity_id == action))).scalars().all()
    assert rows and rows[0].result == "BLOCKED"


async def test_s4_no_adverse_action_endpoint_or_connector_exists(client: httpx.AsyncClient) -> None:
    spec = (await client.get("/api/openapi.json")).json()
    paths = " ".join(spec["paths"]).lower()
    for word in ("freeze", "hold", "transfer", "refund", "block_card", "filing"):
        assert word not in paths
    from app.connectors.base import CONNECTOR_CATALOG

    assert not any(w in k for k in CONNECTOR_CATALOG for w in ("freeze", "hold", "payment", "transfer"))


# ---------------------------------------------------------------- Scenario 6
async def test_s6_disposition_updates_and_verifies(client: httpx.AsyncClient, analyst: dict[str, str], supervisor: dict[str, str],
                                                   auditor: dict[str, str]) -> None:
    data = await replay(client, analyst)
    case = await case_for(client, analyst, data["account_token"])
    assert case["status"] == "AWAITING_APPROVAL" and case["alert_count"] == 3
    r = await client.post(f"{API}/cases/{case['id']}/disposition",
                          json={"disposition": "CONFIRMED_SUSPICIOUS", "note": "Customer did not recognise the purchases."}, headers=analyst)
    assert r.status_code == 200 and r.json()["pending_approval"], r.text
    r = await client.post(f"{API}/cases/{case['id']}/disposition/approvals/{r.json()['approval_id']}", json={"decision": "approve"},
                          headers=supervisor)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["verified"] is True and res["status"] == "VERIFIED"
    assert {c["name"] for c in res["checks"]} >= {"disposition_persisted", "status_transition", "note_persisted"}
    detail = (await client.get(f"{API}/cases/{case['id']}", headers=analyst)).json()
    assert detail["disposition"] == "CONFIRMED_SUSPICIOUS" and detail["verification_status"] == "PASSED"
    assert [h["status"] for h in detail["status_history"]][-2:] == ["EXECUTING", "VERIFIED"]
    # The case audit trail needs VIEW_AUDIT: analysts are refused, auditors can read it.
    assert (await client.get(f"{API}/cases/{case['id']}/audit", headers=analyst)).status_code == 403
    audit = (await client.get(f"{API}/cases/{case['id']}/audit", headers=auditor)).json()
    acts = [a["action"] for a in audit]
    assert "DISPOSITION_RECORDED" in acts and "CASE_UPDATE_VERIFIED" in acts


async def test_s6_disposition_idempotent_and_override(client: httpx.AsyncClient, analyst: dict[str, str]) -> None:
    data = await replay(client, analyst, "normal_activity")
    case = await case_for(client, analyst, data["account_token"])
    h = {**analyst, "Idempotency-Key": "disp-key-1"}
    body = {"disposition": "FALSE_POSITIVE", "note": "Routine grocery purchase."}
    r1 = await client.post(f"{API}/cases/{case['id']}/disposition", json=body, headers=h)
    r2 = await client.post(f"{API}/cases/{case['id']}/disposition", json=body, headers=h)
    assert r1.json()["verified"] and r2.json()["idempotent_replay"] is True
    # Analyst override always available: change the decision later.
    r3 = await client.post(f"{API}/cases/{case['id']}/disposition", json={"disposition": "NEEDS_FURTHER_INVESTIGATION"}, headers=analyst)
    assert r3.status_code == 200 and r3.json()["status"] == "AWAITING_APPROVAL"


async def test_s6_disposition_timeout_after_write_reconciled(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str]) -> None:
    data = await replay(client, analyst, "normal_activity")
    case = await case_for(client, analyst, data["account_token"])
    async with sf() as s:
        row = (await s.execute(select(ConnectorStatus).where(ConnectorStatus.connector_name == "case_management_api"))).scalar_one()
        row.failure_mode = "TIMEOUT_AFTER_WRITE"
        await s.commit()
    r = await client.post(f"{API}/cases/{case['id']}/disposition", json={"disposition": "FALSE_POSITIVE"}, headers=analyst)
    assert r.status_code == 200 and r.json()["verified"] and r.json()["reconciled"] is True
    detail = (await client.get(f"{API}/cases/{case['id']}", headers=analyst)).json()
    assert [h["status"] for h in detail["status_history"]].count("VERIFIED") == 1  # applied exactly once


# ---------------------------------------------------------------- Scenario 8 via API
async def test_s8_invalid_event_api(client: httpx.AsyncClient, analyst: dict[str, str]) -> None:
    r = await client.post(f"{API}/alerts", json=new_event(event_type="account.freeze", source="scenario_replay"), headers=analyst)
    assert r.status_code == 422 and r.json()["error"]["details"]["dead_letter_id"]
    dl = (await client.get(f"{API}/alerts/dead-letters", headers=analyst)).json()
    assert dl["total"] == 1


async def test_user_cannot_claim_a_machine_source(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str]) -> None:
    """Provenance cannot be forged: a person may not submit an event labelled as coming from the risk engine."""
    r = await client.post(f"{API}/alerts", json=new_event(source="risk_engine"), headers=analyst)
    assert r.status_code == 403
    async with sf() as s:
        assert (await s.execute(select(AuditLog).where(AuditLog.action == "EVENT_SOURCE_REJECTED"))).scalars().first()


async def test_ingest_valid_event_api(client: httpx.AsyncClient, analyst: dict[str, str]) -> None:
    ev = new_event(source="scenario_replay")
    r = await client.post(f"{API}/alerts", json=ev, headers=analyst)
    assert r.status_code == 202 and not r.json()["duplicate_event"]
    r2 = await client.post(f"{API}/alerts", json=ev, headers=analyst)
    assert r2.json()["duplicate_event"] is True


# ---------------------------------------------------------------- listing / dashboard / system
async def test_alert_list_filter_sort_paginate(client: httpx.AsyncClient, analyst: dict[str, str]) -> None:
    await replay(client, analyst)
    r = await client.get(f"{API}/alerts", params={"page_size": 5, "sort": "-amount"}, headers=analyst)
    body = r.json()
    assert r.status_code == 200 and len(body["items"]) == 5 and body["total"] >= 20
    amounts = [float(i["amount"]) for i in body["items"] if i["amount"] is not None]
    assert amounts == sorted(amounts, reverse=True)
    dup = (await client.get(f"{API}/alerts", params={"investigation_status": "DUPLICATE"}, headers=analyst)).json()
    assert dup["total"] >= 1 and all(i["investigation_status"] == "DUPLICATE" for i in dup["items"])
    one = body["items"][0]
    d = (await client.get(f"{API}/alerts/{one['id']}", headers=analyst)).json()
    assert d["alert_ref"] == one["alert_ref"]
    assert (await client.get(f"{API}/alerts", params={"sort": "drop table"}, headers=analyst)).status_code == 422


async def test_case_filters(client: httpx.AsyncClient, analyst: dict[str, str]) -> None:
    await replay(client, analyst, "missing_evidence")
    r = (await client.get(f"{API}/cases", params={"evidence": "incomplete", "include_historical": False}, headers=analyst)).json()
    assert r["total"] >= 1 and all(not c["is_evidence_complete"] for c in r["items"])
    r = (await client.get(f"{API}/cases", params={"status": "VERIFIED"}, headers=analyst)).json()
    assert all(c["status"] == "VERIFIED" for c in r["items"])
    r = (await client.get(f"{API}/cases", params={"assigned_to": "me"}, headers=analyst)).json()
    assert r["total"] >= 1


async def test_dashboard_reflects_investigation(client: httpx.AsyncClient, analyst: dict[str, str]) -> None:
    before = (await client.get(f"{API}/dashboard/overview", headers=analyst)).json()
    await replay(client, analyst)
    after = (await client.get(f"{API}/dashboard/overview", headers=analyst)).json()
    assert after["total_alerts"] == before["total_alerts"] + 4
    assert after["duplicate_alerts"] == before["duplicate_alerts"] + 1
    assert after["awaiting_review"] == before["awaiting_review"] + 1
    m = (await client.get(f"{API}/dashboard/metrics", headers=analyst)).json()
    assert len(m["alert_trend"]) == 14 and {r["level"] for r in m["risk_distribution"]} == {"LOW", "MEDIUM", "HIGH", "CRITICAL"}


async def test_connectors_controls_and_agents(client: httpx.AsyncClient, admin: dict[str, str]) -> None:
    conns = (await client.get(f"{API}/connectors/status", headers=admin)).json()
    assert {c["connector_name"] for c in conns} == {"risk_feed", "transaction_api", "merchant_api", "device_intel_api",
                                                     "case_management_api", "postgresql", "llm_provider"}
    r = await client.post(f"{API}/connectors/merchant_api/fault", json={"failure_mode": "DOWN"}, headers=admin)
    assert r.json()["status"] == "DOWN"
    r = await client.put(f"{API}/system/controls/queue_paused", json={"enabled": True, "reason": "maintenance"}, headers=admin)
    assert r.status_code == 200
    ctl = (await client.get(f"{API}/system/controls", headers=admin)).json()
    assert ctl["controls"]["queue_paused"]["enabled"] is True
    await replay(client, admin, "normal_activity")
    s = (await client.get(f"{API}/agents/summary", headers=admin)).json()
    assert len(s) == 6
    ex = (await client.get(f"{API}/agents/executions", params={"page_size": 3}, headers=admin)).json()
    d = (await client.get(f"{API}/agents/executions/{ex['items'][0]['id']}", headers=admin)).json()
    assert d["workflow_steps"]
    h = (await client.get(f"{API}/health")).json()
    assert h["status"] == "ok" and "llm_provider" not in h and "environment" not in h  # no fingerprinting unauthenticated
    assert (await client.get(f"{API}/system/info")).status_code == 401
    info = (await client.get(f"{API}/system/info", headers=admin)).json()
    assert info["llm_provider"] == "mock"


async def test_connector_health_reflects_real_traffic(client: httpx.AsyncClient, admin: dict[str, str]) -> None:
    def counts(rows: list[dict[str, Any]]) -> dict[str, int]:
        return {c["connector_name"]: c["success_count"] for c in rows}

    before = counts((await client.get(f"{API}/connectors/status", headers=admin)).json())
    await replay(client, admin)
    after = counts((await client.get(f"{API}/connectors/status", headers=admin)).json())
    for name in ("risk_feed", "transaction_api", "merchant_api", "device_intel_api", "case_management_api"):
        assert after[name] > before[name], name


async def test_manual_case_and_reconcile_and_export(client: httpx.AsyncClient, supervisor: dict[str, str], sf: Any) -> None:
    from app.models import RiskAlert

    async with sf() as s:
        a = (await s.execute(select(RiskAlert).where(RiskAlert.case_id.is_(None)).limit(1))).scalar_one()
    r = await client.post(f"{API}/cases", json={"alert_ids": [str(a.id)]}, headers=supervisor)
    assert r.status_code == 201
    r2 = await client.post(f"{API}/cases", json={"alert_ids": [str(a.id)]}, headers=supervisor)
    assert r2.status_code == 409  # already cased → never duplicated
    cid = r.json()["case_id"]
    inv = await client.post(f"{API}/cases/{cid}/investigate", headers=supervisor)
    assert inv.status_code == 202 and inv.json()["outcome"] == "CASE_UPDATED"
    rec = (await client.post(f"{API}/cases/{cid}/reconcile", headers=supervisor)).json()
    assert rec["authoritative_status"] == "AWAITING_APPROVAL"
    ex = await client.post(f"{API}/cases/{cid}/export", headers=supervisor)
    assert ex.status_code == 200 and re.fullmatch(r"cases/CASE-[\w-]+/evidence-packet-\d{8}T\d{6}Z-[0-9a-f]{8}\.json", ex.json()["location"])


# ---------------------------------------------------------------- Acceptance gate: traceability
async def test_gate_every_case_write_is_audited(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str]) -> None:
    for sc in ("electronics_890", "duplicate_alerts", "missing_evidence", "prompt_injection", "normal_activity"):
        await replay(client, analyst, sc)
    async with sf() as s:
        cases = (await s.execute(select(InvestigationCase).where(InvestigationCase.is_historical.is_(False)))).scalars().all()
        for c in cases:
            acts = set((await s.execute(select(AuditLog.action).where(AuditLog.case_id == c.id))).scalars().all())
            assert acts & {"CASE_CREATED", "CASE_CREATED_RECONCILED", "EXCEPTION_CASE_CREATED", "CASE_CREATED_MANUAL"}, c.case_ref
            assert "EVIDENCE_ATTACHED" in acts and "CASE_VERIFIED" in acts
            n_updates = len([k for k in (c.action_receipt or {}).get("applied_update_keys", []) if not k.startswith("create:")])
            n_audited = len((await s.execute(select(AuditLog).where(AuditLog.case_id == c.id, AuditLog.action.in_(
                ["CASE_UPDATED", "CASE_VERIFIED", "CASE_VERIFICATION_FAILED", "DISPOSITION_RECORDED", "CASE_ASSIGNED"])))).scalars().all())
            assert n_audited >= n_updates, f"{c.case_ref}: {n_updates} writes but {n_audited} audit records"
