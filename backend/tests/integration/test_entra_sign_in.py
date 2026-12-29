"""Entra ID sign-in, with Microsoft's token endpoint and signing key replaced by a local RSA key.
Not covered here: a live Entra directory."""
from __future__ import annotations

import time
import uuid
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

from app.core import entra
from app.core.config import Settings, get_settings
from app.manage_users import parser, run
from app.models import AuditLog, User

from ..conftest import get_user

API = "/api/v1/auth"
TENANT, CLIENT, OID = (str(uuid.uuid4()) for _ in range(3))
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def entra_mode(monkeypatch: Any) -> dict[str, Any]:
    s = get_settings()
    for k, v in {"auth_mode": "entra", "entra_tenant_id": TENANT, "entra_client_id": CLIENT, "entra_client_secret": "test-only",
                 "entra_redirect_uri": "http://localhost/api/v1/auth/sso/callback"}.items():
        monkeypatch.setattr(s, k, v)
    ctl: dict[str, Any] = {"claims": {}, "key": KEY, "nonce": None}

    async def redeem(code: str, verifier: str) -> str:
        now = int(time.time())
        claims = {"iss": f"{entra.LOGIN_HOST}/{TENANT}/v2.0", "aud": CLIENT, "tid": TENANT, "oid": OID, "nonce": ctl["nonce"],
                  "iat": now, "exp": now + 300, **ctl["claims"]}
        return jwt.encode({k: v for k, v in claims.items() if v is not None}, ctl["key"], algorithm="RS256")

    async def key(token: str) -> Any:
        return KEY.public_key()

    monkeypatch.setattr(entra, "_redeem_code", redeem)
    monkeypatch.setattr(entra, "_signing_key", key)
    return ctl


async def link(sf: Any, email: str = "analyst@finflow.demo", oid: str = OID) -> None:
    async with sf() as s:
        await run(parser().parse_args(["link", "--email", email, "--object-id", oid]), s, TENANT)


async def begin(client: Any, ctl: dict[str, Any]) -> str:
    r = await client.get(f"{API}/sso/start")
    assert r.status_code == 302
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and "code_verifier" not in q
    ctl["nonce"] = q["nonce"][0]
    return q["state"][0]


async def finish(client: Any, state: str) -> str:
    r = await client.get(f"{API}/sso/callback", params={"state": state, "code": "c"})
    assert r.status_code == 302
    return urlsplit(r.headers["location"]).fragment


