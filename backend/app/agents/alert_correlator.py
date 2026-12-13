"""Agent 1 — Alert Correlator.

Validates alert events, detects duplicates and groups related alerts deterministically by
correlation key (tokenized account) and a configurable time window. Produces a stable
idempotency key and a deterministic correlation ID (UUIDv5 of that key) so retries and replays
can never create a second investigation for the same group. No LLM is involved.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import and_, or_, select

from app.agents.base import AgentContext
from app.models import InvestigationCase, RiskAlert
from app.models.enums import AlertInvestigationStatus, CaseStatus, CorrelationStatus
from app.schemas.events import SUPPORTED_SCHEMA_VERSIONS, TOKEN_RE
from app.services import controls

CORRELATION_NAMESPACE = uuid.UUID("6f0b1c7e-3b1d-4f53-9a1e-5d0a2f1c9e01")
CORRELATION_KEY_PREFIX = "acct"


class ValidationOutput(BaseModel):
    valid: bool
    paused: bool = False
    errors: list[str] = Field(default_factory=list)
    alert_ids: list[str] = Field(default_factory=list)
    account_token: str | None = None
    case_id: str | None = None


class CorrelationOutput(BaseModel):
    outcome: str  # NEW_GROUP | EXISTING_CASE | DUPLICATE | ALREADY_COVERED
    mode: str | None = None  # create | update
    correlation_key: str
    correlation_id: str
    idempotency_key: str
    alert_ids: list[str]
    duplicate_of: str | None = None
    case_id: str | None = None
    window_start: datetime | None = None
    window_end: datetime | None = None


def correlation_key_for(account_token: str) -> str:
    return f"{CORRELATION_KEY_PREFIX}:{account_token}"


def idempotency_key_for(account_token: str, anchor_event_id: uuid.UUID | str) -> str:
    return f"case:v1:{account_token}:{anchor_event_id}"


def correlation_id_for(idempotency_key: str) -> uuid.UUID:
    return uuid.uuid5(CORRELATION_NAMESPACE, idempotency_key)


class AlertCorrelatorAgent:
    def __init__(self, ctx: AgentContext) -> None:
        self.ctx = ctx

    @property
    def window(self) -> timedelta:
        return timedelta(minutes=self.ctx.settings.correlation_window_minutes)

    async def validate(self, *, alert_id: str | None, case_id: str | None) -> ValidationOutput:
        async with self.ctx.session_factory() as s:
            if await controls.get_control(s, controls.KILL_SWITCH):
                return ValidationOutput(valid=False, paused=True, errors=["Investigation kill switch is engaged"])
            if case_id:
                case = await s.get(InvestigationCase, uuid.UUID(case_id))
                if case is None:
                    return ValidationOutput(valid=False, errors=[f"case {case_id} not found"])
                ids = (await s.execute(select(RiskAlert.id).where(RiskAlert.case_id == case.id))).scalars().all()
                if not ids:
                    return ValidationOutput(valid=False, errors=["case has no associated alerts"], case_id=case_id)
                return ValidationOutput(valid=True, alert_ids=[str(i) for i in ids], account_token=case.account_token, case_id=case_id)
            if not alert_id:
                return ValidationOutput(valid=False, errors=["no alert or case supplied"])
            alert = await s.get(RiskAlert, uuid.UUID(alert_id))
            if alert is None:
                return ValidationOutput(valid=False, errors=[f"alert {alert_id} not found"])
            errors: list[str] = []
            if alert.schema_version not in SUPPORTED_SCHEMA_VERSIONS:
                errors.append(f"unsupported schema_version {alert.schema_version}")
            if not TOKEN_RE.match(alert.account_token):
                errors.append("account identifier is not tokenized")
            if not alert.event_id:
                errors.append("missing event_id")
            return ValidationOutput(valid=not errors, errors=errors, alert_ids=[alert_id], account_token=alert.account_token)

    async def correlate(self, *, alert_id: str | None, case_id: str | None) -> CorrelationOutput:
        async with self.ctx.session_factory() as s:
            if case_id:  # manual re-investigation of an existing case
                case = await s.get(InvestigationCase, uuid.UUID(case_id))
                assert case is not None
                ids = (await s.execute(select(RiskAlert.id).where(RiskAlert.case_id == case.id))).scalars().all()
                return CorrelationOutput(
                    outcome="EXISTING_CASE", mode="update", correlation_key=case.correlation_key,
                    correlation_id=str(case.correlation_id), idempotency_key=case.idempotency_key,
                    alert_ids=[str(i) for i in ids], case_id=str(case.id), window_start=case.window_start, window_end=case.window_end,
                )

            alert = await s.get(RiskAlert, uuid.UUID(alert_id))  # type: ignore[arg-type]
            assert alert is not None
            ckey = correlation_key_for(alert.account_token)
            if alert.submitted_by_id is not None:
                # A person-submitted (replayed) alert is investigated only with alerts from the same submitter. It must
                # never join, pull in or re-run an investigation of genuine risk-engine alerts on the same account —
                # otherwise anyone who can submit an event could steer, re-score or get assigned a real investigation.
                ckey = f"{ckey}:replay:{alert.submitted_by_id}"
            same_origin = (RiskAlert.submitted_by_id == alert.submitted_by_id if alert.submitted_by_id is not None
                           else RiskAlert.submitted_by_id.is_(None))

            # (1) Already attached to a case by a sibling alert's investigation.
            if alert.case_id is not None and alert.investigation_status == AlertInvestigationStatus.CASED.value:
                case = await s.get(InvestigationCase, alert.case_id)
                assert case is not None
                return CorrelationOutput(
                    outcome="ALREADY_COVERED", correlation_key=ckey, correlation_id=str(case.correlation_id),
                    idempotency_key=case.idempotency_key, alert_ids=[alert_id], case_id=str(case.id),  # type: ignore[list-item]
                )

            # (2) Duplicate: same transaction + same rule already alerted.
            original = (
                await s.execute(
                    select(RiskAlert)
                    .where(
                        RiskAlert.transaction_ref == alert.transaction_ref,
                        RiskAlert.rule_code == alert.rule_code,
                        RiskAlert.id != alert.id,
                        same_origin,
                        RiskAlert.correlation_status != CorrelationStatus.DUPLICATE.value,
                        or_(RiskAlert.received_at < alert.received_at,
                            and_(RiskAlert.received_at == alert.received_at, RiskAlert.event_id < alert.event_id)),
                    )
                    .order_by(RiskAlert.received_at)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if original is not None:
                alert.correlation_status = CorrelationStatus.DUPLICATE.value
                alert.investigation_status = AlertInvestigationStatus.DUPLICATE.value
                alert.duplicate_of_id = original.id
                alert.correlation_key = ckey
                alert.correlation_id = original.correlation_id
                alert.case_id = original.case_id
                await s.commit()
                return CorrelationOutput(
                    outcome="DUPLICATE", correlation_key=ckey,
                    correlation_id=str(original.correlation_id or correlation_id_for(f"dup:{original.id}")),
                    idempotency_key=f"dup:{alert.event_id}", alert_ids=[alert_id], duplicate_of=str(original.id),  # type: ignore[list-item]
                    case_id=str(original.case_id) if original.case_id else None,
                )

            # (3) Existing open case for this correlation key within the time window.
            case = (
                await s.execute(
                    select(InvestigationCase)
                    .where(
                        InvestigationCase.correlation_key == ckey,
                        InvestigationCase.is_historical.is_(False),
                        InvestigationCase.status != CaseStatus.VERIFIED.value,
                        InvestigationCase.window_start <= alert.occurred_at + self.window,
                        InvestigationCase.window_end >= alert.occurred_at - self.window,
                    )
                    .order_by(InvestigationCase.created_at)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if case is not None:
                ids = list((await s.execute(select(RiskAlert.id).where(RiskAlert.case_id == case.id))).scalars().all())
                if alert.id not in ids:
                    ids.append(alert.id)
                return CorrelationOutput(
                    outcome="EXISTING_CASE", mode="update", correlation_key=ckey, correlation_id=str(case.correlation_id),
                    idempotency_key=case.idempotency_key, alert_ids=[str(i) for i in ids], case_id=str(case.id),
                    window_start=min(case.window_start or alert.occurred_at, alert.occurred_at),
                    window_end=max(case.window_end or alert.occurred_at, alert.occurred_at),
                )

            # (4) New group: gather un-cased sibling alerts in the window (transitively).
            group = await self._expand_group(s, alert, same_origin)
            anchor = min(group, key=lambda a: (a.occurred_at, str(a.event_id)))
            ikey = idempotency_key_for(alert.account_token, anchor.event_id)
            return CorrelationOutput(
                outcome="NEW_GROUP", mode="create", correlation_key=ckey, correlation_id=str(correlation_id_for(ikey)),
                idempotency_key=ikey, alert_ids=[str(a.id) for a in sorted(group, key=lambda a: a.occurred_at)],
                window_start=min(a.occurred_at for a in group), window_end=max(a.occurred_at for a in group),
            )

    async def _expand_group(self, s, alert: RiskAlert, same_origin: Any) -> list[RiskAlert]:  # type: ignore[no-untyped-def]
        group = {alert.id: alert}
        lo: datetime = alert.occurred_at
        hi: datetime = alert.occurred_at
        while True:
            rows = (
                await s.execute(
                    select(RiskAlert).where(
                        RiskAlert.account_token == alert.account_token,
                        same_origin,
                        RiskAlert.case_id.is_(None),
                        RiskAlert.correlation_status != CorrelationStatus.DUPLICATE.value,
                        RiskAlert.investigation_status.notin_([AlertInvestigationStatus.FAILED.value]),
                        RiskAlert.occurred_at >= lo - self.window,
                        RiskAlert.occurred_at <= hi + self.window,
                    )
                )
            ).scalars().all()
            added = [r for r in rows if r.id not in group]
            # exclude siblings that are themselves duplicates of a member (same txn+rule)
            sigs = {(a.transaction_ref, a.rule_code) for a in group.values()}
            # Each signature joins at most once — also within this batch (two new rows can share one).
            accepted = 0
            for r in sorted(added, key=lambda a: (a.received_at, str(a.event_id))):
                sig = (r.transaction_ref, r.rule_code)
                if sig in sigs:
                    continue
                group[r.id] = r
                sigs.add(sig)
                accepted += 1
            if not accepted:
                return list(group.values())
            lo = min(a.occurred_at for a in group.values())
            hi = max(a.occurred_at for a in group.values())
