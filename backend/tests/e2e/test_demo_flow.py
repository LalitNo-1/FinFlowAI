"""End-to-end: the complete final-demonstration flow, driven only through the public API."""
from __future__ import annotations

import httpx

from tests.conftest import auth_headers

API = "/api/v1"


async def test_full_demo_lifecycle(client: httpx.AsyncClient) -> None:
    # 2. log in as demo analyst
    h = await auth_headers(client, "analyst@finflow.demo")
    me = (await client.get(f"{API}/auth/me", headers=h)).json()
    before = (await client.get(f"{API}/dashboard/overview", headers=h)).json()

    # 3-4. alert management → replay the $890 electronics scenario
    scen = (await client.get(f"{API}/alerts/scenarios", headers=h)).json()
    assert any(s["key"] == "electronics_890" for s in scen)
    replay = (await client.post(f"{API}/alerts/replay", json={"scenario": "electronics_890"}, headers=h)).json()
    assert replay["accepted"] == 4

    # 5. alert correlation observed: 3 correlated + 1 duplicate, all on one case
    alerts = (await client.get(f"{API}/alerts", params={"q": replay["account_token"]}, headers=h)).json()["items"]
    assert sorted(a["investigation_status"] for a in alerts) == ["CASED", "CASED", "CASED", "DUPLICATE"]
    assert len({a["case_id"] for a in alerts}) == 1
    assert any(a["amount"] == "890.00" for a in alerts)

    # 9-10. generated case → open investigation detail
    case = (await client.get(f"{API}/cases", params={"q": replay["account_token"]}, headers=h)).json()["items"][0]
    assert case["assigned_to_id"] == me["user"]["id"] and case["status"] == "AWAITING_APPROVAL"
    detail = (await client.get(f"{API}/cases/{case['id']}", headers=h)).json()

    # 6. five-agent workflow observed
    agents = {e["agent_name"] for e in detail["executions"]}
    assert {"Alert Correlator", "Evidence Collection Agent", "Risk Analyst Agent", "Case Orchestrator", "Safety & Verification Agent"} <= agents

    # 7. evidence (source-linked)
    ev = (await client.get(f"{API}/cases/{case['id']}/evidence", headers=h)).json()
    assert ev and all(e["source_system"] and e["source_record_id"] for e in ev)
    assert any(e["evidence_type"] == "DEVICE" and e["facts"]["is_trusted"] is False for e in ev)

    # 8. risk explanation — facts vs rules vs AI vs unknown, separated
    a = detail["analysis"]
    assert a["verified_facts"] and a["indicators"] and a["ai_summary"] and len(a["hypotheses"]) >= 2
    assert {"VELOCITY_BURST", "NEW_DEVICE"} <= {i["code"] for i in a["indicators"] if i["triggered"]}
    assert detail["merchants"][0]["mcc"] == "5732" and detail["devices"] and len(detail["transactions"]) == 3

    # 11-12. record disposition → verified
    res = (await client.post(f"{API}/cases/{case['id']}/disposition",
                             json={"disposition": "CONFIRMED_SUSPICIOUS", "note": "Customer did not authorise these purchases."},
                             headers=h)).json()
    assert res["pending_approval"] and res["status"] == "AWAITING_APPROVAL"
    res = (await client.post(f"{API}/cases/{case['id']}/disposition/approvals/{res['approval_id']}", json={"decision": "approve"},
                             headers=await auth_headers(client, "supervisor@finflow.demo"))).json()
    assert res["verified"] and res["status"] == "VERIFIED"

    # 13. audit trail
    assert (await client.get(f"{API}/cases/{case['id']}/audit", headers=h)).status_code == 403  # analysts lack VIEW_AUDIT
    auditor = await auth_headers(client, "auditor@finflow.demo")
    audit = [x["action"] for x in (await client.get(f"{API}/cases/{case['id']}/audit", headers=auditor)).json()]
    for expected in ("ALERT_RECEIVED", "ALERTS_CORRELATED", "ALERT_DUPLICATE_DETECTED", "EVIDENCE_COLLECTED", "POLICY_ALLOWED",
                     "CASE_CREATED", "CASE_ASSIGNED", "CASE_VERIFIED", "DISPOSITION_RECORDED", "CASE_UPDATE_VERIFIED"):
        assert expected in audit, expected

    # 14. dashboard metrics reflect the investigation
    after = (await client.get(f"{API}/dashboard/overview", headers=h)).json()
    assert after["total_alerts"] == before["total_alerts"] + 4
    assert after["verified_cases"] == before["verified_cases"] + 1
    assert after["duplicate_alerts"] == before["duplicate_alerts"] + 1
