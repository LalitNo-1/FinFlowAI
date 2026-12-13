from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import select

from app.api.deps import DB, CurrentUser, Unauthorized
from app.core.config import get_settings
from app.core.errors import TooManyRequests
from app.core.login_throttle import login_throttle
from app.core.security import ROLE_PERMISSIONS, Permission, Role, create_access_token, has_permission, verify_password
from app.models import User
from app.models.enums import ActorType, AuditResult
from app.schemas.api import LoginRequest, MeResponse, TokenResponse, UserOut
from app.services.audit import Actor, record_audit

router = APIRouter(prefix="/auth", tags=["Authentication"])

# bcrypt hash of a random value: verifying against it when the email is unknown keeps the response time the same
# as for a real account, so timing does not reveal which emails exist.
_DUMMY_HASH = "$2b$10$CwTycUXWue0Thq9StjUM0uJ8.b8Ewa6Q6u0.9jPQJ8yCq2bU6Hk3S"


def _perms(role: str) -> list[str]:
    return sorted(p.value for p in ROLE_PERMISSIONS[Role(role)])


@router.post("/login", response_model=TokenResponse, summary="Demo login (JWT)")
async def login(body: LoginRequest, db: DB) -> TokenResponse:
    email = body.email.lower()
    wait = login_throttle.retry_after(email)
    if wait:
        raise TooManyRequests("Too many failed sign-in attempts. Try again later.", details={"retry_after_seconds": wait})
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    password_ok = verify_password(body.password, user.hashed_password if user else _DUMMY_HASH)
    if user is None or not user.is_active or not password_ok:
        login_throttle.failure(email)
        await record_audit(db, actor=Actor(ActorType.USER, "anonymous"), action="LOGIN_FAILED", entity_type="user",
                           entity_id=body.email.lower(), result=AuditResult.REJECTED)
        await db.commit()
        raise Unauthorized("Invalid email or password")
    login_throttle.success(email)
    token = create_access_token(str(user.id), user.role)
    await record_audit(db, actor=Actor.user(user), action="LOGIN", entity_type="user", entity_id=user.id)
    await db.commit()
    return TokenResponse(access_token=token, expires_in=get_settings().jwt_expires_minutes * 60,
                         user=UserOut.model_validate(user), permissions=_perms(user.role))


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
