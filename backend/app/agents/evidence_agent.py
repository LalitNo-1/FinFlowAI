"""Agent 2 — Evidence Collection Agent.

Retrieves transaction, merchant, device, account-history and prior-case facts through allowlisted
tools. Every evidence record carries its source system and source record ID. Missing data is NEVER
fabricated: it is recorded explicitly as UNAVAILABLE (not found) or FAILED (connector error).
"""
from __future__ import annotations

import statistics
import uuid
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agents.base import AgentContext
from app.connectors.tools import ToolRegistry
from app.core.errors import ConnectorError
from app.database.base import utcnow
from app.models import RiskAlert
from app.models.enums import EvidenceType, RetrievalStatus
from app.schemas.agents import EvidenceRecord

CENTS = Decimal("0.01")

EVIDENCE_TOOLS = frozenset({"transaction.get", "transaction.account_history", "merchant.get", "device.get", "device.account_count", "cases.prior_cases", "cases.prior_alerts"})


class EvidenceOutput(BaseModel):
    records: list[EvidenceRecord]
    completeness: float
    is_complete: bool
    missing: list[str] = Field(default_factory=list)
    connector_failures: list[str] = Field(default_factory=list)
    total_amount: str = "0.00"
    currency: str = "USD"
    primary_transaction_ref: str | None = None
    account_token: str | None = None


def _iso(dt: datetime | None) -> str:
    return (dt or utcnow()).isoformat()


