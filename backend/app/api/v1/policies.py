"""Versioned risk policies: draft, publish by a second person, history."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from app.api.deps import DB, require
from app.core.errors import ConflictError, NotFoundError, PermissionDenied
from app.core.security import Permission
from app.database.base import utcnow
from app.models import RiskPolicyVersion, User
from app.models.enums import AuditResult
from app.policies.risk_policy import PUBLISHED, PolicyReference, RiskParameters, RiskPolicy, active_policy, from_row, stored
from app.services.audit import Actor, record_audit

router = APIRouter(prefix="/policies", tags=["Risk policy"])
Editor = Annotated[User, Depends(require(Permission.MANAGE_POLICY))]
CAN_VIEW = [Depends(require(Permission.VIEW_POLICY))]


class PolicyDraft(BaseModel):
    parameters: RiskParameters
    references: list[PolicyReference] = Field(default_factory=list, max_length=100)
    change_note: str = Field(min_length=5, max_length=2000)


class PolicyOut(RiskPolicy):
    id: uuid.UUID | None = None
    status: str
    change_note: str | None = None
    author_id: uuid.UUID | None = None
    author: str | None = None
    published_by: str | None = None
    published_at: datetime | None = None
    retired_at: datetime | None = None
    created_at: datetime | None = None


async def _out(db: DB, *where: Any) -> list[PolicyOut]:
    author, publisher = aliased(User), aliased(User)
    rows = (await db.execute(select(RiskPolicyVersion, author.full_name, publisher.full_name)
                             .join(author, author.id == RiskPolicyVersion.author_id)
                             .outerjoin(publisher, publisher.id == RiskPolicyVersion.published_by_id)
                             .where(*where).order_by(RiskPolicyVersion.created_at.desc()))).all()
    return [PolicyOut(**from_row(r).model_dump(), id=r.id, status=r.status, change_note=r.change_note, author_id=r.author_id, author=a,
                      published_by=p, published_at=r.published_at, retired_at=r.retired_at, created_at=r.created_at) for r, a, p in rows]


@router.get("", response_model=list[PolicyOut], dependencies=CAN_VIEW, summary="All versions, newest first, then the built-in defaults")
async def list_policies(db: DB) -> list[PolicyOut]:
    rows = await _out(db)
    in_use = not any(r.status == PUBLISHED for r in rows)
    return [*rows, PolicyOut(**RiskPolicy().model_dump(), status=PUBLISHED if in_use else "RETIRED", change_note="Built-in defaults")]


@router.get("/active", response_model=RiskPolicy, dependencies=CAN_VIEW, summary="The version new investigations use")
async def get_active(db: DB) -> RiskPolicy:
    return await active_policy(db)


async def _draft(db: DB, policy_id: uuid.UUID) -> RiskPolicyVersion:
    row = (await db.execute(select(RiskPolicyVersion).where(RiskPolicyVersion.id == policy_id).with_for_update())).scalar_one_or_none()
    if row is None:
        raise NotFoundError("policy version not found")
    if row.status != "DRAFT":
        raise ConflictError(f"this version is {row.status.lower()} and can no longer change; create a new draft")
    return row


@router.post("", response_model=PolicyOut, status_code=status.HTTP_201_CREATED, summary="Create a draft version")
async def create_draft(body: PolicyDraft, db: DB, user: Editor) -> PolicyOut:
    n = (await db.execute(select(func.count()).select_from(RiskPolicyVersion))).scalar_one() + 1
    row = RiskPolicyVersion(id=uuid.uuid4(), version=f"rules-{utcnow():%Y.%m.%d}-p{n}", status="DRAFT", change_note=body.change_note,
                            author_id=user.id, **stored(body.parameters, body.references))
    db.add(row)
    try:
        await db.flush()
    except IntegrityError:
        raise ConflictError("another draft was created at the same moment; try again") from None
    await record_audit(db, actor=Actor.user(user), action="POLICY_DRAFTED", entity_type="risk_policy", entity_id=row.version,
                       new_state=row.parameters, detail={"change_note": body.change_note})
    await db.commit()
    return (await _out(db, RiskPolicyVersion.id == row.id))[0]


@router.put("/{policy_id}", response_model=PolicyOut, summary="Edit your own draft")
async def edit_draft(policy_id: uuid.UUID, body: PolicyDraft, db: DB, user: Editor) -> PolicyOut:
    row = await _draft(db, policy_id)
    if row.author_id != user.id:
        # Otherwise a reviewer could change a draft and then publish their own change.
        raise PermissionDenied("Only the author can edit a draft.")
    previous = row.parameters
    data = stored(body.parameters, body.references)
    row.parameters, row.references, row.change_note = data["parameters"], data["references"], body.change_note
    await record_audit(db, actor=Actor.user(user), action="POLICY_DRAFT_EDITED", entity_type="risk_policy", entity_id=row.version,
                       previous_state=previous, new_state=row.parameters, detail={"change_note": body.change_note})
    await db.commit()
    return (await _out(db, RiskPolicyVersion.id == policy_id))[0]


@router.post("/{policy_id}/publish", response_model=PolicyOut, summary="Put a draft into use (not the author)")
async def publish(policy_id: uuid.UUID, db: DB, user: Editor) -> PolicyOut:
    row = await _draft(db, policy_id)
    if row.author_id == user.id:
        await record_audit(db, actor=Actor.user(user), action="POLICY_PUBLISH_DENIED", entity_type="risk_policy", entity_id=row.version,
                           result=AuditResult.REJECTED, detail={"reason": "author cannot publish their own version"})
        await db.commit()
        raise PermissionDenied("You wrote this version; a different person must publish it.")
    from_row(row)  # still valid under the current schema
    before = await active_policy(db)
    now = utcnow()
    await db.execute(update(RiskPolicyVersion).where(RiskPolicyVersion.status == PUBLISHED).values(status="RETIRED", retired_at=now))
    row.status, row.published_by_id, row.published_at = PUBLISHED, user.id, now
    try:
        await db.flush()
    except IntegrityError:
        raise ConflictError("another version was published at the same moment; review and try again") from None
    await record_audit(db, actor=Actor.user(user), action="POLICY_PUBLISHED", entity_type="risk_policy", entity_id=row.version,
                       previous_state={"version": before.version, **before.parameters.model_dump(mode="json")},
                       new_state={"version": row.version, **row.parameters})
    await db.commit()
    return (await _out(db, RiskPolicyVersion.id == policy_id))[0]


@router.post("/{policy_id}/discard", response_model=PolicyOut, summary="Drop a draft without publishing it")
async def discard(policy_id: uuid.UUID, db: DB, user: Editor) -> PolicyOut:
    row = await _draft(db, policy_id)
    row.status = "DISCARDED"
    await record_audit(db, actor=Actor.user(user), action="POLICY_DISCARDED", entity_type="risk_policy", entity_id=row.version)
    await db.commit()
    return (await _out(db, RiskPolicyVersion.id == policy_id))[0]
