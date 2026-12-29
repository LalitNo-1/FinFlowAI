from __future__ import annotations

import hmac
import secrets
import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Cookie, Depends, Query, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field, StringConstraints
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.api.deps import DB, CurrentUser, Unauthorized, require
from app.core import entra
from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError, TooManyRequests, ValidationFailed
from app.core.login_throttle import login_throttle
from app.core.security import (
    ROLE_PERMISSIONS,
    Permission,
    Role,
    create_access_token,
    has_permission,
    hash_password,
    password_problem,
    verify_password,
)
from app.models import SignupRequest, User
from app.models.enums import ActorType, AuditResult
from app.schemas.api import LoginRequest, MeResponse, TokenResponse, UserOut
from app.services.audit import Actor, record_audit

router = APIRouter(prefix="/auth", tags=["Authentication"])

# bcrypt hash of a random value: verifying against it when the email is unknown keeps the response time the same
# as for a real account, so timing does not reveal which emails exist.
_DUMMY_HASH = "$2b$10$CwTycUXWue0Thq9StjUM0uJ8.b8Ewa6Q6u0.9jPQJ8yCq2bU6Hk3S"


def _perms(role: str) -> list[str]:
    return sorted(p.value for p in ROLE_PERMISSIONS[Role(role)])


@router.post("/login", response_model=TokenResponse, summary="Sign in with email and password")
async def login(body: LoginRequest, db: DB) -> TokenResponse:
    if get_settings().auth_mode == "entra":
        raise Unauthorized("Password sign-in is disabled. Use your organisation account.")
    email = body.email.lower()
    wait = await login_throttle.retry_after(db, email)
    if wait:
        raise TooManyRequests("Too many failed sign-in attempts. Try again later.", details={"retry_after_seconds": wait})
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    pending = None if user else (await db.execute(select(SignupRequest).where(SignupRequest.email == email))).scalar_one_or_none()
    known = user or pending
    # Accounts that sign in only with Microsoft have no usable hash; they must answer as slowly as the rest.
    usable = known is not None and known.hashed_password.startswith("$2")
    password_ok = verify_password(body.password, known.hashed_password if usable else _DUMMY_HASH) and usable
    if pending is not None and password_ok:  # only the person who chose the password learns the account's state
        raise Unauthorized("Your account is waiting for an administrator to approve it.")
    if user is None or not user.is_active or not password_ok:
        await login_throttle.failure(db, email)
        await record_audit(db, actor=Actor(ActorType.USER, "anonymous"), action="LOGIN_FAILED", entity_type="user",
                           entity_id=body.email.lower(), result=AuditResult.REJECTED)
        await db.commit()
        raise Unauthorized("Invalid email or password")
    await login_throttle.success(db, email)
    return await _issue(db, user, "password")


MAX_PENDING_SIGNUPS = 100  # an anonymous caller cannot fill the table or the approval list


class SignupBody(BaseModel):
    email: EmailStr
    full_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100, pattern=r"^[^\x00-\x1f\x7f<>]+$")]
    password: str = Field(min_length=1, max_length=200)


class SignupOut(BaseModel):
    status: Literal["active", "pending"]


class SignupRequestOut(BaseModel):
    model_config = {"from_attributes": True}
    id: uuid.UUID
    email: str
    full_name: str
    created_at: datetime


class ApproveSignup(BaseModel):
    role: Role


async def _first_account(db: DB) -> bool:
    """On a developer's machine the first person to sign up runs the system. A deployment's first administrator
    is always created by an operator (app.manage_users), so a stranger can never claim it."""
    s = get_settings()
    if s.environment != "local" or s.profile != "local" or s.auth_mode != "local":
        return False
    return (await db.execute(select(func.count()).select_from(User))).scalar_one() == 0