class EvidenceCollectionAgent:
    def __init__(self, ctx: AgentContext) -> None:
        self.ctx = ctx

    async def collect(self, *, alert_ids: list[str], case_id: str | None = None) -> EvidenceOutput:
        records: list[EvidenceRecord] = []
        missing: list[str] = []
        failures: list[str] = []

        def unavailable(ev_type: EvidenceType, ref: str, source: str, record_id: str | None, desc: str, txn: str | None,
                        failed: bool = False, err: str | None = None) -> None:
            status = RetrievalStatus.FAILED if failed else RetrievalStatus.UNAVAILABLE
            records.append(EvidenceRecord(
                evidence_ref=ref, evidence_type=ev_type.value, source_system=source, source_record_id=record_id,
                description=desc, facts={}, observed_at=_iso(None), completeness=0.0, transaction_ref=txn,
                retrieval_status=status.value, error_detail=err,
            ))
            missing.append(desc)
            if failed:
                failures.append(source)

        async with self.ctx.session_factory() as s:
            tools = ToolRegistry(s, EVIDENCE_TOOLS)
            alerts = list((await s.execute(select(RiskAlert).where(RiskAlert.id.in_([uuid.UUID(a) for a in alert_ids])))).scalars().all())
            alerts.sort(key=lambda a: a.occurred_at)
            if not alerts:
                return EvidenceOutput(records=[], completeness=0.0, is_complete=False, missing=["No alerts available"])
            account = alerts[0].account_token
            txn_refs = list(dict.fromkeys(a.transaction_ref for a in alerts))
            txns: list[Any] = []
            merchants: set[str] = set()
            devices: dict[str, str] = {}

            # ---- transactions
            for ref in txn_refs:
                try:
                    t = await tools.call("transaction.get", transaction_ref=ref)
                except ConnectorError as exc:
                    unavailable(EvidenceType.TRANSACTION, f"EV-TXN-{ref}", "transaction_api", ref,
                                f"Transaction {ref} could not be retrieved (Transaction API error)", ref, True, str(exc))
                    continue
                if t is None:
                    unavailable(EvidenceType.TRANSACTION, f"EV-TXN-{ref}", "transaction_api", ref,
                                f"Transaction {ref} not found in Transaction API", ref)
                    continue
                txns.append(t)
                merchants.add(t.merchant_ref)
                if t.device_ref:
                    devices.setdefault(t.device_ref, ref)
                else:
                    unavailable(EvidenceType.DEVICE, f"EV-DEV-NONE-{ref}", "device_intel_api", None,
                                f"No device identifier was captured for transaction {ref}", ref)
                records.append(EvidenceRecord(
                    evidence_ref=f"EV-TXN-{ref}", evidence_type=EvidenceType.TRANSACTION.value, source_system="transaction_api",
                    source_record_id=t.transaction_ref,
                    description=f"{t.currency} {t.amount} {t.channel.replace('_', ' ').lower()} payment at {t.merchant_ref}",
                    facts={"transaction_ref": t.transaction_ref, "amount": str(t.amount), "currency": t.currency,
                           "merchant_ref": t.merchant_ref, "device_ref": t.device_ref, "channel": t.channel,
                           "status": t.status, "ip_country": t.ip_country, "occurred_at": t.occurred_at.isoformat(),
                           # Only when the source stated them: absent means "not supplied", never "no".
                           **({"authentication_result": t.authentication_result} if t.authentication_result else {}),
                           **({"reported_unauthorized": t.reported_unauthorized} if t.reported_unauthorized is not None else {})},
                    observed_at=_iso(t.occurred_at), completeness=1.0, transaction_ref=t.transaction_ref,
                    retrieval_status=RetrievalStatus.RETRIEVED.value,
                ))

            # ---- merchants
            for mref in sorted(merchants):
                txn_for = next((t.transaction_ref for t in txns if t.merchant_ref == mref), None)
                try:
                    m = await tools.call("merchant.get", merchant_ref=mref)
                except ConnectorError as exc:
                    unavailable(EvidenceType.MERCHANT, f"EV-MRC-{mref}", "merchant_api", mref,
                                f"Merchant {mref} could not be retrieved (Merchant API error)", txn_for, True, str(exc))
                    continue
                if m is None:
                    unavailable(EvidenceType.MERCHANT, f"EV-MRC-{mref}", "merchant_api", mref, f"Merchant {mref} not found in Merchant API", txn_for)
                    continue
                records.append(EvidenceRecord(
                    evidence_ref=f"EV-MRC-{mref}", evidence_type=EvidenceType.MERCHANT.value, source_system="merchant_api",
                    source_record_id=m.merchant_ref, description=f"{m.name} — {m.category} (MCC {m.mcc}, {m.country})",
                    facts={"merchant_ref": m.merchant_ref, "name": m.name, "category": m.category, "mcc": m.mcc,
                           "country": m.country, "risk_tier": m.risk_tier, "description_untrusted": m.description},
                    observed_at=_iso(m.updated_at), completeness=1.0, transaction_ref=txn_for,
                    retrieval_status=RetrievalStatus.RETRIEVED.value,
                ))

            # ---- devices
            for dref, txn_for in sorted(devices.items()):
                try:
                    d = await tools.call("device.get", device_ref=dref)
                    last_txn = max(t.occurred_at for t in txns if t.device_ref == dref)
                    sharing = await tools.call("device.account_count", device_ref=dref, until=last_txn) if d else None
                except ConnectorError as exc:
                    unavailable(EvidenceType.DEVICE, f"EV-DEV-{dref}", "device_intel_api", dref,
                                f"Device {dref} could not be retrieved (Device Intelligence API error)", txn_for, True, str(exc))
                    continue
                if d is None:
                    unavailable(EvidenceType.DEVICE, f"EV-DEV-{dref}", "device_intel_api", dref,
                                f"Device {dref} has no record in Device Intelligence API", txn_for)
                    continue
                first_txn = min((t.occurred_at for t in txns if t.device_ref == dref), default=d.first_seen_at)
                age_hours = round((first_txn - d.first_seen_at).total_seconds() / 3600, 2)
                records.append(EvidenceRecord(
                    evidence_ref=f"EV-DEV-{dref}", evidence_type=EvidenceType.DEVICE.value, source_system="device_intel_api",
                    source_record_id=d.device_ref,
                    description=f"{d.device_type} ({d.os}) first seen {d.first_seen_at:%Y-%m-%d %H:%M} UTC, {'trusted' if d.is_trusted else 'not trusted'}",
                    facts={"device_ref": d.device_ref, "device_type": d.device_type, "os": d.os, "geo_country": d.geo_country,
                           "first_seen_at": d.first_seen_at.isoformat(), "last_seen_at": d.last_seen_at.isoformat(),
                           "is_trusted": d.is_trusted, "device_age_hours_at_first_txn": age_hours,
                           "belongs_to_account": d.account_token == account, "accounts_on_device_30d": sharing},
                    observed_at=_iso(d.last_seen_at), completeness=1.0, transaction_ref=txn_for,
                    retrieval_status=RetrievalStatus.RETRIEVED.value,
                ))

            window_start = min((t.occurred_at for t in txns), default=alerts[0].occurred_at)

            # ---- account history
            hist_ref = f"EV-HIST-{account}"
            try:
                history = await tools.call("transaction.account_history", account_token=account, before=window_start, lookback_days=90)
                amounts = [Decimal(h.amount) for h in history]
                known_devices = sorted({h.device_ref for h in history if h.device_ref})
                facts = {
                    "lookback_days": 90, "transaction_count": len(history),
                    "median_amount": str(Decimal(statistics.median(amounts)).quantize(CENTS, ROUND_HALF_UP)) if amounts else None,
                    "max_amount": str(max(amounts)) if amounts else None,
                    "known_device_refs": known_devices,
                    "merchant_refs": sorted({h.merchant_ref for h in history}),
                    "source_record_ids": [h.transaction_ref for h in history][-20:],
                }
                complete = 1.0 if history else 0.5
                records.append(EvidenceRecord(
                    evidence_ref=hist_ref, evidence_type=EvidenceType.ACCOUNT_HISTORY.value, source_system="transaction_api",
                    source_record_id=account,
                    description=(f"{len(history)} prior transaction(s) in 90 days; median {facts['median_amount']} {history[-1].currency}"
                                 if history else "No prior transactions found in the 90-day lookback window"),
                    facts=facts, observed_at=_iso(window_start), completeness=complete, transaction_ref=None,
                    retrieval_status=(RetrievalStatus.RETRIEVED if history else RetrievalStatus.PARTIAL).value,
                ))
                if not history:
                    missing.append("No 90-day account history available to establish a spending baseline")
            except ConnectorError as exc:
                unavailable(EvidenceType.ACCOUNT_HISTORY, hist_ref, "transaction_api", account,
                            "Account history could not be retrieved (Transaction API error)", None, True, str(exc))

            # ---- prior cases / alerts
            prior_ref = f"EV-PRIOR-{account}"
            try:
                prior_cases = await tools.call("cases.prior_cases", account_token=account,
                                               exclude_case_id=uuid.UUID(case_id) if case_id else None)
                prior_alerts = await tools.call("cases.prior_alerts", account_token=account, before=window_start, lookback_days=30)
                current_ids = {uuid.UUID(a) for a in alert_ids}
                prior_alerts = [a for a in prior_alerts if a.id not in current_ids]
                records.append(EvidenceRecord(
                    evidence_ref=prior_ref, evidence_type=EvidenceType.PRIOR_CASE.value, source_system="case_management_api",
                    source_record_id=account,
                    description=f"{len(prior_cases)} prior case(s); {len(prior_alerts)} alert(s) in the previous 30 days",
                    facts={"prior_cases": [{"case_ref": c.case_ref, "status": c.status, "disposition": c.disposition,
                                            "created_at": c.created_at.isoformat()} for c in prior_cases[:10]],
                           "prior_alert_refs": [a.alert_ref for a in prior_alerts][:20],
                           "prior_confirmed_suspicious": sum(1 for c in prior_cases if c.disposition == "CONFIRMED_SUSPICIOUS")},
                    observed_at=_iso(None), completeness=1.0, transaction_ref=None, retrieval_status=RetrievalStatus.RETRIEVED.value,
                ))
            except ConnectorError as exc:
                unavailable(EvidenceType.PRIOR_CASE, prior_ref, "case_management_api", account,
                            "Prior case history could not be retrieved (Case Management API error)", None, True, str(exc))
            # Evidence retrieval is read-only against source systems; the only rows touched in this session are
            # connector health/latency counters, which are committed so Connector Health reflects real traffic.
            await s.commit()

        total = sum((Decimal(t.amount) for t in txns), Decimal("0"))
        completeness = round(sum(r.completeness for r in records) / len(records), 2) if records else 0.0
        is_complete = all(r.retrieval_status == RetrievalStatus.RETRIEVED.value for r in records) and bool(records)
        primary = max(txns, key=lambda t: t.amount).transaction_ref if txns else (txn_refs[0] if txn_refs else None)
        return EvidenceOutput(
            records=records, completeness=completeness, is_complete=is_complete, missing=missing,
            connector_failures=sorted(set(failures)), total_amount=f"{total:.2f}",
            currency=txns[0].currency if txns else "USD", primary_transaction_ref=primary, account_token=account,
        )
