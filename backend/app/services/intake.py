"""Event intake: validate → dedupe → persist → dispatch. Invalid events are dead-lettered."""
from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, PermissionDenied, ValidationFailed
from app.core.logging import get_logger, redact
from app.database.base import utcnow
from app.models import ConnectorStatus, DeadLetter, RiskAlert, Transaction
from app.models.enums import ActorType, AlertInvestigationStatus, AuditResult, CorrelationStatus
from app.schemas.events import validate_event
from app.services.audit import Actor, record_audit
from app.services.dispatch import dispatch_alert

log = get_logger("finflow.intake")


class IngestResult(BaseModel):
    alert_id: uuid.UUID
    alert_ref: str
    event_id: uuid.UUID
    duplicate_event: bool = False
    queued: bool = False


def _alert_ref(event_id: uuid.UUID) -> str:
    return f"ALT-{event_id.hex[:10].upper()}"


async def _record_feed(session: AsyncSession, ok: bool, error: str | None = None) -> None:
    """Track Risk Feed intake on Connector Health. A rejected event counts as a feed failure (data quality),
    but the feed itself stays reachable, so its health status is not downgraded."""
    row = (await session.execute(select(ConnectorStatus).where(ConnectorStatus.connector_name == "risk_feed"))).scalar_one_or_none()
    if row is None:
        return
    row.last_checked_at = utcnow()
    if ok:
        row.success_count += 1
    else:
        row.failure_count += 1
        row.last_error = error


USER_SUBMITTABLE_SOURCES = frozenset({"scenario_replay"})


async def ingest_event(session: AsyncSession, raw: dict[str, Any], actor: Actor, *, dispatch: bool = True,
                       trusted_payload: bool = False, dead_letter_on_invalid: bool = True) -> IngestResult:
    """Validate, deduplicate and persist one event, then queue it for investigation.

    ``trusted_payload`` is set only when re-submitting a payload the platform stored itself (dead-letter replay);
    otherwise a person may not label an event as coming from a machine source such as the risk engine.
    """
    if (actor.actor_type == ActorType.USER and not trusted_payload and isinstance(raw, dict)
            and raw.get("source") not in USER_SUBMITTABLE_SOURCES):
        await record_audit(session, actor=actor, action="EVENT_SOURCE_REJECTED", entity_type="event",
                           entity_id=str(raw.get("event_id")) if raw.get("event_id") else None, result=AuditResult.REJECTED,
                           detail={"claimed_source": str(raw.get("source"))[:40]})
        await session.commit()
        raise PermissionDenied("Events submitted by a user must use source 'scenario_replay'; machine sources come from the integration.")
    result = validate_event(raw)
    if not result.valid or result.envelope is None:
        errors = redact(result.errors)  # error locations/inputs can echo raw card data back
        if not dead_letter_on_invalid:
            raise ValidationFailed("Event rejected: schema validation failed", details={"errors": errors})
        dl = DeadLetter(event_id=str(raw.get("event_id")) if isinstance(raw, dict) and raw.get("event_id") else None,
                        reason="SCHEMA_VALIDATION_FAILED", errors=errors, payload=redact(raw if isinstance(raw, dict) else {}))
        session.add(dl)
        await session.flush()
        await record_audit(session, actor=actor, action="EVENT_REJECTED", entity_type="event", entity_id=dl.event_id,
                           result=AuditResult.REJECTED, detail={"errors": errors[:10], "dead_letter_id": str(dl.id)})
        await _record_feed(session, False, f"event rejected: {len(result.errors)} schema error(s); dead-lettered")
        await session.commit()
        raise ValidationFailed("Event rejected: schema validation failed", details={"errors": errors, "dead_letter_id": str(dl.id)})

    env = result.envelope
    existing = (await session.execute(select(RiskAlert).where(RiskAlert.event_id == env.event_id))).scalar_one_or_none()
    if existing is not None:
        await record_audit(session, actor=actor, action="EVENT_DUPLICATE_IGNORED", entity_type="event", entity_id=env.event_id,
                           case_id=existing.case_id, correlation_id=env.correlation_id,
                           detail={"existing_alert": existing.alert_ref, "note": "event_id already processed (idempotent intake)"})
        await _record_feed(session, True)
        await session.commit()
        if dispatch and existing.investigation_status == AlertInvestigationStatus.QUEUED.value:
            # The first attempt stored the alert but may have failed to publish it (broker outage → client retried).
            # Re-dispatching is safe: the run lease and workflow idempotency make a second delivery a no-op.
            await dispatch_alert(str(existing.id))
        return IngestResult(alert_id=existing.id, alert_ref=existing.alert_ref, event_id=env.event_id, duplicate_event=True)

    txn = (await session.execute(select(Transaction).where(Transaction.transaction_ref == env.entity_id))).scalar_one_or_none()
    p = env.payload
    alert = RiskAlert(
        event_id=env.event_id, alert_ref=p.alert_ref or _alert_ref(env.event_id), source=env.source, event_type=env.event_type,
        schema_version=env.schema_version, transaction_id=txn.id if txn else None, transaction_ref=env.entity_id,
        account_token=p.account_token, rule_code=p.rule_code, rule_description=p.rule_description, severity=p.severity,
        risk_signals=p.risk_signals, occurred_at=env.occurred_at, correlation_id=env.correlation_id,
        correlation_status=CorrelationStatus.PENDING.value, investigation_status=AlertInvestigationStatus.QUEUED.value,
        # Replays are routed back to the analyst who ran them; alerts from machine sources are never self-assigned.
        submitted_by_id=(uuid.UUID(actor.actor_id)
                         if actor.actor_type == ActorType.USER and actor.actor_id and env.source in USER_SUBMITTABLE_SOURCES else None),
    )
    ref = alert.alert_ref
    session.add(alert)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        existing = (await session.execute(select(RiskAlert).where(RiskAlert.event_id == env.event_id))).scalar_one_or_none()
        if existing is not None:  # concurrent duplicate event_id
            return IngestResult(alert_id=existing.id, alert_ref=existing.alert_ref, event_id=env.event_id, duplicate_event=True)
        # Same alert_ref re-sent under a new event_id: a genuine conflict, not a duplicate of this event.
        await record_audit(session, actor=actor, action="EVENT_REJECTED", entity_type="event", entity_id=env.event_id,
                           correlation_id=env.correlation_id, result=AuditResult.REJECTED,
                           detail={"reason": "alert_ref already used by a different event", "alert_ref": ref})
        await session.commit()
        raise ConflictError(f"alert_ref {ref} is already used by a different event") from None
    await record_audit(session, actor=actor, action="ALERT_RECEIVED", entity_type="alert", entity_id=alert.id,
                       correlation_id=env.correlation_id,
                       new_state={"investigation_status": alert.investigation_status},
                       detail={"alert_ref": alert.alert_ref, "rule_code": p.rule_code, "transaction_ref": env.entity_id,
                               "schema_version": env.schema_version, "source": env.source})
    await _record_feed(session, True)
    await session.commit()
    queued = False
    if dispatch:
        await dispatch_alert(str(alert.id))
        queued = True
    return IngestResult(alert_id=alert.id, alert_ref=alert.alert_ref, event_id=env.event_id, queued=queued)
