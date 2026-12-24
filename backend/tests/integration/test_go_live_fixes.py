"""Regressions for the go-live fixes: audit access, export rights, auditing gaps, read-only status, shared throttle,
durable idempotency receipts, approval dedupe, single retry layer and frozen evidence per analysis."""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import httpx
import jwt
import pytest
from sqlalchemy import func, select, update

from app.agents.base import AgentContext
from app.agents.case_orchestrator import CaseOrchestratorAgent
from app.connectors.case_management import CaseManagementAPI, backoff_delay
from app.core.config import get_settings
from app.core.errors import ConnectorError
from app.core.security import JWT_AUDIENCE, JWT_ISSUER
from app.database.base import utcnow
from app.models import Approval, AuditLog, CaseUpdateReceipt, ConnectorStatus, Evidence, InvestigationCase, LoginAttempt, RiskAnalysis
from app.models.enums import Disposition
from app.orchestration import graph as wf
from app.services import case_service
from app.services.audit import Actor
from tests.conftest import get_user, new_event
from tests.integration.helpers import cases_for, count
from tests.integration.helpers import replay as wf_replay
from tests.integration.test_api import API, case_for, replay


# ---------------------------------------------------------------- access
async def test_case_audit_requires_view_audit(client: httpx.AsyncClient, analyst: dict[str, str], auditor: dict[str, str]) -> None:
    data = await replay(client, analyst, "normal_activity")
    case = await case_for(client, analyst, data["account_token"])
    assert (await client.get(f"{API}/cases/{case['id']}/audit", headers=analyst)).status_code == 403
    assert (await client.get(f"{API}/cases/{case['id']}/audit", headers=auditor)).status_code == 200


async def test_auditor_cannot_export_and_exports_never_overwrite(client: httpx.AsyncClient, analyst: dict[str, str],
                                                                 auditor: dict[str, str], supervisor: dict[str, str]) -> None:
    data = await replay(client, analyst, "normal_activity")
    case = await case_for(client, analyst, data["account_token"])
    assert (await client.post(f"{API}/cases/{case['id']}/export", headers=auditor)).status_code == 403
    first = (await client.post(f"{API}/cases/{case['id']}/export", headers=supervisor)).json()
    second = (await client.post(f"{API}/cases/{case['id']}/export", headers=supervisor)).json()
    assert first["location"] != second["location"] and first["export_id"] != second["export_id"]


async def test_export_includes_every_analysis_version_with_its_evidence(sf: Any, monkeypatch: pytest.MonkeyPatch,
                                                                        client: httpx.AsyncClient, analyst: dict[str, str],
                                                                        supervisor: dict[str, str]) -> None:
    captured: dict[str, Any] = {}

    async def put_json(self: Any, key: str, packet: dict[str, Any]) -> None:
        captured["packet"] = packet

    from app.adapters import blob
    store = blob.get_blob_store()
    monkeypatch.setattr(type(store), "put_json", put_json)
    data = await replay(client, analyst, "electronics_890")
    case = await case_for(client, analyst, data["account_token"])
    assert (await client.post(f"{API}/cases/{case['id']}/investigate", headers=analyst)).status_code == 202
    assert (await client.post(f"{API}/cases/{case['id']}/export", headers=supervisor)).status_code == 200
    analyses = captured["packet"]["analyses"]
    assert [a["version"] for a in analyses] == list(range(1, len(analyses) + 1)) and len(analyses) >= 2
    assert all(a["evidence_snapshot"] and all(e["source_system"] for e in a["evidence_snapshot"]) for a in analyses)


# ---------------------------------------------------------------- evidence traceability
async def test_analysis_keeps_the_evidence_it_saw_after_evidence_changes(sf: Any) -> None:
    sc, _ = await wf_replay(sf, "electronics_890")
    [case] = await cases_for(sf, sc.account_token)
    async with sf() as s:
        versions = (await s.execute(select(RiskAnalysis).where(RiskAnalysis.case_id == case.id).order_by(RiskAnalysis.version))).scalars().all()
        first = versions[-1]
        assert first.evidence_snapshot
        frozen = {e["evidence_ref"]: e["facts"] for e in first.evidence_snapshot}
        # The latest analysis saw every evidence record; earlier versions saw only what existed at their time.
        assert len(frozen) == await count(sf, Evidence, Evidence.case_id == case.id)
        assert all(len(v.evidence_snapshot or []) <= len(frozen) for v in versions)
        # A later run refreshes evidence in place...
        await s.execute(update(Evidence).where(Evidence.case_id == case.id).values(facts={"refreshed": True}))
        await s.commit()
    async with sf() as s:
        again = await s.get(RiskAnalysis, first.id)
        assert again is not None
        # ...but the analysis still shows exactly what it was based on.
        assert {e["evidence_ref"]: e["facts"] for e in again.evidence_snapshot or []} == frozen


