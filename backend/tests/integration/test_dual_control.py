"""Two-person approval of confirmed-suspicious decisions."""
from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from app.core.config import get_settings
from app.database.base import utcnow
from app.models import Approval, InvestigationCase, User
from app.policies.gateway import PolicyGateway
from app.services.case_service import DISPOSITION_APPROVAL
from tests.integration.test_api import API, case_for, replay


@pytest.fixture
async def case(client: Any, analyst: dict) -> dict:
    data = await replay(client, analyst, "normal_activity")
    return await case_for(client, analyst, data["account_token"])


async def propose(client: Any, case: dict, headers: dict, note: str | None = "not theirs", key: str | None = None) -> Any:
    h = {**headers, **({"Idempotency-Key": key} if key else {})}
    return await client.post(f"{API}/cases/{case['id']}/disposition", json={"disposition": "CONFIRMED_SUSPICIOUS", "note": note}, headers=h)


async def decide(client: Any, case: dict, approval_id: str, headers: dict, decision: str = "approve") -> Any:
    return await client.post(f"{API}/cases/{case['id']}/disposition/approvals/{approval_id}", json={"decision": decision}, headers=headers)


async def detail(client: Any, case: dict, headers: dict) -> dict:
    return (await client.get(f"{API}/cases/{case['id']}", headers=headers)).json()


async def test_nothing_changes_until_a_second_person_approves(client: Any, case: dict, analyst: dict, supervisor: dict, auditor: dict) -> None:
    r = (await propose(client, case, analyst)).json()
    d = await detail(client, case, supervisor)
    assert r["pending_approval"] and d["status"] == "AWAITING_APPROVAL" and d["disposition"] is None
    assert d["pending_disposition"]["approval_id"] == r["approval_id"] and d["pending_approval"]
    waiting = (await client.get(f"{API}/cases", params={"pending_approval": True}, headers=supervisor)).json()
    assert [c["id"] for c in waiting["items"]] == [case["id"]]

    assert (await decide(client, case, r["approval_id"], analyst)).status_code == 403  # own decision
    ok = await decide(client, case, r["approval_id"], supervisor)
    assert ok.status_code == 200 and ok.json()["verified"] and ok.json()["status"] == "VERIFIED"
    d = await detail(client, case, supervisor)
    assert (d["disposition_by_name"], d["disposition_approved_by_name"]) == ("Avery Analyst", "Riley Supervisor")
    assert d["pending_disposition"] is None and d["disposition_note"] == "not theirs"
    actions = [a["action"] for a in (await client.get(f"{API}/cases/{case['id']}/audit", headers=auditor)).json()]
    assert {"DISPOSITION_PROPOSED", "DISPOSITION_APPROVED", "DISPOSITION_RECORDED"} <= set(actions)
    again = await decide(client, case, r["approval_id"], supervisor)
    assert again.json()["idempotent_replay"]


async def test_supervisor_and_admin_cannot_approve_themselves_and_peers_cannot_approve(client: Any, sf: Any, case: dict, analyst: dict,
                                                                                       supervisor: dict) -> None:
    from tests.conftest import auth_headers

    r = (await propose(client, case, supervisor)).json()
    assert (await decide(client, case, r["approval_id"], supervisor)).status_code == 403
    peer = await auth_headers(client, "analyst2@finflow.demo")
    assert (await decide(client, case, r["approval_id"], peer)).status_code == 403
    async with sf() as s:
        assert (await s.get(Approval, uuid.UUID(r["approval_id"]))).status == "PENDING"


async def test_reject_and_withdraw(client: Any, case: dict, analyst: dict, supervisor: dict) -> None:
    a = (await propose(client, case, analyst)).json()["approval_id"]
    assert (await decide(client, case, a, supervisor, "reject")).status_code == 200
    assert (await decide(client, case, a, supervisor)).status_code == 409
    b = (await propose(client, case, analyst)).json()["approval_id"]  # may propose again after a rejection
    assert b != a
    assert (await decide(client, case, b, analyst, "reject")).status_code == 200  # own proposal: withdraw
    assert (await detail(client, case, analyst))["disposition"] is None