async def test_linked_person_signs_in_with_finflow_role(client: Any, sf: Any, entra_mode: dict) -> None:
    await link(sf)
    entra_mode["claims"] = {"roles": ["ADMIN"], "groups": ["admins"]}  # must be ignored
    frag = await finish(client, await begin(client, entra_mode))
    code = frag.removeprefix("sso=")
    r = await client.post(f"{API}/sso/exchange", json={"code": code})
    assert r.status_code == 200 and r.json()["user"]["role"] == "ANALYST"
    me = await client.get(f"{API}/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert me.status_code == 200
    assert (await client.post(f"{API}/sso/exchange", json={"code": code})).status_code == 401  # single use


async def test_unlinked_or_inactive_person_is_refused_and_audited(client: Any, sf: Any, entra_mode: dict) -> None:
    assert await finish(client, await begin(client, entra_mode)) == "sso_error=not_linked"
    await link(sf)
    async with sf() as s:
        await run(parser().parse_args(["deactivate", "--email", "analyst@finflow.demo"]), s, TENANT)
    assert await finish(client, await begin(client, entra_mode)) == "sso_error=not_linked"
    async with sf() as s:
        rows = (await s.execute(select(AuditLog).where(AuditLog.action == "LOGIN_FAILED"))).scalars().all()
    assert len(rows) == 2


@pytest.mark.parametrize("claims", [
    {"aud": str(uuid.uuid4())}, {"iss": "https://login.microsoftonline.com/other/v2.0"}, {"tid": str(uuid.uuid4())},
    {"nonce": "replayed"}, {"exp": int(time.time()) - 600}, {"oid": None}])
async def test_bad_token_claims_are_refused(client: Any, sf: Any, entra_mode: dict, claims: dict) -> None:
    await link(sf)
    state = await begin(client, entra_mode)
    entra_mode["claims"] = claims
    assert await finish(client, state) == "sso_error=failed"


async def test_wrong_signature_is_refused(client: Any, sf: Any, entra_mode: dict) -> None:
    await link(sf)
    entra_mode["key"] = OTHER_KEY
    assert await finish(client, await begin(client, entra_mode)) == "sso_error=failed"


async def test_state_is_bound_to_browser_and_single_use(client: Any, sf: Any, entra_mode: dict) -> None:
    await link(sf)
    state = await begin(client, entra_mode)
    good = await finish(client, state)
    assert good.startswith("sso=")
    assert await finish(client, state) == "sso_error=failed"  # replayed callback; this also clears the cookie
    # Another browser (no cookie) can use neither the callback nor a stolen hand-off code.
    client.cookies.clear()
    assert await finish(client, state) == "sso_error=failed"
    assert (await client.post(f"{API}/sso/exchange", json={"code": good.removeprefix("sso=")})).status_code == 401


async def test_passwords_refused_in_entra_mode_and_sso_hidden_in_local_mode(client: Any, sf: Any, monkeypatch: Any) -> None:
    assert (await client.get(f"{API}/config")).json() == {"mode": "local", "first_account": False}
    assert (await client.get(f"{API}/sso/start")).status_code == 404
    monkeypatch.setattr(get_settings(), "auth_mode", "entra")
    r = await client.post(f"{API}/login", json={"email": "admin@finflow.demo", "password": "FinFlow!Demo1"})
    assert r.status_code == 401


async def test_both_modes_together(client: Any, sf: Any, admin: Any, entra_mode: dict, monkeypatch: Any) -> None:
    monkeypatch.setattr(get_settings(), "auth_mode", "both")
    assert (await client.get(f"{API}/config")).json() == {"mode": "both", "first_account": False}
    # Any email: sign up, wait for approval, then sign in with the password.
    body = {"email": "someone@gmail.example", "full_name": "Some One", "password": "a long test password"}
    login = {"email": body["email"], "password": body["password"]}
    assert (await client.post(f"{API}/signup", json=body)).json() == {"status": "pending"}
    assert (await client.post(f"{API}/login", json=login)).status_code == 401
    [req] = (await client.get(f"{API}/signups", headers=admin)).json()
    assert (await client.post(f"{API}/signups/{req['id']}/approve", json={"role": "ANALYST"}, headers=admin)).status_code == 200
    assert (await client.post(f"{API}/login", json=login)).json()["user"]["role"] == "ANALYST"
    # Microsoft sign-in still works, and still only for linked people.
    assert await finish(client, await begin(client, entra_mode)) == "sso_error=not_linked"
    await link(sf)
    assert (await finish(client, await begin(client, entra_mode))).startswith("sso=")


async def test_microsoft_only_account_never_accepts_a_password(client: Any, sf: Any, entra_mode: dict, monkeypatch: Any) -> None:
    from app.api.v1 import auth

    monkeypatch.setattr(get_settings(), "auth_mode", "both")
    async with sf() as s:
        await run(parser().parse_args(["add", "--email", "ms@bank.example", "--name", "M", "--role", "ADMIN", "--object-id", OID]), s, TENANT)
    checked: list[str] = []
    monkeypatch.setattr(auth, "verify_password", lambda p, h: checked.append(h) or True)  # even if the check said yes
    for email in ("ms@bank.example", "nobody@bank.example"):
        r = await client.post(f"{API}/login", json={"email": email, "password": "!"})
        assert r.status_code == 401 and r.json()["error"]["message"] == "Invalid email or password"
    assert checked == [auth._DUMMY_HASH] * 2  # same work for both, so timing does not reveal the account
    # Signing up with that person's email neither adds a password nor reveals the account.
    r = await client.post(f"{API}/signup", json={"email": "ms@bank.example", "full_name": "Not Them", "password": "a stranger's password"})
    assert r.json() == {"status": "pending"}
    assert (await get_user(sf, "ms@bank.example")).hashed_password == "!"


async def test_operator_tool_creates_user_without_password(sf: Any) -> None:
    from app.core.security import verify_password

    async with sf() as s:
        await run(parser().parse_args(["add", "--email", "New@Bank.example", "--name", "N", "--role", "ANALYST", "--object-id", OID]), s, TENANT)
    u: User = await get_user(sf, "new@bank.example")
    assert not verify_password("!", u.hashed_password)
    async with sf() as s:
        with pytest.raises(SystemExit):  # one identity, one user
            await run(parser().parse_args(["link", "--email", "admin@finflow.demo", "--object-id", OID]), s, TENANT)


def test_incomplete_entra_configuration_refuses_to_start() -> None:
    ok = {"auth_mode": "entra", "entra_tenant_id": TENANT, "entra_client_id": CLIENT, "entra_client_secret": "x",
          "entra_redirect_uri": "https://c.example/api/v1/auth/sso/callback", "_env_file": None}
    Settings(**ok)
    Settings(**{**ok, "auth_mode": "both"})
    with pytest.raises(ValueError):
        Settings(**{**ok, "auth_mode": "both", "entra_client_secret": None})
    for bad in ({"entra_tenant_id": "common"}, {"entra_client_secret": None}, {"entra_redirect_uri": "http://c.example/api/v1/auth/sso/callback"},
                {"entra_redirect_uri": "https://c.example/elsewhere"}):
        with pytest.raises(ValueError):
            Settings(**{**ok, **bad})
    with pytest.raises(ValueError):
        Settings(dual_control_dispositions="CONFIRMED_SUSPICOUS", _env_file=None)
