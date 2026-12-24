"""Case Management API connector — the system of record for investigation cases.

All case writes are:
  * idempotent (keyed by idempotency key / update key),
  * optimistic-concurrency checked (case.version),
  * committed in their own transaction (an external write that may succeed even if the caller
    sees a timeout), and
  * readable back through `get_case`, which always uses a fresh session (authoritative state).
"""
from __future__ import annotations

import asyncio
import random
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.connectors.base import BaseConnector
from app.core.config import get_settings
from app.core.errors import ConflictError, ConnectorError, ConnectorTimeout, NotFoundError
from app.core.logging import get_logger
from app.database.base import utcnow
from app.models import CaseUpdateReceipt, Evidence, InvestigationCase, RiskAlert, RiskAnalysis
from app.models.enums import AlertInvestigationStatus, CorrelationStatus, FailureMode
from app.services.audit import Actor, record_audit

log = get_logger("finflow.connector.case")

UPDATABLE_FIELDS = frozenset(
    {
        "status", "priority", "risk_score", "risk_level", "evidence_completeness", "is_evidence_complete",
        "missing_evidence", "summary", "assigned_to_id", "disposition", "disposition_note", "disposition_by_id",
        "disposition_at", "disposition_approved_by_id", "verification_status", "verification_detail", "total_amount", "window_end",
        "policy_version", "investigation_completed_at", "primary_transaction_ref", "investigation_started_at", "window_start",
    }
)


