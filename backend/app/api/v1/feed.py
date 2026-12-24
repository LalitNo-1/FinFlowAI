"""Raw transaction feed (machine credentials) and management of those credentials (administrators)."""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import DB, Unauthorized, _reject, bearer, require
from app.core.errors import ConflictError, NotFoundError
from app.core.security import Permission
from app.database.base import utcnow
from app.database.session import get_session_factory
from app.models import IntegrationClient, User
from app.schemas.api import ORM
from app.services import transaction_feed
from app.services.audit import Actor, record_audit

router = APIRouter(prefix="/feed", tags=["Transaction feed"])
TOKEN_PREFIX = "ffi_"
Admin = Annotated[User, Depends(require(Permission.MANAGE_INTEGRATIONS))]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()  # 256-bit random tokens: a fast hash is sufficient


async def feed_client(request: Request, db: DB, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> IntegrationClient:
    if creds is None:
        raise Unauthorized("Feed credential required")
    client = None
    if creds.credentials.startswith(TOKEN_PREFIX):
        client = (await db.execute(select(IntegrationClient).where(IntegrationClient.token_hash == _hash(creds.credentials)))).scalar_one_or_none()
    if client is None or not client.is_active:
        await _reject(db, request, "invalid_feed_credential" if client is None else "revoked_feed_credential",
                      subject=f"feed:{client.name}" if client else None)
        raise Unauthorized("Invalid feed credential")
    if client.last_used_at is None or client.last_used_at < utcnow() - timedelta(minutes=1):
        client.last_used_at = utcnow()
        await db.commit()
    return client


FeedClient = Annotated[IntegrationClient, Depends(feed_client)]


class FeedBatch(BaseModel):
    events: list[dict[str, Any]] = Field(min_length=1, max_length=transaction_feed.MAX_BATCH)
    backfill: bool = Field(default=False, description="Load past transactions as history only: nothing is evaluated and no alert is raised")


class FeedResponse(BaseModel):
    accepted: int
    duplicates: int
    rejected: int
    results: list[transaction_feed.FeedResult]


class ClientCreate(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,60}$")


class ClientOut(ORM):
    id: uuid.UUID
    name: str
    is_active: bool
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class ClientCreated(ClientOut):
    token: str = Field(description="Shown once. Store it in the sending system's secret store.")


@router.post("/transactions", response_model=FeedResponse, summary="Submit up to 100 raw transactions; each is judged on its own")
async def submit(body: FeedBatch, client: FeedClient) -> FeedResponse:
    results = await transaction_feed.ingest_batch(get_session_factory(), client, body.events, backfill=body.backfill)
    n = {k: sum(r.status == k for r in results) for k in ("accepted", "duplicate", "rejected")}
    return FeedResponse(accepted=n["accepted"], duplicates=n["duplicate"], rejected=n["rejected"], results=results)


@router.post("/transactions/{transaction_ref}/unauthorized-report", response_model=transaction_feed.FeedResult,
             summary="The customer says they did not authorise an earlier payment")
async def unauthorized_report(transaction_ref: Annotated[str, Path(pattern=r"^TXN-[A-Z0-9-]{4,32}$")], client: FeedClient) -> transaction_feed.FeedResult:
    return await transaction_feed.report_unauthorized(get_session_factory(), client, transaction_ref)


@router.get("/clients", response_model=list[ClientOut])
async def list_clients(db: DB, user: Admin) -> list[ClientOut]:
    rows = (await db.execute(select(IntegrationClient).order_by(IntegrationClient.created_at))).scalars().all()
    return [ClientOut.model_validate(r) for r in rows]


@router.post("/clients", response_model=ClientCreated, status_code=status.HTTP_201_CREATED, summary="Issue a feed credential (shown once)")
async def create_client(body: ClientCreate, db: DB, user: Admin) -> ClientCreated:
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    client = IntegrationClient(name=body.name, token_hash=_hash(token), created_by_id=user.id)
    db.add(client)
    try:
        await db.flush()
    except IntegrityError:
        raise ConflictError("a feed client with this name already exists") from None
    await record_audit(db, actor=Actor.user(user), action="FEED_CREDENTIAL_ISSUED", entity_type="integration_client", entity_id=client.id,
                       detail={"name": client.name})
    await db.commit()
    return ClientCreated(**ClientOut.model_validate(client).model_dump(), token=token)


@router.post("/clients/{client_id}/revoke", response_model=ClientOut)
async def revoke_client(client_id: uuid.UUID, db: DB, user: Admin) -> ClientOut:
    client = await db.get(IntegrationClient, client_id)
    if client is None:
        raise NotFoundError("feed client not found")
    if client.is_active:
        client.is_active, client.revoked_at = False, utcnow()
        await record_audit(db, actor=Actor.user(user), action="FEED_CREDENTIAL_REVOKED", entity_type="integration_client", entity_id=client.id,
                           detail={"name": client.name})
        await db.commit()
    return ClientOut.model_validate(client)
