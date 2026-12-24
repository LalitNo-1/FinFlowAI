"""Raw transaction intake: validate → store once → derive signals from history → raise alerts.

Each transaction is handled in its own database transaction, so one bad or conflicting record never affects the others
in the batch. Late and out-of-order records are accepted: signals are worked out for the moment the payment happened.
Alerts to raise are saved with the transaction (an outbox) and then handed to the normal alert intake; if the process
stops in between, the periodic sweep finishes the job.
"""
from __future__ import annotations

import hashlib
import json
import statistics
import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.errors import FinFlowError, NotFoundError, TooManyRequests
from app.core.logging import get_logger
from app.database.base import utcnow
from app.models import Device, IntegrationClient, Merchant, RiskAlert, Transaction, TransactionEvent
from app.models.enums import ActorType, AlertInvestigationStatus, AuditResult
from app.policies.risk_policy import RiskParameters, RiskPolicy, active_policy
from app.schemas.events import TOKEN_RE, TXN_RE, contains_pan
from app.services.audit import Actor, record_audit
from app.services.dispatch import dispatch_alert
from app.services.intake import ingest_event

log = get_logger("finflow.feed")
MAX_BATCH = 100
FUTURE_TOLERANCE = timedelta(minutes=10)
ALERT_NAMESPACE = uuid.UUID("2c0f6a0e-7f6b-4a83-9d0a-51c1d7b7a911")
FORBIDDEN_FIELDS = {"card_number", "pan", "cvv", "cvc", "security_code", "expiry"}

# signal -> (rule code on the alert, wording). Order = which one names the alert when several apply.
SIGNALS: dict[str, tuple[str, str]] = {
    "customer_report": ("CUSTOMER_REPORTED", "customer reported the payment as not authorised"),
    "shared_device": ("SHARED_DEVICE", "device recently used by several accounts"),
    "velocity": ("VELOCITY_BURST", "several payments in a short time"),
    "auth_failed": ("AUTH_FAILED", "payment authentication failed"),
    "new_device": ("NEW_DEVICE", "device not seen before on this account"),
    "amount_anomaly": ("AMOUNT_ANOMALY", "amount far above the account's usual"),
    "geo_mismatch": ("GEO_MISMATCH", "payment country differs from the device country"),
}


class MerchantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=100)
    mcc: str = Field(pattern=r"^\d{4}$")
    country: str = Field(pattern=r"^[A-Z]{2}$")


class DeviceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_type: str = Field(default="Unknown", min_length=1, max_length=40)
    os: str = Field(default="Unknown", min_length=1, max_length=40)
    country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")