class CaseCreateCommand(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    idempotency_key: str
    correlation_id: uuid.UUID
    correlation_key: str
    account_token: str
    status: str
    priority: str
    risk_score: int | None = None
    risk_level: str | None = None
    total_amount: Decimal = Decimal("0")
    currency: str = "USD"
    primary_transaction_ref: str | None = None
    window_start: datetime | None = None
    window_end: datetime | None = None
    summary: str | None = None
    assigned_to_id: uuid.UUID | None = None
    policy_version: str
    evidence_completeness: Decimal = Decimal("0")
    is_evidence_complete: bool = False
    missing_evidence: list[str] = Field(default_factory=list)
    status_history: list[dict[str, Any]] = Field(default_factory=list)
    investigation_started_at: datetime | None = None


class CaseSnapshot(BaseModel):
    """Authoritative read-back view of a case."""

    id: uuid.UUID
    case_ref: str
    idempotency_key: str
    status: str
    version: int
    risk_score: int | None
    risk_level: str | None
    priority: str
    assigned_to_id: uuid.UUID | None
    disposition: str | None
    disposition_note: str | None
    disposition_approved_by_id: uuid.UUID | None = None
    evidence_completeness: Decimal
    is_evidence_complete: bool
    alert_ids: list[uuid.UUID]
    evidence_count: int
    analysis_versions: list[int]
    applied_update_keys: list[str]
    verification_status: str | None = None
    verification_detail: dict[str, Any] | None = None


class WriteReceipt(BaseModel):
    case_id: uuid.UUID
    case_ref: str
    operation: str
    version: int
    reconciled: bool = False
    attempts: int = 1
    key: str | None = None
    created: bool = True  # False when the write was already applied (idempotent replay / lost race)


async def lock_case(session: AsyncSession, case_id: uuid.UUID) -> InvestigationCase | None:
    """Load a case with a row lock held until the session's transaction ends."""
    return (
        await session.execute(select(InvestigationCase).where(InvestigationCase.id == case_id).with_for_update()
                              .execution_options(populate_existing=True))
    ).scalar_one_or_none()


_AUDITED_SCALARS = (str, int, float, bool, type(None))


def _audit_value(v: Any) -> Any:
    if isinstance(v, _AUDITED_SCALARS):
        return v if not isinstance(v, str) else v[:300]
    if isinstance(v, uuid.UUID | Decimal | datetime):
        return str(v)
    return "<structured value updated>"


def _case_ref() -> str:
    return f"CASE-{utcnow():%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"


class CaseManagementAPI(BaseConnector):
    name = "case_management_api"
    allowed_operations = frozenset(
        {"create_case", "find_by_idempotency_key", "get_case", "update_case", "attach_alerts", "upsert_evidence", "add_analysis"}
    )

    def __init__(self, session_factory: async_sessionmaker[AsyncSession], *, actor: Actor | None = None) -> None:
        self.session_factory = session_factory
        self.session = None  # type: ignore[assignment]
        # Every committed write is audited *in the same transaction* as the change, attributed to this actor, so a
        # crash or fault after the commit can never leave a case change without an audit record.
        self.actor = actor or Actor.system("case_management_api")

    async def _with_session(self, operation: str, fn: Callable[[AsyncSession], Awaitable[Any]], *, is_write: bool) -> Any:
        self._check_operation(operation)
        async with self.session_factory() as session:
            self.session = session
            started = await self._begin(operation)
            mode = await self.failure_mode()
            try:
                result = await fn(session)
                await self._end(started)
                await session.commit()
            except Exception:
                await session.rollback()
                raise
            finally:
                self.session = None  # type: ignore[assignment]
        if is_write and mode == FailureMode.TIMEOUT_AFTER_WRITE:
            # The write has been durably committed, but the caller never sees the response.
            await self._mark_timeout(operation)
            raise ConnectorTimeout(f"case_management_api.{operation} timed out after write")
        return result

    async def _mark_timeout(self, operation: str) -> None:
        async with self.session_factory() as session:
            self.session = session
            await self._record(False, 30000, f"{operation}: response timeout (write may have succeeded)")
            await session.commit()
            self.session = None  # type: ignore[assignment]

    # ---------------------------------------------------------------- writes
    async def create_case(self, cmd: CaseCreateCommand) -> WriteReceipt:
        async def _do(session: AsyncSession) -> WriteReceipt:
            existing = (
                await session.execute(select(InvestigationCase).where(InvestigationCase.idempotency_key == cmd.idempotency_key))
            ).scalar_one_or_none()
            if existing:  # server-side idempotency: never create a second case for the same key
                return WriteReceipt(case_id=existing.id, case_ref=existing.case_ref, operation="create_case", version=existing.version,
                                    key=cmd.idempotency_key, created=False)
            case = InvestigationCase(case_ref=_case_ref(), **cmd.model_dump())
            case.action_receipt = {"applied_update_keys": [f"create:{cmd.idempotency_key}"]}
            session.add(case)
            await session.flush()
            add_update_receipt(session, case.id, f"create:{cmd.idempotency_key}")
            await record_audit(session, actor=self.actor, action="CASE_WRITE_COMMITTED", entity_type="case", entity_id=case.id,
                               case_id=case.id, correlation_id=cmd.correlation_id, previous_state=None,
                               new_state={k: _audit_value(getattr(case, k)) for k in ("status", "priority", "risk_score", "assigned_to_id")},
                               detail={"operation": "create_case", "idempotency_key": cmd.idempotency_key, "case_ref": case.case_ref})
            return WriteReceipt(case_id=case.id, case_ref=case.case_ref, operation="create_case", version=case.version, key=cmd.idempotency_key)

        try:
            return await self._with_session("create_case", _do, is_write=True)
        except IntegrityError:
            # Lost a race with a concurrent run creating the same case (unique idempotency key): that case is ours.
            snap = await self.find_by_idempotency_key(cmd.idempotency_key)
            if snap is None:
                raise
            return WriteReceipt(case_id=snap.id, case_ref=snap.case_ref, operation="create_case", version=snap.version,
                                key=cmd.idempotency_key, created=False)

    async def update_case(
        self,
        case_id: uuid.UUID,
        changes: dict[str, Any],
        *,
        update_key: str,
        expected_version: int | None = None,
        history_entry: dict[str, Any] | None = None,
    ) -> WriteReceipt:
        illegal = set(changes) - UPDATABLE_FIELDS
        if illegal:
            raise ConnectorError(f"fields not updatable via case API: {sorted(illegal)}")

        async def _do(session: AsyncSession) -> WriteReceipt:
            # Row lock: the version check, status history and applied-key list are read-modify-write, so concurrent
            # writers must be serialised or one update is silently lost (SELECT ... FOR UPDATE; no-op on SQLite).
            case = await lock_case(session, case_id)
            if case is None:
                raise NotFoundError("case not found")
            receipt = dict(case.action_receipt or {})
            applied = list(receipt.get("applied_update_keys", []))
            if update_key in applied or await has_update_receipt(session, case.id, update_key):  # replay of an update that landed
                return WriteReceipt(case_id=case.id, case_ref=case.case_ref, operation="update_case", version=case.version, key=update_key,
                                    created=False)
            if expected_version is not None and case.version != expected_version:
                raise ConflictError(f"case version conflict (expected {expected_version}, found {case.version})")
            if await self.failure_mode() == FailureMode.VERIFY_MISMATCH:
                # Simulated lost write: API acknowledges but nothing is persisted.
                return WriteReceipt(case_id=case.id, case_ref=case.case_ref, operation="update_case", version=case.version + 1, key=update_key)
            previous = {k: _audit_value(getattr(case, k)) for k in changes}
            for k, v in changes.items():
                setattr(case, k, v)
            if history_entry:
                case.status_history = [*(case.status_history or []), history_entry]
            add_update_receipt(session, case.id, update_key)  # authoritative, never pruned
            applied.append(update_key)
            receipt["applied_update_keys"] = applied[-50:]  # recent keys only, for display
            receipt["last_update_key"] = update_key
            receipt["last_update_at"] = utcnow().isoformat()
            case.action_receipt = receipt
            case.version += 1
            await session.flush()
            await record_audit(session, actor=self.actor, action="CASE_WRITE_COMMITTED", entity_type="case", entity_id=case.id,
                               case_id=case.id, correlation_id=case.correlation_id, previous_state=previous,
                               new_state={k: _audit_value(v) for k, v in changes.items()},
                               detail={"operation": "update_case", "update_key": update_key, "version": case.version})
            return WriteReceipt(case_id=case.id, case_ref=case.case_ref, operation="update_case", version=case.version, key=update_key)

        return await self._with_session("update_case", _do, is_write=True)

    async def attach_alerts(self, case_id: uuid.UUID, alert_ids: list[uuid.UUID], correlation_id: uuid.UUID, correlation_key: str) -> int:
        async def _do(session: AsyncSession) -> int:
            rows = (await session.execute(select(RiskAlert).where(RiskAlert.id.in_(alert_ids)))).scalars().all()
            for a in rows:
                a.case_id = case_id
                a.correlation_id = correlation_id
                a.correlation_key = correlation_key
                if a.correlation_status != CorrelationStatus.DUPLICATE.value:
                    a.correlation_status = CorrelationStatus.CORRELATED.value
                    a.investigation_status = AlertInvestigationStatus.CASED.value
            await session.flush()
            return len(rows)

        return await self._with_session("attach_alerts", _do, is_write=False)

    async def upsert_evidence(self, case_id: uuid.UUID, records: list[dict[str, Any]]) -> int:
        async def _do(session: AsyncSession) -> int:
            existing = {
                e.evidence_ref: e
                for e in (await session.execute(select(Evidence).where(Evidence.case_id == case_id))).scalars().all()
            }
            for r in records:
                row = existing.get(r["evidence_ref"])
                if row is None:
                    session.add(Evidence(case_id=case_id, **r))
                else:
                    for k, v in r.items():
                        setattr(row, k, v)
            await session.flush()
            return len(records)

        return await self._with_session("upsert_evidence", _do, is_write=False)

    async def add_analysis(self, case_id: uuid.UUID, analysis: dict[str, Any], *, analysis_key: str) -> tuple[int, bool]:
        """Attach a risk analysis version. Idempotent per ``analysis_key`` (the workflow run), so a run resumed
        after a crash does not add a second analysis. Returns (version, created)."""
        async def _do(session: AsyncSession) -> tuple[int, bool]:
            await lock_case(session, case_id)  # serialise version numbering per case
            existing = (
                await session.execute(select(RiskAnalysis.version).where(RiskAnalysis.case_id == case_id,
                                                                         RiskAnalysis.analysis_key == analysis_key))
            ).scalar_one_or_none()
            if existing is not None:
                return existing, False
            current = (
                await session.execute(select(func.max(RiskAnalysis.version)).where(RiskAnalysis.case_id == case_id))
            ).scalar_one_or_none() or 0
            evidence = (await session.execute(select(Evidence).where(Evidence.case_id == case_id).order_by(Evidence.evidence_ref))).scalars().all()
            snapshot = [evidence_record(e) for e in evidence]
            session.add(RiskAnalysis(case_id=case_id, version=current + 1, analysis_key=analysis_key, evidence_snapshot=snapshot, **analysis))
            await session.flush()
            return current + 1, True

        return await self._with_session("add_analysis", _do, is_write=False)

    # ---------------------------------------------------------------- reads
    async def find_by_idempotency_key(self, key: str) -> CaseSnapshot | None:
        async def _do(session: AsyncSession) -> CaseSnapshot | None:
            case = (await session.execute(select(InvestigationCase).where(InvestigationCase.idempotency_key == key))).scalar_one_or_none()
            return await _snapshot(session, case) if case else None

        return await self._with_session("find_by_idempotency_key", _do, is_write=False)

    async def get_case(self, case_id: uuid.UUID) -> CaseSnapshot:
        async def _do(session: AsyncSession) -> CaseSnapshot:
            case = await session.get(InvestigationCase, case_id)
            if case is None:
                raise NotFoundError("case not found")
            return await _snapshot(session, case)

        return await self._with_session("get_case", _do, is_write=False)


def evidence_record(e: Evidence) -> dict[str, Any]:
    """JSON copy of one evidence row, as frozen into an analysis version."""
    return {"evidence_ref": e.evidence_ref, "evidence_type": e.evidence_type, "source_system": e.source_system,
            "source_record_id": e.source_record_id, "description": e.description, "facts": e.facts,
            "observed_at": e.observed_at.isoformat() if e.observed_at else None, "completeness": str(e.completeness),
            "transaction_ref": e.transaction_ref, "retrieval_status": e.retrieval_status, "error_detail": e.error_detail}


async def has_update_receipt(session: AsyncSession, case_id: uuid.UUID, key: str) -> bool:
    """True when this idempotency key was ever applied to the case (durable table, never pruned)."""
    row = (await session.execute(select(CaseUpdateReceipt.id).where(CaseUpdateReceipt.case_id == case_id,
                                                                    CaseUpdateReceipt.update_key == key))).first()
    return row is not None


def add_update_receipt(session: AsyncSession, case_id: uuid.UUID, key: str) -> None:
    """Record an applied key in the caller's transaction, so the receipt commits atomically with the write."""
    session.add(CaseUpdateReceipt(case_id=case_id, update_key=key))


async def applied_update_keys(session: AsyncSession, case: InvestigationCase) -> list[str]:
    keys = (await session.execute(select(CaseUpdateReceipt.update_key).where(CaseUpdateReceipt.case_id == case.id)
                                  .order_by(CaseUpdateReceipt.created_at))).scalars().all()
    legacy = (case.action_receipt or {}).get("applied_update_keys", [])  # rows written before the receipts table
    return list(dict.fromkeys([*legacy, *keys]))


async def _snapshot(session: AsyncSession, case: InvestigationCase) -> CaseSnapshot:
    alert_ids = (await session.execute(select(RiskAlert.id).where(RiskAlert.case_id == case.id))).scalars().all()
    ev_count = (await session.execute(select(func.count()).select_from(Evidence).where(Evidence.case_id == case.id))).scalar_one()
    versions = (await session.execute(select(RiskAnalysis.version).where(RiskAnalysis.case_id == case.id))).scalars().all()
    return CaseSnapshot(
        id=case.id, case_ref=case.case_ref, idempotency_key=case.idempotency_key, status=case.status, version=case.version,
        risk_score=case.risk_score, risk_level=case.risk_level, priority=case.priority, assigned_to_id=case.assigned_to_id,
        disposition=case.disposition, disposition_note=case.disposition_note, evidence_completeness=case.evidence_completeness,
        disposition_approved_by_id=case.disposition_approved_by_id,
        is_evidence_complete=case.is_evidence_complete, alert_ids=list(alert_ids), evidence_count=ev_count,
        analysis_versions=sorted(versions), applied_update_keys=await applied_update_keys(session, case),
        verification_status=case.verification_status, verification_detail=case.verification_detail,
    )


T = TypeVar("T")

MAX_BACKOFF_SECONDS = 10.0


def backoff_delay(base: float, attempt: int) -> float:
    """Exponential backoff with full jitter (attempt 1 waits up to ``base``, then 2x, 4x... capped), so many
    workers retrying against a struggling dependency spread out instead of hammering it in lockstep."""
    return random.uniform(0, min(MAX_BACKOFF_SECONDS, base * (2 ** (attempt - 1))))


async def write_with_reconciliation(
    write: Callable[[], Awaitable[T]],
    reconcile: Callable[[], Awaitable[T | None]],
    *,
    max_attempts: int | None = None,
    on_retry: Callable[[int, Exception], Awaitable[None]] | None = None,
) -> tuple[T, int, bool]:
    """Bounded-retry write. After a timeout, reconcile authoritative state BEFORE retrying.

    Returns (result, attempts, reconciled).
    """
    settings = get_settings()
    attempts_allowed = max_attempts or settings.max_write_retries
    last_exc: Exception | None = None
    for attempt in range(1, attempts_allowed + 1):
        try:
            return await write(), attempt, False
        except ConnectorTimeout as exc:
            last_exc = exc
            log.warning("write timed out; reconciling before retry", extra={"attempt": attempt})
            existing = await reconcile()
            if existing is not None:
                return existing, attempt, True
        except ConflictError:
            raise
        except ConnectorError as exc:
            last_exc = exc
        if on_retry:
            await on_retry(attempt, last_exc)  # type: ignore[arg-type]
        await asyncio.sleep(backoff_delay(settings.retry_backoff_seconds, attempt))
    assert last_exc is not None
    raise last_exc
