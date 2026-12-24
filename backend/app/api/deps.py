"""FastAPI dependencies: DB session, authentication, RBAC (enforced server-side) and pagination."""

import uuid
from collections.abc import Callable
from typing import Annotated

import jwt
from fastapi import Depends, Header, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import FinFlowError
from app.core.security import Permission, decode_access_token, has_permission
from app.database.session import get_db
from app.models import User
from app.models.enums import ActorType, AuditResult
from app.services.audit import Actor, record_audit

bearer = HTTPBearer(auto_error=False)
DB = Annotated[AsyncSession, Depends(get_db)]


class Unauthorized(FinFlowError):
    status_code = 401
    code = "unauthorized"


class Forbidden(FinFlowError):
    status_code = 403
    code = "forbidden"


async def _reject(db: AsyncSession, request: Request, reason: str, subject: str | None = None) -> None:
    """Record a rejected credential. Missing credentials are not recorded (normal for probes and first loads);
    a token that fails verification or belongs to a disabled account is a security signal worth keeping."""
    await record_audit(db, actor=Actor(ActorType.USER, subject or "anonymous"), action="AUTHENTICATION_REJECTED",
                       entity_type="endpoint", entity_id=f"{request.method} {request.url.path}", result=AuditResult.REJECTED,
                       detail={"reason": reason, "client": request.client.host if request.client else None})
    await db.commit()


async def current_user(request: Request, db: DB, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
    if creds is None:
        raise Unauthorized("Authentication required")
    try:
        payload = decode_access_token(creds.credentials)
        user_id = uuid.UUID(payload["sub"])
    except jwt.ExpiredSignatureError as exc:
        await _reject(db, request, "expired_token")
        raise Unauthorized("Invalid or expired token") from exc
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        await _reject(db, request, "invalid_token")
        raise Unauthorized("Invalid or expired token") from exc
    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        await _reject(db, request, "inactive_or_unknown_user", subject=str(user_id))
        raise Unauthorized("User inactive or not found")
    return user


CurrentUser = Annotated[User, Depends(current_user)]


def require(permission: Permission) -> Callable[..., object]:
    async def checker(request: Request, user: CurrentUser, db: DB) -> User:
        if not has_permission(user.role, permission):
            await record_audit(db, actor=Actor.user(user), action="ACCESS_DENIED", entity_type="endpoint",
                               entity_id=f"{request.method} {request.url.path}", result=AuditResult.REJECTED,
                               detail={"required_permission": permission.value, "role": user.role})
            await db.commit()
            raise Forbidden(f"Role {user.role} lacks permission '{permission.value}'")
        return user

    return checker


class Pagination:
    def __init__(self, page: Annotated[int, Query(ge=1)] = 1, page_size: Annotated[int, Query(ge=1, le=200)] = 25) -> None:
        self.page = page
        self.page_size = page_size

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


PageParams = Annotated[Pagination, Depends()]
IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=128)]