class FeedTransaction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: uuid.UUID
    transaction_ref: str
    account_token: str
    occurred_at: datetime
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    merchant_ref: str = Field(pattern=r"^MRC-[A-Z0-9-]{1,36}$")
    merchant: MerchantIn | None = None
    device_ref: str | None = Field(default=None, pattern=r"^DEV-[A-Z0-9-]{1,36}$")
    device: DeviceIn | None = None
    channel: str = Field(default="CARD_NOT_PRESENT", pattern=r"^[A-Z_]{2,20}$")
    status: Literal["AUTHORIZED", "SETTLED", "DECLINED", "REVERSED"] = "AUTHORIZED"
    ip_country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    authentication_result: Literal["PASSED", "FAILED"] | None = None
    reported_unauthorized: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _no_card_data(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if FORBIDDEN_FIELDS & {str(k).lower() for k in data}:
                raise ValueError("raw card data fields are not accepted")
            if contains_pan({k: v for k, v in data.items() if k not in ("event_id", "occurred_at")}):
                raise ValueError("record appears to contain a raw card number; only tokenized IDs are accepted")
        return data

    @field_validator("transaction_ref")
    @classmethod
    def _txn(cls, v: str) -> str:
        if not TXN_RE.match(v):
            raise ValueError("transaction_ref must look like TXN-...")
        return v

    @field_validator("account_token")
    @classmethod
    def _token(cls, v: str) -> str:
        if not TOKEN_RE.match(v):
            raise ValueError("account_token must be a tokenized identifier (tok_...)")
        return v

    @field_validator("occurred_at")
    @classmethod
    def _when(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("occurred_at must include a timezone")
        if v > utcnow() + FUTURE_TOLERANCE:
            raise ValueError("occurred_at is in the future")
        return v

    def content_hash(self) -> str:
        body = self.model_dump(mode="json", exclude={"event_id"})
        body["occurred_at"], body["amount"] = self.occurred_at.timestamp(), f"{self.amount:.2f}"
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


class Signal(BaseModel):
    code: str
    detail: str


class FeedResult(BaseModel):
    index: int
    event_id: str | None = None
    transaction_ref: str | None = None
    status: Literal["accepted", "duplicate", "rejected"]
    signals: list[str] = Field(default_factory=list)
    alert_raised: bool = False
    errors: list[str] = Field(default_factory=list)


def feed_actor(client: IntegrationClient) -> Actor:
    return Actor(ActorType.SYSTEM, f"feed:{client.name}", actor_id=str(client.id))


async def check_backlog(session: AsyncSession) -> None:
    waiting = (await session.execute(select(func.count()).select_from(RiskAlert).where(
        RiskAlert.investigation_status == AlertInvestigationStatus.QUEUED.value))).scalar_one()
    if waiting >= get_settings().feed_max_backlog:
        raise TooManyRequests("Investigation backlog is full; retry later.", details={"retry_after_seconds": 60})


async def _lock_account(session: AsyncSession, account_token: str) -> None:
    """One account's payments are evaluated one at a time, so two parallel batches cannot each miss the other's payment
    when counting a burst. Other accounts are not held up."""
    if session.get_bind().dialect.name == "postgresql":
        key = int.from_bytes(hashlib.sha256(account_token.encode()).digest()[:8], "big", signed=True)
        await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})


async def derive_signals(session: AsyncSession, t: Transaction, p: RiskParameters) -> tuple[list[Signal], list[Transaction]]:
    """Signals for one payment as of the time it happened, plus the payments forming a burst with it."""
    window = timedelta(minutes=p.velocity_window_minutes)
    near = list((await session.execute(select(Transaction).where(
        Transaction.account_token == t.account_token, Transaction.occurred_at >= t.occurred_at - window,
        Transaction.occurred_at <= t.occurred_at + window).order_by(Transaction.occurred_at))).scalars().all())
    burst: list[Transaction] = []
    for i, first in enumerate(near):
        group = [x for x in near[i:] if x.occurred_at - first.occurred_at <= window]
        if len(group) > len(burst) and any(x.id == t.id for x in group):
            burst = group
    out: list[Signal] = []
    if t.reported_unauthorized:
        out.append(Signal(code="customer_report", detail="Reported by the customer"))
    if len(burst) >= p.velocity_min_count:
        out.append(Signal(code="velocity", detail=f"{len(burst)} payments within {p.velocity_window_minutes} minutes"))
    if t.authentication_result == "FAILED":
        out.append(Signal(code="auth_failed", detail="Authentication result: FAILED"))

    # The account's normal behaviour, judged on payments before this burst so the burst cannot make itself look usual.
    before = t.occurred_at - window
    history = (await session.execute(select(Transaction.amount, Transaction.device_ref).where(
        Transaction.account_token == t.account_token, Transaction.occurred_at < before,
        Transaction.occurred_at >= before - timedelta(days=90)))).all()
    if len(history) >= p.min_history:
        median = Decimal(statistics.median(h.amount for h in history))
        if t.amount >= p.amount_floor and t.amount >= median * p.amount_multiplier:
            out.append(Signal(code="amount_anomaly", detail=f"{t.amount} against a 90-day median of {median:.2f}"))
    # A change of device is visible from the first earlier payment on; only "unusual amount" needs a longer baseline.
    if t.device_ref:
        used = {h.device_ref for h in history if h.device_ref}
        if used and t.device_ref not in used:
            out.append(Signal(code="new_device", detail=f"{t.device_ref} not used in the previous 90 days"))
    if t.device_ref:
        accounts = (await session.execute(select(func.count(func.distinct(Transaction.account_token))).where(
            Transaction.device_ref == t.device_ref, Transaction.occurred_at <= t.occurred_at,
            Transaction.occurred_at >= t.occurred_at - timedelta(days=30)))).scalar_one()
        if accounts >= p.shared_device_accounts:
            out.append(Signal(code="shared_device", detail=f"{accounts} accounts on {t.device_ref} in 30 days"))
        country = (await session.execute(select(Device.geo_country).where(Device.device_ref == t.device_ref))).scalar_one_or_none()
        if country and t.ip_country and country != t.ip_country:
            out.append(Signal(code="geo_mismatch", detail=f"Payment from {t.ip_country}, device registered in {country}"))
    order = list(SIGNALS)
    return sorted(out, key=lambda s: order.index(s.code)), burst


