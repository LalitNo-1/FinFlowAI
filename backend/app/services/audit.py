"""Append-only audit logging. Every write in the system goes through `record_audit`."""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger, redact
from app.models import AuditLog
from app.models.enums import ActorType, AuditResult

log = get_logger("finflow.audit")


class Actor:
    """Who performed an action: a human user, an agent, or the system."""

    def __init__(self, actor_type: ActorType, name: str, actor_id: str | None = None, role: str | None = None) -> None:
        self.actor_type = actor_type
        self.name = name
        self.actor_id = actor_id
        self.role = role

    @classmethod
    def agent(cls, name: str) -> Actor:
        return cls(ActorType.AGENT, name, actor_id=name)

    @classmethod
    def system(cls, name: str = "system") -> Actor:
        return cls(ActorType.SYSTEM, name, actor_id=name)

    @classmethod
    def user(cls, user: Any) -> Actor:
        return cls(ActorType.USER, user.full_name, actor_id=str(user.id), role=user.role)


async def record_audit(
    session: AsyncSession,
    *,
    actor: Actor,
    action: str,
    entity_type: str,
    entity_id: str | uuid.UUID | None = None,
    case_id: uuid.UUID | str | None = None,
    previous_state: dict[str, Any] | None = None,
    new_state: dict[str, Any] | None = None,
    result: AuditResult = AuditResult.SUCCESS,
    correlation_id: str | uuid.UUID | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditLog:
    entry = AuditLog(
        actor_type=actor.actor_type.value,
        actor_id=actor.actor_id,
        actor_name=actor.name,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id else None,
        case_id=uuid.UUID(str(case_id)) if case_id else None,
        previous_state=redact(previous_state) if previous_state else None,
        new_state=redact(new_state) if new_state else None,
        result=result.value,
        correlation_id=str(correlation_id) if correlation_id else None,
        detail=redact(detail) if detail else None,
    )
    session.add(entry)
    await session.flush()
    log.debug("audit", extra={"action": action, "entity": entity_type, "result": result.value, "actor": actor.name})
    return entry
