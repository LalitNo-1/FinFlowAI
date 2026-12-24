"""Sign-up never grants access by itself: an administrator approves it and picks the role."""
from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import delete, func, select

from app.api.v1 import auth
from app.core.config import get_settings
from app.models import AuditLog, SignupRequest, User

PW = "a long test password"
BODY = {"email": "New.Person@bank.example", "full_name": "New Person", "password": PW}


async def _login(client: Any, password: str = PW, email: str = BODY["email"]) -> Any:
    return await client.post("/api/v1/auth/login", json={"email": email, "password": password})


async def test_signup_waits_for_approval_then_works(client: Any, admin: Any, sf: Any) -> None:
    r = await client.post("/api/v1/auth/signup", json={**BODY, "role": "ADMIN"})
    assert r.status_code == 202 and r.json() == {"status": "pending"}
    waiting = await _login(client)
    assert waiting.status_code == 401 and "waiting" in waiting.json()["error"]["message"]
    wrong = await _login(client, "not the password")
    assert wrong.json()["error"]["message"] == "Invalid email or password"

    [req] = (await client.get("/api/v1/auth/signups", headers=admin)).json()
    assert req["email"] == "new.person@bank.example" and "password" not in str(req)
    ok = await client.post(f"/api/v1/auth/signups/{req['id']}/approve", json={"role": "ANALYST"}, headers=admin)
    assert ok.status_code == 200 and ok.json()["role"] == "ANALYST"
    assert (await _login(client)).status_code == 200
    again = await client.post(f"/api/v1/auth/signups/{req['id']}/approve", json={"role": "ADMIN"}, headers=admin)
    assert again.status_code == 404
    async with sf() as db:
        actions = (await db.execute(select(AuditLog.action))).scalars().all()
    assert {"SIGNUP_REQUESTED", "USER_CREATED"} <= set(actions)


async def test_only_admins_handle_signups(client: Any, supervisor: Any, analyst: Any, auditor: Any) -> None:
    await client.post("/api/v1/auth/signup", json=BODY)
    for h in (supervisor, analyst, auditor):
        assert (await client.get("/api/v1/auth/signups", headers=h)).status_code == 403
    assert (await client.get("/api/v1/auth/signups")).status_code == 401


async def test_declined_signup_cannot_sign_in(client: Any, admin: Any) -> None:
    await client.post("/api/v1/auth/signup", json=BODY)
    [req] = (await client.get("/api/v1/auth/signups", headers=admin)).json()
    assert (await client.post(f"/api/v1/auth/signups/{req['id']}/decline", headers=admin)).status_code == 204
    assert (await _login(client)).json()["error"]["message"] == "Invalid email or password"


async def test_taken_email_is_not_revealed_and_nothing_is_overwritten(client: Any, sf: Any) -> None:
    existing = await client.post("/api/v1/auth/signup", json={**BODY, "email": "analyst@finflow.demo"})
    assert existing.json() == {"status": "pending"}
    await client.post("/api/v1/auth/signup", json=BODY)
    second = await client.post("/api/v1/auth/signup", json={**BODY, "password": "a stranger's password"})
    assert second.json() == {"status": "pending"}
    assert "waiting" in (await _login(client)).json()["error"]["message"]  # the first password still counts
    async with sf() as db:
        assert (await db.execute(select(func.count()).select_from(SignupRequest))).scalar_one() == 1


@pytest.mark.parametrize("change", [{"password": "short"}, {"password": "é" * 40}, {"full_name": " "}, {"full_name": "<b>x</b>"}, {"email": "nope"}])
async def test_bad_signups_are_refused(client: Any, change: dict[str, str]) -> None:
    assert (await client.post("/api/v1/auth/signup", json={**BODY, **change})).status_code == 422


async def test_pending_list_is_capped(client: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(auth, "MAX_PENDING_SIGNUPS", 1)
    await client.post("/api/v1/auth/signup", json=BODY)
    assert (await client.post("/api/v1/auth/signup", json={**BODY, "email": "b@bank.example"})).status_code == 429


async def test_signup_is_off_with_organisation_sign_in(client: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(get_settings(), "auth_mode", "entra")
    assert (await client.post("/api/v1/auth/signup", json=BODY)).status_code == 404


async def _remove_users(sf: Any) -> None:
    from app.models import Base

    async with sf() as db:
        for t in reversed(Base.metadata.sorted_tables):
            if t.name not in ("audit_logs", "connector_statuses"):
                await db.execute(delete(t))
        await db.commit()


async def test_first_local_account_is_the_administrator_and_only_the_first(client: Any, sf: Any) -> None:
    await _remove_users(sf)
    assert (await client.get("/api/v1/auth/config")).json()["first_account"] is True
    assert (await client.post("/api/v1/auth/signup", json=BODY)).json() == {"status": "active"}
    assert (await _login(client)).json()["user"]["role"] == "ADMIN"
    assert (await client.get("/api/v1/auth/config")).json()["first_account"] is False
    assert (await client.post("/api/v1/auth/signup", json={**BODY, "email": "b@bank.example"})).json() == {"status": "pending"}


async def test_first_account_is_never_automatic_in_a_deployment(client: Any, sf: Any, monkeypatch: Any) -> None:
    await _remove_users(sf)
    monkeypatch.setattr(get_settings(), "environment", "prod")
    assert (await client.post("/api/v1/auth/signup", json=BODY)).json() == {"status": "pending"}
    async with sf() as db:
        assert (await db.execute(select(func.count()).select_from(User))).scalar_one() == 0