async def test_approval_is_void_when_the_case_changed(client: Any, sf: Any, case: dict, analyst: dict, supervisor: dict) -> None:
    a = (await propose(client, case, analyst)).json()["approval_id"]
    r = await client.post(f"{API}/cases/{case['id']}/investigate", headers=analyst)
    assert r.status_code == 202
    r = await decide(client, case, a, supervisor)
    assert r.status_code == 409 and "changed" in r.json()["error"]["message"]
    async with sf() as s:
        assert (await s.get(Approval, uuid.UUID(a))).status == "EXPIRED"
    assert (await propose(client, case, analyst)).json()["pending_approval"]


async def test_approval_expires_and_inactive_proposer_voids_it(client: Any, sf: Any, case: dict, analyst: dict, supervisor: dict) -> None:
    a = (await propose(client, case, analyst)).json()["approval_id"]
    async with sf() as s:
        await s.execute(update(Approval).where(Approval.id == uuid.UUID(a)).values(expires_at=utcnow() - timedelta(minutes=1)))
        await s.commit()
    assert (await detail(client, case, analyst))["pending_disposition"] is None
    assert (await decide(client, case, a, supervisor)).status_code == 409
    b = (await propose(client, case, analyst)).json()["approval_id"]
    async with sf() as s:
        await s.execute(update(User).where(User.email == "analyst@finflow.demo").values(is_active=False))
        await s.commit()
    assert (await decide(client, case, b, supervisor)).status_code == 409


async def test_retries_do_not_create_second_proposals(client: Any, sf: Any, case: dict, analyst: dict, supervisor: dict) -> None:
    r = [(await propose(client, case, analyst, key="k1")).json() for _ in range(2)]
    assert r[0]["approval_id"] == r[1]["approval_id"] and r[1]["idempotent_replay"]
    assert (await propose(client, case, supervisor, note="other")).status_code == 409
    await decide(client, case, r[0]["approval_id"], supervisor)
    late = (await propose(client, case, analyst, key="k1")).json()
    assert late["idempotent_replay"] and not late["pending_approval"]
    async with sf() as s:
        assert len((await s.execute(select(Approval).where(Approval.action_type == DISPOSITION_APPROVAL))).scalars().all()) == 1


async def test_other_decision_supersedes_open_proposal(client: Any, sf: Any, case: dict, analyst: dict, supervisor: dict) -> None:
    a = (await propose(client, case, analyst)).json()["approval_id"]
    r = await client.post(f"{API}/cases/{case['id']}/disposition", json={"disposition": "FALSE_POSITIVE"}, headers=supervisor)
    assert r.json()["status"] == "VERIFIED"
    assert (await decide(client, case, a, supervisor)).status_code == 409
    assert (await detail(client, case, analyst))["disposition"] == "FALSE_POSITIVE"


async def test_interrupted_approval_is_completed_by_the_same_approver(client: Any, sf: Any, case: dict, analyst: dict, supervisor: dict,
                                                                      monkeypatch: Any) -> None:
    from app.services import case_service

    a = (await propose(client, case, analyst)).json()["approval_id"]
    real = case_service._apply_disposition

    async def crash(*_: Any) -> Any:
        raise case_service.ConflictError("simulated crash after the approval was saved")

    monkeypatch.setattr(case_service, "_apply_disposition", crash)
    assert (await decide(client, case, a, supervisor)).status_code == 409
    monkeypatch.setattr(case_service, "_apply_disposition", real)
    r = await decide(client, case, a, supervisor)
    assert r.status_code == 200 and r.json()["status"] == "VERIFIED"


async def test_concurrent_approvals_apply_once(client: Any, sf: Any, case: dict, analyst: dict, supervisor: dict, admin: dict) -> None:
    a = (await propose(client, case, analyst)).json()["approval_id"]
    rs = await asyncio.gather(decide(client, case, a, supervisor), decide(client, case, a, admin))
    assert sorted(r.status_code for r in rs) == [200, 409]
    async with sf() as s:
        c = await s.get(InvestigationCase, uuid.UUID(case["id"]))
        assert [h["status"] for h in c.status_history].count("VERIFIED") == 1


async def test_configurable(client: Any, case: dict, analyst: dict, monkeypatch: Any) -> None:
    monkeypatch.setattr(get_settings(), "dual_control_dispositions", [])
    assert (await propose(client, case, analyst)).json()["status"] == "VERIFIED"


def test_agents_can_never_approve() -> None:
    from app.models.enums import ActorType

    d = PolicyGateway("p").evaluate("APPROVE_DISPOSITION", actor_type=ActorType.AGENT, actor="x")
    assert not d.allowed and d.requires_human
