"""Versioned risk policies: separate author and publisher, immutability, effect on scoring."""
from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from app.models import AuditLog
from app.policies.risk_policy import BUILT_IN_VERSION, RiskParameters
from tests.integration.helpers import cases_for, latest_analysis, replay

API = "/api/v1/policies"


def draft(note: str = "Raise velocity weight", refs: Any = None, **params: Any) -> dict[str, Any]:
    return {"parameters": {**RiskParameters().model_dump(mode="json"), **params}, "references": refs or [], "change_note": note}


async def test_author_cannot_publish_and_published_version_drives_scoring(client: Any, sf: Any, supervisor: dict, admin: dict, analyst: dict) -> None:
    assert (await client.get(f"{API}/active", headers=analyst)).json()["version"] == BUILT_IN_VERSION
    sc, _ = await replay(sf, "electronics_890")
    old = await latest_analysis(sf, (await cases_for(sf, sc.account_token))[0].id)
    assert old.rule_set_version == BUILT_IN_VERSION

    ref = {"title": "Internal fraud standard", "clause": "4.2", "url": "https://bank.example/standard", "applies_to": ["VELOCITY_BURST"]}
    d = (await client.post(API, json=draft(refs=[ref], velocity_min_count=10), headers=supervisor)).json()
    assert d["status"] == "DRAFT" and d["references"][0]["compliance_reviewed"] is False
    assert (await client.get(f"{API}/active", headers=analyst)).json()["version"] == BUILT_IN_VERSION  # a draft changes nothing
    assert (await client.post(f"{API}/{d['id']}/publish", headers=supervisor)).status_code == 403
    assert (await client.put(f"{API}/{d['id']}", json=draft(), headers=admin)).status_code == 403  # reviewer cannot edit then publish
    p = await client.post(f"{API}/{d['id']}/publish", headers=admin)
    assert p.status_code == 200 and p.json()["published_by"] == "Morgan Admin"

    sc, _ = await replay(sf, "electronics_890")
    new = await latest_analysis(sf, (await cases_for(sf, sc.account_token))[0].id)
    assert new.rule_set_version == d["version"] and new.risk_score == old.risk_score - 25
    assert (await client.put(f"{API}/{d['id']}", json=draft(), headers=supervisor)).status_code == 409  # published = frozen

    d2 = (await client.post(API, json=draft("Back to defaults"), headers=admin)).json()
    assert (await client.post(f"{API}/{d2['id']}/publish", headers=supervisor)).status_code == 200
    states = {v["version"]: v["status"] for v in (await client.get(API, headers=analyst)).json()}
    assert states == {d["version"]: "RETIRED", d2["version"]: "PUBLISHED", BUILT_IN_VERSION: "RETIRED"}
    async with sf() as s:
        actions = (await s.execute(select(AuditLog.action))).scalars().all()
    assert actions.count("POLICY_PUBLISHED") == 2 and "POLICY_PUBLISH_DENIED" in actions


@pytest.mark.parametrize("bad", [
    {"medium_from": 90}, {"weights": {"VELOCITY_BURST": 5}}, {"velocity_min_count": 1}, {"unknown": 1},
    {"high_risk_mccs": {"57": "x"}}, {"alert_threshold": 5}, {"allow_freeze_account": True}])
async def test_unsafe_parameters_refused(client: Any, supervisor: dict, bad: dict) -> None:
    assert (await client.post(API, json=draft(**bad), headers=supervisor)).status_code == 422


async def test_permissions_and_discard(client: Any, supervisor: dict, analyst: dict, auditor: dict) -> None:
    assert (await client.post(API, json=draft(), headers=analyst)).status_code == 403
    assert (await client.get(API, headers=auditor)).status_code == 200
    assert (await client.post(API, json=draft(refs=[{"title": "abc", "url": "http://x.example"}]), headers=supervisor)).status_code == 422
    d = (await client.post(API, json=draft(), headers=supervisor)).json()
    assert (await client.post(f"{API}/{d['id']}/discard", headers=supervisor)).json()["status"] == "DISCARDED"
    assert (await client.post(f"{API}/{d['id']}/publish", headers=supervisor)).status_code == 409
