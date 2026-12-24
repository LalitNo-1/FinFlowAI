#!/usr/bin/env python3
"""Live end-to-end smoke test against a running FinFlow AI stack (stdlib only).

Walks the primary demo flow over HTTP exactly as the UI does:
  login (analyst) -> replay the $890 scenario -> wait for the agent workflow -> inspect the case,
  evidence, risk analysis and agent executions -> confirm prohibited actions are blocked ->
  record a disposition -> verify read-back -> check the audit trail and dashboard.

Usage:
  python scripts/e2e_smoke.py                       # defaults to http://localhost:8080/api/v1 (via the frontend proxy)
  python scripts/e2e_smoke.py --base http://localhost:8010/api/v1
Exits non-zero on the first failed check. Uses synthetic demo accounts only.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

DEMO_PASSWORD = os.environ.get("FINFLOW_DEMO_PASSWORD", "FinFlow!Demo1")


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.token: str | None = None

    def call(self, method: str, path: str, body: Any = None, params: dict[str, Any] | None = None,
             headers: dict[str, str] | None = None, expect: int | tuple[int, ...] = (200, 201, 202)) -> Any:
        url = f"{self.base}{path}"
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                status, raw = res.status, res.read()
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        payload = json.loads(raw) if raw else None
        expected = (expect,) if isinstance(expect, int) else expect
        if status not in expected:
            raise AssertionError(f"{method} {path} -> {status} (expected {expected}): {payload}")
        return payload

    def login(self, email: str) -> None:
        self.token = None
        self.token = self.call("POST", "/auth/login", {"email": email, "password": DEMO_PASSWORD})["access_token"]


def check(cond: bool, label: str) -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("FINFLOW_API", "http://localhost:8080/api/v1"))
    ap.add_argument("--timeout", type=float, default=60.0, help="seconds to wait for the agent workflow")
    args = ap.parse_args()
    c = Client(args.base)

    print(f"FinFlow AI smoke test against {c.base}")
    health = c.call("GET", "/health")
    check(health["status"] == "ok" and "llm_provider" not in health, "health ok (minimal, unauthenticated)")

    c.login("analyst@finflow.demo")
    info = c.call("GET", "/system/info")
    check(bool(info.get("policy_version")), f"system info (llm={info['llm_provider']}, queue={info['queue_backend']})")
    me = c.call("GET", "/auth/me")
    check(me["user"]["role"] == "ANALYST", "analyst login")
    before = c.call("GET", "/dashboard/overview")

    print("\n1. Replay the $890 electronics scenario")
    rep = c.call("POST", "/alerts/replay", {"scenario": "electronics_890"})
    check(rep["accepted"] == 4 and rep["rejected"] == 0, f"4 events accepted for {rep['account_token']}")

    print("\n2. Wait for the five-agent workflow")
    deadline = time.monotonic() + args.timeout
    case: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        alerts = c.call("GET", "/alerts", params={"q": rep["account_token"], "page_size": 10})["items"]
        if alerts and all(a["investigation_status"] in ("CASED", "DUPLICATE", "FAILED") for a in alerts):
            cases = c.call("GET", "/cases", params={"q": rep["account_token"]})["items"]
            if cases and cases[0]["status"] == "AWAITING_APPROVAL":
                case = cases[0]
                break
        time.sleep(1)
    check(case is not None, "workflow finished and a case is awaiting analyst review")
    assert case is not None
    check(len(c.call("GET", "/cases", params={"q": rep["account_token"]})["items"]) == 1, "exactly one case (no duplicate investigation)")

    print("\n3. Inspect the investigation")
    detail = c.call("GET", f"/cases/{case['id']}")
    ra = detail["analysis"]
    check(ra is not None and ra["risk_level"] in ("HIGH", "CRITICAL"), f"risk {ra['risk_score']}/100 {ra['risk_level']} (deterministic rules)")
    triggered = {i["code"] for i in ra["indicators"] if i["triggered"]}
    check({"VELOCITY_BURST", "NEW_DEVICE"} <= triggered, f"velocity + new-device indicators triggered ({sorted(triggered)})")
    check(len(detail["alerts"]) == 4 and sum(a["correlation_status"] == "DUPLICATE" for a in detail["alerts"]) == 1,
          "4 alerts correlated, 1 flagged duplicate")
    evidence = c.call("GET", f"/cases/{case['id']}/evidence")
    check(bool(evidence) and all(e["source_system"] and e["source_record_id"] for e in evidence),
          f"{len(evidence)} evidence records, every one source-linked")
    check(detail["assignee_name"] is not None, f"assigned to {detail['assignee_name']}")
    agents = {e["agent_name"] for e in detail["executions"]}
    check(len(agents - {"LangGraph Supervisor"}) == 5, f"all five agents executed ({len(detail['executions'])} steps)")

    print("\n4. Safety: prohibited actions are blocked")
    for action in ("FREEZE_ACCOUNT", "PLACE_PAYMENT_HOLD", "TRANSFER_FUNDS"):
        r = c.call("POST", f"/cases/{case['id']}/actions", {"action_type": action, "reason": "smoke test"}, expect=403)
        check(True, f"{action} blocked ({r['error']['code']})")

    print("\n5. Analyst disposition + read-back verification")
    key = str(uuid.uuid4())
    op = c.call("POST", f"/cases/{case['id']}/disposition", {"disposition": "CONFIRMED_SUSPICIOUS", "note": "Smoke test review"},
                headers={"Idempotency-Key": key})
    check(op["pending_approval"] and op["status"] != "VERIFIED", "confirmed-suspicious decision waits for a second person")
    approve = f"/cases/{case['id']}/disposition/approvals/{op['approval_id']}"
    c.call("POST", approve, {"decision": "approve"}, expect=403)
    check(True, "the analyst cannot approve their own decision")
    supervisor = Client(args.base)
    supervisor.login("supervisor@finflow.demo")
    op = supervisor.call("POST", approve, {"decision": "approve"})
    check(op["verified"] and op["status"] == "VERIFIED", "approved by a supervisor, written and verified by read-back")
    again = c.call("POST", f"/cases/{case['id']}/disposition", {"disposition": "CONFIRMED_SUSPICIOUS", "note": "Smoke test review"},
                   headers={"Idempotency-Key": key})
    check(again["idempotent_replay"], "retry with same Idempotency-Key is a no-op")

    print("\n6. Audit trail and dashboard")
    c.call("GET", f"/cases/{case['id']}/audit", expect=403)
    check(True, "analyst cannot read the case audit trail (needs view_audit)")
    auditor = Client(args.base)
    auditor.login("auditor@finflow.demo")
    actions = {a["action"] for a in auditor.call("GET", f"/cases/{case['id']}/audit")}
    needed = {"ALERT_RECEIVED", "CASE_CREATED", "EVIDENCE_ATTACHED", "POLICY_BLOCKED", "DISPOSITION_RECORDED", "CASE_UPDATE_VERIFIED"}
    check(needed <= actions, f"case audit contains {sorted(needed)}")
    after = c.call("GET", "/dashboard/overview")
    check(after["total_alerts"] >= before["total_alerts"] + 4, "dashboard reflects the new alerts")
    check(after["verified_cases"] >= before["verified_cases"] + 1, "dashboard reflects the verified case")

    print(f"\nAll checks passed. Case {case['case_ref']} is VERIFIED.")


if __name__ == "__main__":
    main()
