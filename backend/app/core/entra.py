"""Microsoft Entra ID sign-in: authorization code + PKCE + state + nonce, against one configured directory.

Trust rules:
  * Only ID tokens signed by the configured directory for this application are accepted.
  * A person is recognised by directory + object ID (which never change), not by email (which can).
  * An identity must have been linked to a FinFlow user beforehand (``python -m app.manage_users``). Roles come from
    that user record; nothing in the token can grant one.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import secrets
import uuid
from datetime import timedelta
from functools import lru_cache
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.base import utcnow
from app.models import IdentityLink, SsoSignIn, User

log = get_logger("finflow.entra")
SIGN_IN_MINUTES = 10
HANDOFF_SECONDS = 60
LOGIN_HOST = "https://login.microsoftonline.com"


class SignInFailed(Exception):
    """Reason is for the audit log only; the person sees a generic message."""


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def start(db: AsyncSession) -> tuple[str, str]:
    """Record a new sign-in attempt; returns (Microsoft URL, state for the browser cookie)."""
    s = get_settings()
    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    await db.execute(delete(SsoSignIn).where(SsoSignIn.expires_at < utcnow()))
    db.add(SsoSignIn(state_hash=_hash(state), nonce=nonce, code_verifier=verifier, expires_at=utcnow() + timedelta(minutes=SIGN_IN_MINUTES)))
    await db.commit()
    query = urlencode({"client_id": s.entra_client_id, "response_type": "code", "redirect_uri": s.entra_redirect_uri,
                       "response_mode": "query", "scope": "openid profile", "state": state, "nonce": nonce,
                       "code_challenge": challenge, "code_challenge_method": "S256"})
    return f"{LOGIN_HOST}/{s.entra_tenant_id}/oauth2/v2.0/authorize?{query}", state


async def consume(db: AsyncSession, state: str) -> SsoSignIn:
    """Claim the attempt for one callback. The conditional update makes a replayed or concurrent callback fail."""
    key = _hash(state)
    claimed = await db.execute(update(SsoSignIn).where(SsoSignIn.state_hash == key, SsoSignIn.callback_used.is_(False),
                                                       SsoSignIn.expires_at > utcnow()).values(callback_used=True))
    if claimed.rowcount != 1:  # type: ignore[attr-defined]
        raise SignInFailed("unknown, expired or already used sign-in attempt")
    await db.commit()
    return (await db.execute(select(SsoSignIn).where(SsoSignIn.state_hash == key))).scalar_one()


@lru_cache(maxsize=2)
def _jwks(tenant: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(f"{LOGIN_HOST}/{tenant}/discovery/v2.0/keys", timeout=10, cache_jwk_set=True, lifespan=300)


async def _signing_key(token: str) -> Any:
    client = _jwks(str(get_settings().entra_tenant_id))
    return (await asyncio.to_thread(client.get_signing_key_from_jwt, token)).key


async def _redeem_code(code: str, verifier: str) -> str:
    s = get_settings()
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        r = await client.post(f"{LOGIN_HOST}/{s.entra_tenant_id}/oauth2/v2.0/token", data={
            "client_id": s.entra_client_id, "client_secret": s.entra_client_secret, "grant_type": "authorization_code",
            "code": code, "redirect_uri": s.entra_redirect_uri, "code_verifier": verifier, "scope": "openid profile"})
        r.raise_for_status()
        return str(r.json()["id_token"])


async def exchange_code(code: str, attempt: SsoSignIn) -> tuple[str, str]:
    """Redeem the code and verify the ID token; returns (directory ID, object ID)."""
    s = get_settings()
    try:
        token = await _redeem_code(code, attempt.code_verifier)
        claims = jwt.decode(token, await _signing_key(token), algorithms=["RS256"], audience=s.entra_client_id,
                            issuer=f"{LOGIN_HOST}/{s.entra_tenant_id}/v2.0", leeway=30,
                            options={"require": ["exp", "iat", "iss", "aud", "nonce", "tid", "oid"]})
        directory_id, object_id = str(uuid.UUID(claims["tid"])), str(uuid.UUID(claims["oid"]))
        if directory_id != s.entra_tenant_id or not hmac.compare_digest(str(claims["nonce"]).encode(), attempt.nonce.encode()):
            raise ValueError("directory or nonce mismatch")
    except (httpx.HTTPError, jwt.PyJWTError, KeyError, ValueError, TypeError) as exc:
        # Type only: provider errors can echo the authorization code.
        log.warning("entra sign-in rejected", extra={"error": type(exc).__name__})
        raise SignInFailed(f"token exchange or validation failed ({type(exc).__name__})") from None
    return directory_id, object_id


async def linked_user(db: AsyncSession, directory_id: str, object_id: str) -> User | None:
    return (await db.execute(select(User).join(IdentityLink, IdentityLink.user_id == User.id).where(
        IdentityLink.directory_id == directory_id, IdentityLink.object_id == object_id, User.is_active.is_(True)))).scalar_one_or_none()


async def set_handoff(db: AsyncSession, state: str, user: User, handoff: str) -> None:
    await db.execute(update(SsoSignIn).where(SsoSignIn.state_hash == _hash(state)).values(
        handoff_hash=_hash(handoff), user_id=user.id, expires_at=utcnow() + timedelta(seconds=HANDOFF_SECONDS)))
    await db.commit()


async def redeem_handoff(db: AsyncSession, state: str | None, handoff: str) -> User | None:
    """Single use, one minute, and only from the browser holding the state cookie — so a link carrying someone
    else's code cannot sign a victim in to the wrong account."""
    if not state:
        return None
    match = (SsoSignIn.state_hash == _hash(state), SsoSignIn.handoff_hash == _hash(handoff), SsoSignIn.expires_at > utcnow())
    user_id = (await db.execute(select(SsoSignIn.user_id).where(*match))).scalar_one_or_none()
    if user_id is None:
        return None
    if (await db.execute(delete(SsoSignIn).where(*match))).rowcount != 1:  # type: ignore[attr-defined]
        return None  # another request redeemed it first
    user = await db.get(User, user_id)
    return user if user and user.is_active else None