# ---------------------------------------------------------------- audit gaps
async def test_dead_letter_replay_is_audited(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str]) -> None:
    r = await client.post(f"{API}/alerts", json=new_event(event_type="account.freeze", source="scenario_replay"), headers=analyst)
    dl_id = r.json()["error"]["details"]["dead_letter_id"]
    await client.post(f"{API}/alerts/replay", json={"dead_letter_ids": [dl_id]}, headers=analyst)
    async with sf() as s:
        rows = (await s.execute(select(AuditLog).where(AuditLog.entity_type == "dead_letter").order_by(AuditLog.occurred_at))).scalars().all()
    assert [r.action for r in rows] == ["DEAD_LETTERS_REPLAY_REQUESTED", "DEAD_LETTERS_REPLAYED"]
    assert rows[0].actor_name == "Avery Analyst" or rows[0].actor_type == "USER"
    assert rows[1].detail["outcomes"] == [{"dead_letter_id": dl_id, "outcome": "REJECTED_AGAIN"}]


async def test_rejected_tokens_are_audited_but_missing_ones_are_not(client: httpx.AsyncClient, sf: Any) -> None:
    s = get_settings()
    expired = jwt.encode({"sub": str(uuid.uuid4()), "role": "ANALYST", "iss": JWT_ISSUER, "aud": JWT_AUDIENCE,
                          "iat": utcnow() - timedelta(hours=2), "exp": utcnow() - timedelta(minutes=5)}, s.jwt_secret, algorithm="HS256")
    assert (await client.get(f"{API}/cases")).status_code == 401
    assert (await client.get(f"{API}/cases", headers={"Authorization": "Bearer not-a-token"})).status_code == 401
    assert (await client.get(f"{API}/cases", headers={"Authorization": f"Bearer {expired}"})).status_code == 401
    async with sf() as db:
        rows = (await db.execute(select(AuditLog).where(AuditLog.action == "AUTHENTICATION_REJECTED"))).scalars().all()
    assert sorted(r.detail["reason"] for r in rows) == ["expired_token", "invalid_token"]
    assert all("not-a-token" not in str(r.detail) for r in rows)  # the token itself is never stored


# ---------------------------------------------------------------- read-only status
async def test_connector_status_get_writes_nothing(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str]) -> None:
    async with sf() as s:
        before = {r.connector_name: (r.last_checked_at, r.status, r.latency_ms) for r in (await s.execute(select(ConnectorStatus))).scalars()}
    r = await client.get(f"{API}/connectors/status", headers=analyst)
    assert r.status_code == 200 and {c["connector_name"] for c in r.json()} >= {"postgresql", "llm_provider"}
    async with sf() as s:
        after = {r.connector_name: (r.last_checked_at, r.status, r.latency_ms) for r in (await s.execute(select(ConnectorStatus))).scalars()}
    assert after == before


# ---------------------------------------------------------------- shared login throttle
async def test_login_lockout_is_stored_in_the_database(client: httpx.AsyncClient, sf: Any) -> None:
    for _ in range(5):
        await client.post(f"{API}/auth/login", json={"email": "analyst@finflow.demo", "password": "wrong-password-1"})
    async with sf() as s:
        row = (await s.execute(select(LoginAttempt))).scalar_one()
    assert row.locked_until is not None and "analyst" not in row.key_hash  # hashed, not the email
    r = await client.post(f"{API}/auth/login", json={"email": "analyst@finflow.demo", "password": "FinFlow!Demo1"})
    assert r.status_code == 429