@router.post("/signup", response_model=SignupOut, status_code=202, summary="Ask for an account (public); an administrator approves it")
async def signup(body: SignupBody, db: DB) -> SignupOut:
    if get_settings().auth_mode == "entra":
        raise NotFoundError("sign-up is not available; use your organisation account")
    if problem := password_problem(body.password):
        raise ValidationFailed(problem)
    email = body.email.lower()
    if db.bind.dialect.name == "postgresql":
        # One sign-up at a time: two people cannot both become the first administrator, and the cap holds.
        await db.execute(text("SELECT pg_advisory_xact_lock(7401202614)"))
    first = await _first_account(db)
    if not first and (await db.execute(select(func.count()).select_from(SignupRequest))).scalar_one() >= MAX_PENDING_SIGNUPS:
        raise TooManyRequests("Too many sign-ups are waiting for approval. Contact your administrator.")
    hashed = hash_password(body.password)
    if first:
        user = User(email=email, full_name=body.full_name, role=Role.ADMIN.value, hashed_password=hashed)
        db.add(user)
        await db.flush()
        await record_audit(db, actor=Actor.user(user), action="USER_CREATED", entity_type="user", entity_id=user.id,
                           new_state={"role": user.role}, detail={"method": "first_local_signup"})
        await db.commit()
        return SignupOut(status="active")
    taken = (await db.execute(select(User.id).where(User.email == email))).first() \
        or (await db.execute(select(SignupRequest.id).where(SignupRequest.email == email))).first()
    if not taken:
        # An existing request is never overwritten: otherwise a stranger could swap in their own password before approval.
        req = SignupRequest(email=email, full_name=body.full_name, hashed_password=hashed)
        db.add(req)
        await db.flush()
        await record_audit(db, actor=Actor(ActorType.USER, "anonymous"), action="SIGNUP_REQUESTED", entity_type="signup_request", entity_id=req.id)
    await db.commit()
    return SignupOut(status="pending")  # the same answer when the email is taken, so sign-up does not reveal who has an account


ManageUsers = Annotated[User, Depends(require(Permission.MANAGE_USERS))]


@router.get("/signups", response_model=list[SignupRequestOut], summary="Sign-ups waiting for approval")
async def signups(db: DB, _: ManageUsers) -> list[SignupRequestOut]:
    rows = (await db.execute(select(SignupRequest).order_by(SignupRequest.created_at))).scalars().all()
    return [SignupRequestOut.model_validate(r) for r in rows]


async def _pending(db: DB, request_id: uuid.UUID) -> SignupRequest:
    req = (await db.execute(select(SignupRequest).where(SignupRequest.id == request_id).with_for_update())).scalar_one_or_none()
    if req is None:
        raise NotFoundError("this sign-up was already handled")
    return req


@router.post("/signups/{request_id}/approve", response_model=UserOut, summary="Create the account with the chosen role")
async def approve_signup(request_id: uuid.UUID, body: ApproveSignup, db: DB, admin: ManageUsers) -> UserOut:
    req = await _pending(db, request_id)
    user = User(email=req.email, full_name=req.full_name, role=body.role.value, hashed_password=req.hashed_password)
    db.add(user)
    await db.delete(req)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError("An account with this email already exists. Decline this sign-up.") from exc
    await record_audit(db, actor=Actor.user(admin), action="USER_CREATED", entity_type="user", entity_id=user.id,
                       new_state={"role": user.role}, detail={"method": "signup_approved", "signup_request": str(request_id)})
    await db.commit()
    return UserOut.model_validate(user)


@router.post("/signups/{request_id}/decline", status_code=204, response_model=None, summary="Delete the sign-up without creating an account")
async def decline_signup(request_id: uuid.UUID, db: DB, admin: ManageUsers) -> None:
    await db.delete(await _pending(db, request_id))
    await record_audit(db, actor=Actor.user(admin), action="SIGNUP_DECLINED", entity_type="signup_request", entity_id=request_id)
    await db.commit()


async def _issue(db: DB, user: User, method: str) -> TokenResponse:
    token = create_access_token(str(user.id), user.role)
    await record_audit(db, actor=Actor.user(user), action="LOGIN", entity_type="user", entity_id=user.id, detail={"method": method})
    await db.commit()
    return TokenResponse(access_token=token, expires_in=get_settings().jwt_expires_minutes * 60,
                         user=UserOut.model_validate(user), permissions=_perms(user.role))


# ---------------------------------------------------------------- Microsoft Entra ID sign-in
SSO_COOKIE = "finflow_sso"
SSO_COOKIE_PATH = "/api/v1/auth/sso"
StateCookie = Annotated[str | None, Cookie(alias=SSO_COOKIE)]


class SsoExchangeRequest(BaseModel):
    code: str = Field(min_length=20, max_length=128)