def _alert_event(t: Transaction, rule: str, signals: list[str], points: int, detail: str) -> dict[str, Any]:
    return {
        # Derived from the payment and rule: raising the same alert twice is recognised as a duplicate by alert intake.
        "event_id": str(uuid.uuid5(ALERT_NAMESPACE, f"{t.transaction_ref}:{rule}")), "source": "rules_engine",
        "event_type": "transaction.risk_alert", "entity_id": t.transaction_ref, "occurred_at": t.occurred_at.isoformat(),
        "schema_version": "1.1", "correlation_id": str(uuid.uuid5(ALERT_NAMESPACE, t.transaction_ref)),
        "payload": {"account_token": t.account_token, "rule_code": rule, "rule_description": detail[:500],
                    "severity": "HIGH" if points >= 3 else "MEDIUM", "risk_signals": signals, "amount": f"{t.amount:.2f}",
                    "currency": t.currency, "channel": t.channel},
    }


async def _alerts_for(session: AsyncSession, t: Transaction, signals: list[Signal], burst: list[Transaction], p: RiskParameters) -> list[dict[str, Any]]:
    codes = [s.code for s in signals]
    points = sum(p.alert_points[c] for c in codes)  # type: ignore[index]
    if points < p.alert_threshold:
        return []
    detail = "; ".join(f"{SIGNALS[s.code][1]} ({s.detail})" for s in signals)
    events = [_alert_event(t, SIGNALS[codes[0]][0], codes, points, detail)]
    if "velocity" in codes:
        # The rest of the burst belongs to the same incident: alert on each payment so the case covers all of them.
        events += [_alert_event(x, SIGNALS["velocity"][0], ["velocity"], points, f"Part of a burst with {t.transaction_ref}")
                   for x in burst if x.id != t.id]
    ids = [uuid.UUID(e["event_id"]) for e in events]
    known = set((await session.execute(select(RiskAlert.event_id).where(RiskAlert.event_id.in_(ids)))).scalars().all())
    return [e for e in events if uuid.UUID(e["event_id"]) not in known]


async def _insert_if_absent(session: AsyncSession, model: type[Any], column: Any, value: str, row: Any) -> Any:
    found = (await session.execute(select(model).where(column == value))).scalar_one_or_none()
    if found is not None:
        return found
    try:
        async with session.begin_nested():
            session.add(row)
        return row
    except IntegrityError:  # another request added it at the same moment
        return (await session.execute(select(model).where(column == value))).scalar_one()