# ---------------------------------------------------------------- idempotency
async def test_update_receipts_are_never_pruned(sf: Any) -> None:
    sc, _ = await wf_replay(sf, "normal_activity")
    [case] = await cases_for(sf, sc.account_token)
    api = CaseManagementAPI(sf, actor=Actor.system("t"))
    snap = await api.get_case(case.id)
    for i in range(60):  # more than the 50 keys kept on the case row
        snap_v = (await api.get_case(case.id)).version
        await api.update_case(case.id, {"summary": f"s{i}"}, update_key=f"bulk:{i}", expected_version=snap_v)
    # The very first key fell out of the capped JSON list but is still recognised: a late retry is a no-op.
    async with sf() as s:
        row = await s.get(InvestigationCase, case.id)
        assert row is not None and "bulk:0" not in row.action_receipt["applied_update_keys"]
    version = (await api.get_case(case.id)).version
    receipt = await api.update_case(case.id, {"summary": "late retry"}, update_key="bulk:0")
    assert receipt.created is False and (await api.get_case(case.id)).version == version
    assert await count(sf, CaseUpdateReceipt, CaseUpdateReceipt.case_id == case.id) >= 61 + len(snap.applied_update_keys) - 1


async def test_escalation_key_survives_pruning(sf: Any) -> None:
    sc, _ = await wf_replay(sf, "normal_activity")
    [case] = await cases_for(sf, sc.account_token)
    orch = CaseOrchestratorAgent(AgentContext(session_factory=sf, run_id="run-x"))
    await orch.escalate(case.id, "first", correlation_id=None, key="escalate:run-x:n")
    async with sf() as s:
        await s.execute(update(InvestigationCase).where(InvestigationCase.id == case.id).values(action_receipt={"applied_update_keys": []}))
        await s.commit()
    v = (await CaseManagementAPI(sf).get_case(case.id)).version
    await orch.escalate(case.id, "replayed", correlation_id=None, key="escalate:run-x:n")
    assert (await CaseManagementAPI(sf).get_case(case.id)).version == v


async def test_retried_disposition_records_one_policy_decision(client: httpx.AsyncClient, sf: Any, analyst: dict[str, str]) -> None:
    data = await replay(client, analyst, "normal_activity")
    case = await case_for(client, analyst, data["account_token"])
    user = await get_user(sf, "analyst@finflow.demo")
    cid = uuid.UUID(case["id"])
    # Crash between the two writes: the case is left EXECUTING with the first key applied; the client retries.
    real = case_service._update_verified
    calls = {"n": 0}

    async def crash_second(api: Any, case_id: Any, changes: Any, key: str, *a: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise ConnectorError("case_management_api.update_case: connection reset")
        return await real(api, case_id, changes, key, *a)

    case_service._update_verified = crash_second  # type: ignore[assignment]
    try:
        with pytest.raises(ConnectorError):
            await case_service.record_disposition(sf, user, cid, Disposition.FALSE_POSITIVE, "n", "idem-1")
    finally:
        case_service._update_verified = real  # type: ignore[assignment]
    res = await case_service.record_disposition(sf, user, cid, Disposition.FALSE_POSITIVE, "n", "idem-1")
    assert res.verified
    async with sf() as s:
        n = (await s.execute(select(func.count()).select_from(Approval).where(Approval.case_id == cid,
                                                                              Approval.action_type == "RECORD_DISPOSITION"))).scalar_one()
    assert n == 1


# ---------------------------------------------------------------- retries
def test_backoff_is_jittered_and_capped() -> None:
    delays = [backoff_delay(0.5, a) for a in range(1, 12) for _ in range(20)]
    assert all(0 <= d <= 10.0 for d in delays)
    assert len({round(d, 6) for d in delays}) > 50  # jittered, not lockstep


async def test_write_node_is_not_retried_on_top_of_write_retries(sf: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    async def failing_create(self: Any, cmd: Any) -> Any:
        calls["n"] += 1
        raise ConnectorError("case_management_api.create_case: service unavailable")

    monkeypatch.setattr(CaseManagementAPI, "create_case", failing_create)
    await wf_replay(sf, "normal_activity")
    # One node attempt x max_write_retries, not (NODE_RETRIES + 1) x max_write_retries.
    assert calls["n"] == get_settings().max_write_retries
    assert "create_or_update_case" in wf.WRITE_NODES