def _require_entra() -> None:
    if get_settings().auth_mode == "local":
        raise NotFoundError("single sign-on is not enabled")


@router.get("/config", summary="Which sign-in method this deployment uses (public)")
async def auth_config(db: DB) -> dict[str, str | bool]:
    return {"mode": get_settings().auth_mode, "first_account": await _first_account(db)}


@router.get("/sso/start", summary="Begin Microsoft Entra ID sign-in", response_class=RedirectResponse, status_code=302)
async def sso_start(db: DB) -> RedirectResponse:
    _require_entra()
    url, state = await entra.start(db)
    resp = RedirectResponse(url, status_code=302)
    # Lax: the cookie must survive the top-level redirect back from Microsoft, but is not sent on cross-site requests.
    resp.set_cookie(SSO_COOKIE, state, max_age=entra.SIGN_IN_MINUTES * 60, path=SSO_COOKIE_PATH, httponly=True, samesite="lax",
                    secure=str(get_settings().entra_redirect_uri).startswith("https"))
    return resp


@router.get("/sso/callback", summary="Entra ID redirect target", response_class=RedirectResponse, status_code=302)
async def sso_callback(db: DB, cookie: StateCookie = None, state: Annotated[str | None, Query(max_length=128)] = None,
                       code: Annotated[str | None, Query(max_length=8000)] = None) -> RedirectResponse:
    _require_entra()
    reason = "failed"
    try:
        # The browser that finishes the sign-in must be the one that started it.
        if not state or not code or not cookie or not hmac.compare_digest(state.encode(), cookie.encode()):
            raise entra.SignInFailed("state mismatch or sign-in cancelled")
        attempt = await entra.consume(db, state)
        directory_id, object_id = await entra.exchange_code(code, attempt)
        user = await entra.linked_user(db, directory_id, object_id)
        if user is None:
            reason = "not_linked"
            raise entra.SignInFailed("no active FinFlow account is linked to this identity")
        # The access token never travels in a URL: the page swaps this short-lived single-use code for it.
        handoff = secrets.token_urlsafe(32)
        await entra.set_handoff(db, state, user, handoff)
        return RedirectResponse(f"/login#sso={handoff}", status_code=302)
    except entra.SignInFailed as exc:
        await db.rollback()
        await record_audit(db, actor=Actor(ActorType.USER, "anonymous"), action="LOGIN_FAILED", entity_type="user",
                           result=AuditResult.REJECTED, detail={"method": "entra", "reason": str(exc)[:200]})
        await db.commit()
        resp = RedirectResponse(f"/login#sso_error={reason}", status_code=302)
        resp.delete_cookie(SSO_COOKIE, path=SSO_COOKIE_PATH)
        return resp


@router.post("/sso/exchange", response_model=TokenResponse, summary="Swap the single-use sign-in code for a session token")
async def sso_exchange(body: SsoExchangeRequest, db: DB, response: Response, cookie: StateCookie = None) -> TokenResponse:
    _require_entra()
    user = await entra.redeem_handoff(db, cookie, body.code)
    if user is None:
        await record_audit(db, actor=Actor(ActorType.USER, "anonymous"), action="LOGIN_FAILED", entity_type="user",
                           result=AuditResult.REJECTED, detail={"method": "entra", "reason": "invalid or expired sign-in code"})
        await db.commit()
        raise Unauthorized("Sign-in expired. Start again.")
    response.delete_cookie(SSO_COOKIE, path=SSO_COOKIE_PATH)
    return await _issue(db, user, "entra")


@router.get("/me", response_model=MeResponse)
async def me(user: CurrentUser) -> MeResponse:
    return MeResponse(user=UserOut.model_validate(user), permissions=_perms(user.role))


@router.get("/users", response_model=list[UserOut], summary="List active users (for assignment)")
async def users(db: DB, user: CurrentUser) -> list[UserOut]:
    rows = (await db.execute(select(User).where(User.is_active.is_(True)).order_by(User.full_name))).scalars().all()
    out = [UserOut.model_validate(u) for u in rows]
    if not has_permission(user.role, Permission.ASSIGN_CASE):
        # Names and roles are enough for filters; contact details only for roles that assign work.
        out = [o.model_copy(update={"email": "" if o.id != user.id else o.email}) for o in out]
    return out