async def _accept(session: AsyncSession, client: IntegrationClient, rec: FeedTransaction, policy: RiskPolicy, backfill: bool) -> FeedResult:
    res = FeedResult(index=0, event_id=str(rec.event_id), transaction_ref=rec.transaction_ref, status="accepted")
    if rec.currency != policy.parameters.currency:
        res.status, res.errors = "rejected", [f"currency {rec.currency} is not covered by the active risk policy ({policy.parameters.currency})"]
        return res
    await _lock_account(session, rec.account_token)
    digest = rec.content_hash()
    seen = (await session.execute(select(TransactionEvent).where(or_(
        TransactionEvent.event_id == rec.event_id, TransactionEvent.transaction_ref == rec.transaction_ref)))).scalars().all()
    if seen:
        if len(seen) == 1 and seen[0].content_hash == digest:
            res.status, res.signals = "duplicate", [s["code"] for s in seen[0].signals]
        else:
            res.status, res.errors = "rejected", ["this event_id or transaction_ref was already received with different content"]
        return res
    if (await session.execute(select(Transaction.id).where(Transaction.transaction_ref == rec.transaction_ref))).first():
        res.status, res.errors = "rejected", ["transaction_ref already exists from another source"]
        return res

    if rec.merchant:
        await _insert_if_absent(session, Merchant, Merchant.merchant_ref, rec.merchant_ref,
                                Merchant(merchant_ref=rec.merchant_ref, **rec.merchant.model_dump()))
    if rec.device_ref:
        info = rec.device or DeviceIn()
        dev = await _insert_if_absent(session, Device, Device.device_ref, rec.device_ref, Device(
            device_ref=rec.device_ref, account_token=rec.account_token, device_type=info.device_type, os=info.os,
            fingerprint_hash=hashlib.sha256(rec.device_ref.encode()).hexdigest(), geo_country=info.country or "",
            first_seen_at=rec.occurred_at, last_seen_at=rec.occurred_at, is_trusted=False))
        dev.first_seen_at, dev.last_seen_at = min(dev.first_seen_at, rec.occurred_at), max(dev.last_seen_at, rec.occurred_at)
    t = Transaction(id=uuid.uuid4(), transaction_ref=rec.transaction_ref, account_token=rec.account_token, merchant_ref=rec.merchant_ref,
                    device_ref=rec.device_ref, amount=rec.amount, currency=rec.currency, channel=rec.channel, status=rec.status,
                    ip_country=rec.ip_country, occurred_at=rec.occurred_at, authentication_result=rec.authentication_result,
                    reported_unauthorized=rec.reported_unauthorized)
    session.add(t)
    await session.flush()
    signals: list[Signal] = []
    outbox: list[dict[str, Any]] = []
    if not backfill:
        signals, burst = await derive_signals(session, t, policy.parameters)
        outbox = await _alerts_for(session, t, signals, burst, policy.parameters)
    session.add(TransactionEvent(event_id=rec.event_id, transaction_ref=rec.transaction_ref, client_id=client.id, content_hash=digest,
                                 signals=[s.model_dump() for s in signals], rule_set_version=policy.version, outbox=outbox,
                                 outbox_pending=bool(outbox)))
    res.signals, res.alert_raised = [s.code for s in signals], bool(outbox)
    return res


async def ingest_batch(sf: async_sessionmaker[AsyncSession], client: IntegrationClient, events: list[Any], *, backfill: bool = False) -> list[FeedResult]:
    async with sf() as s:
        await check_backlog(s)
        policy = await active_policy(s)
    results: list[FeedResult] = []
    for i, raw in enumerate(events):
        try:
            rec = FeedTransaction.model_validate(raw)
        except ValidationError as exc:
            # Location and message only: the offending value may be card data.
            errs = [": ".join(x for x in (".".join(str(p) for p in e["loc"]), e["msg"]) if x) for e in exc.errors()]
            results.append(FeedResult(index=i, status="rejected", errors=errs))
            continue
        async with sf() as s:
            try:
                r = await _accept(s, client, rec, policy, backfill)
                await s.commit()
            except IntegrityError:
                await s.rollback()
                r = FeedResult(index=i, status="rejected", event_id=str(rec.event_id), transaction_ref=rec.transaction_ref,
                               errors=["the same record is being processed by another request; send it again"])
        r.index = i
        results.append(r)
    counts = {k: sum(r.status == k for r in results) for k in ("accepted", "duplicate", "rejected")}
    async with sf() as s:
        await record_audit(s, actor=feed_actor(client), action="TRANSACTIONS_RECEIVED", entity_type="feed_batch",
                           result=AuditResult.SUCCESS if not counts["rejected"] else AuditResult.REJECTED,
                           detail={**counts, "alerts": sum(r.alert_raised for r in results), "backfill": backfill, "rule_set_version": policy.version,
                                   "rejections": [{"index": r.index, "errors": r.errors[:3]} for r in results if r.status == "rejected"][:20]})
        await s.commit()
    await flush_outbox(sf, [uuid.UUID(r.event_id) for r in results if r.alert_raised and r.event_id])
    return results


async def report_unauthorized(sf: async_sessionmaker[AsyncSession], client: IntegrationClient, transaction_ref: str) -> FeedResult:
    """The customer disputes a payment already received (usually days later). Idempotent."""
    async with sf() as s:
        ev = (await s.execute(select(TransactionEvent).where(TransactionEvent.transaction_ref == transaction_ref))).scalar_one_or_none()
        if ev is None:
            raise NotFoundError("transaction not received through this feed")
        t = (await s.execute(select(Transaction).where(Transaction.transaction_ref == transaction_ref))).scalar_one()
        await _lock_account(s, t.account_token)
        await s.refresh(t)
        await s.refresh(ev)
        res = FeedResult(index=0, event_id=str(ev.event_id), transaction_ref=transaction_ref, status="duplicate")
        if not t.reported_unauthorized:
            policy = await active_policy(s)
            t.reported_unauthorized = True
            signals, burst = await derive_signals(s, t, policy.parameters)
            new = await _alerts_for(s, t, signals, burst, policy.parameters)
            ev.signals, ev.rule_set_version = [x.model_dump() for x in signals], policy.version
            ev.outbox, ev.outbox_pending = [*(ev.outbox or []), *new], True
            res = res.model_copy(update={"status": "accepted", "signals": [x.code for x in signals], "alert_raised": bool(new)})
            await record_audit(s, actor=feed_actor(client), action="UNAUTHORIZED_REPORT_RECEIVED", entity_type="transaction",
                               entity_id=transaction_ref, detail={"signals": res.signals})
        event_id = ev.event_id
        await s.commit()
    await flush_outbox(sf, [event_id])
    return res


async def flush_outbox(sf: async_sessionmaker[AsyncSession], event_ids: Iterable[uuid.UUID] | None = None,
                       older_than: timedelta = timedelta(0)) -> int:
    """Turn saved outbox entries into alerts. All alerts are stored before any is investigated, so one incident becomes
    one case. Safe to repeat: alert event IDs are deterministic."""
    q = select(TransactionEvent.id).where(TransactionEvent.outbox_pending.is_(True))
    if event_ids is not None:
        q = q.where(TransactionEvent.event_id.in_(list(event_ids)))
    else:
        q = q.where(TransactionEvent.updated_at <= utcnow() - older_than).order_by(TransactionEvent.created_at).limit(500)
    async with sf() as s:
        rows = (await s.execute(q)).scalars().all()
    alert_ids: list[str] = []
    for row_id in rows:
        async with sf() as s:
            ev = await s.get(TransactionEvent, row_id)
            assert ev is not None
            pending = list(ev.outbox)
        for item in pending:
            async with sf() as s:
                try:
                    r = await ingest_event(s, item, Actor.system("transaction_feed"), dispatch=False)
                    alert_ids.append(str(r.alert_id))
                except FinFlowError as exc:  # dead-lettered or conflicting; recorded by intake, must not block the rest
                    log.error("feed alert not stored", extra={"error": exc.code, "alert_event": item["event_id"]})
        async with sf() as s:
            ev = await s.get(TransactionEvent, row_id, with_for_update=True)
            assert ev is not None
            ev.outbox = [x for x in ev.outbox if x not in pending]  # keep anything added meanwhile
            ev.outbox_pending = bool(ev.outbox)
            await s.commit()
    for a in dict.fromkeys(alert_ids):
        await dispatch_alert(a)
    return len(alert_ids)


