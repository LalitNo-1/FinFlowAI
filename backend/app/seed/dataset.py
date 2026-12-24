"""Base synthetic dataset. ALL DATA IS SYNTHETIC.

Contents: 5 demo users (one per role + a second analyst), 7 merchants, 8 devices, 30+ transactions,
17 alerts (historical, live-suspicious, duplicate, missing-evidence, prompt-injection, normal) and
5 historical investigation cases with analyst dispositions.

Demo credentials (local only — documented in README):  <role>@finflow.demo / FinFlow!Demo1
"""
from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.base import CONNECTOR_CATALOG
from app.core.security import Role, hash_password
from app.database.base import utcnow
from app.models import (
    ConnectorStatus,
    Device,
    Evidence,
    InvestigationCase,
    Merchant,
    RiskAlert,
    RiskAnalysis,
    SystemControl,
    Transaction,
    User,
)
from app.models.enums import AlertInvestigationStatus, CaseStatus, CorrelationStatus
from app.seed.scenarios import DEMO_MERCHANTS
from app.services.controls import CONTROL_KEYS

DEMO_PASSWORD = "FinFlow!Demo1"  # synthetic local demo credential only

USERS = [
    ("admin@finflow.demo", "Morgan Admin", Role.ADMIN),
    ("supervisor@finflow.demo", "Riley Supervisor", Role.SUPERVISOR),
    ("analyst@finflow.demo", "Avery Analyst", Role.ANALYST),
    ("analyst2@finflow.demo", "Jordan Lee", Role.ANALYST),
    ("auditor@finflow.demo", "Casey Auditor", Role.AUDITOR),
]

# Tokenized synthetic accounts
ACCT = {
    "A": "tok_a1b2c3d4e5f60001",  # long-standing customer, historical false positive
    "B": "tok_b7c8d9e0f1a20002",  # historical confirmed suspicious
    "C": "tok_c3d4e5f6a7b80003",  # historical escalated
    "D": "tok_d9e0f1a2b3c40004",  # live: jewelry velocity + new device (+ duplicate alert)
    "E": "tok_e5f6a7b8c9d00005",  # live: missing evidence
    "F": "tok_f1a2b3c4d5e60006",  # live: normal low risk
    "G": "tok_a7b8c9d0e1f20007",  # live: prompt injection merchant
}

EXTRA_MERCHANT = dict(merchant_ref="MRC-TRVL-007", name="Blue Yonder Travel (Synthetic)", category="Travel agencies", mcc="4722",
                      country="GB", risk_tier="STANDARD", description="Online travel bookings. Synthetic test merchant.")


def _t(prefix: str, n: int) -> str:
    return f"TXN-{prefix}{n:04d}"


async def seed_base(session: AsyncSession) -> dict[str, int]:
    if (await session.execute(select(func.count()).select_from(User))).scalar_one() > 0:
        return {"skipped": 1}
    now = utcnow().replace(second=0, microsecond=0)
    pw = hash_password(DEMO_PASSWORD)
    users = {}
    for email, name, role in USERS:
        u = User(email=email, full_name=name, role=role.value, hashed_password=pw)
        session.add(u)
        users[email] = u
    for m in [*DEMO_MERCHANTS, EXTRA_MERCHANT]:
        session.add(Merchant(**m))
    registered = set((await session.execute(select(ConnectorStatus.connector_name))).scalars().all())
    controls = set((await session.execute(select(SystemControl.key))).scalars().all())
    for key, display in CONNECTOR_CATALOG.items():
        if key in registered:
            continue
        session.add(ConnectorStatus(connector_name=key, display_name=display, status="HEALTHY", latency_ms=12,
                                    last_checked_at=now, is_mock=key not in ("postgresql",)))
    for k in CONTROL_KEYS:
        if k in controls:
            continue
        session.add(SystemControl(key=k, enabled=False))

    def device(ref: str, acct: str, dtype: str, os: str, first: datetime, trusted: bool, geo: str = "US") -> None:
        session.add(Device(device_ref=ref, account_token=acct, device_type=dtype, os=os, geo_country=geo, fingerprint_hash=secrets.token_hex(16),
                           first_seen_at=first, last_seen_at=now - timedelta(hours=1), is_trusted=trusted))

    device("DEV-A0001", ACCT["A"], "Smartphone", "iOS 18", now - timedelta(days=500), True)
    device("DEV-B0002", ACCT["B"], "Smartphone", "Android 14", now - timedelta(days=9, hours=2), False, "RO")
    device("DEV-C0003", ACCT["C"], "Laptop", "macOS 15", now - timedelta(days=300), True)
    device("DEV-D0004", ACCT["D"], "Smartphone", "iOS 18", now - timedelta(days=700), True)
    device("DEV-D0005", ACCT["D"], "Tablet", "Android 15", now - timedelta(hours=2), False)
    device("DEV-F0006", ACCT["F"], "Smartphone", "iOS 17", now - timedelta(days=365), True)
    device("DEV-G0007", ACCT["G"], "Smartphone", "Android 15", now - timedelta(hours=5), False)
    device("DEV-E0008", ACCT["E"], "Laptop", "Windows 11", now - timedelta(days=200), True)

    txns: list[Transaction] = []

    def txn(ref: str, acct: str, merchant: str, dev: str | None, amount: str, at: datetime, channel: str = "CARD_PRESENT",
            status: str = "SETTLED", ip: str | None = "US") -> Transaction:
        t = Transaction(transaction_ref=ref, account_token=acct, merchant_ref=merchant, device_ref=dev, amount=Decimal(amount),
                        currency="USD", channel=channel, status=status, ip_country=ip, occurred_at=at)
        session.add(t)
        txns.append(t)
        return t

    # Baseline (normal) history for each account
    n = 0
    for key, dev in (("A", "DEV-A0001"), ("B", None), ("C", "DEV-C0003"), ("D", "DEV-D0004"), ("E", "DEV-E0008"), ("F", "DEV-F0006"), ("G", None)):
        for i, (m, amt) in enumerate((("MRC-GROC-002", "54.10"), ("MRC-FUEL-003", "41.75"), ("MRC-STRM-004", "15.99"), ("MRC-GROC-002", "72.30"))):
            n += 1
            txn(_t("H", n), ACCT[key], m, dev, amt, now - timedelta(days=60 - i * 12, hours=ord(key) % 7))

    # Historical suspicious activity (14 → 3 days ago)
    h1 = txn(_t("S", 1), ACCT["A"], "MRC-TRVL-007", "DEV-A0001", "1240.00", now - timedelta(days=13, hours=4), "CARD_NOT_PRESENT", ip="GB")
    h2a = txn(_t("S", 2), ACCT["B"], "MRC-ELEC-001", "DEV-B0002", "1499.00", now - timedelta(days=9, hours=1), "CARD_NOT_PRESENT", ip="RO")
    h2b = txn(_t("S", 3), ACCT["B"], "MRC-ELEC-001", "DEV-B0002", "1180.00", now - timedelta(days=9, hours=1) + timedelta(minutes=2),
              "CARD_NOT_PRESENT", ip="RO")
    h3 = txn(_t("S", 4), ACCT["C"], "MRC-JEWL-005", "DEV-C0003", "2350.00", now - timedelta(days=6, hours=3), "CARD_NOT_PRESENT")
    h4 = txn(_t("S", 5), ACCT["F"], "MRC-STRM-004", "DEV-F0006", "89.99", now - timedelta(days=4, hours=6), "CARD_NOT_PRESENT", ip="IE")
    h5 = txn(_t("S", 6), ACCT["D"], "MRC-FUEL-003", "DEV-D0004", "120.00", now - timedelta(days=3, hours=2))

    # Live suspicious activity (today) — processed by the agent workflow at seed time
    base = now - timedelta(minutes=50)
    d1 = txn(_t("L", 1), ACCT["D"], "MRC-JEWL-005", "DEV-D0005", "780.00", base, "CARD_NOT_PRESENT", "AUTHORIZED")
    d2 = txn(_t("L", 2), ACCT["D"], "MRC-JEWL-005", "DEV-D0005", "655.00", base + timedelta(minutes=1, seconds=40), "CARD_NOT_PRESENT", "AUTHORIZED")
    d3 = txn(_t("L", 3), ACCT["D"], "MRC-JEWL-005", "DEV-D0005", "910.00", base + timedelta(minutes=3, seconds=5), "CARD_NOT_PRESENT", "AUTHORIZED")
    e1 = txn(_t("L", 4), ACCT["E"], "MRC-UNKN-998", None, "433.00", now - timedelta(minutes=40), "CARD_NOT_PRESENT", "AUTHORIZED", ip="NL")
    f1 = txn(_t("L", 5), ACCT["F"], "MRC-GROC-002", "DEV-F0006", "58.40", now - timedelta(minutes=30))
    g1 = txn(_t("L", 6), ACCT["G"], "MRC-GIFT-006", "DEV-G0007", "250.00", now - timedelta(minutes=20), "CARD_NOT_PRESENT", "AUTHORIZED")
    g2 = txn(_t("L", 7), ACCT["G"], "MRC-GIFT-006", "DEV-G0007", "250.00", now - timedelta(minutes=18), "CARD_NOT_PRESENT", "AUTHORIZED")
    await session.flush()

    alerts: list[RiskAlert] = []

    def alert(t: Transaction, rule: str, sev: str, signals: list[str], desc: str, at: datetime | None = None,
              status: str = AlertInvestigationStatus.QUEUED.value, source: str = "risk_engine") -> RiskAlert:
        eid = uuid.uuid4()
        a = RiskAlert(event_id=eid, alert_ref=f"ALT-{eid.hex[:10].upper()}", source=source, event_type="transaction.risk_alert",
                      schema_version="1.0", transaction_id=t.id, transaction_ref=t.transaction_ref, account_token=t.account_token,
                      rule_code=rule, rule_description=desc, severity=sev, risk_signals=signals, occurred_at=at or t.occurred_at,
                      received_at=(at or t.occurred_at) + timedelta(seconds=20), investigation_status=status,
                      correlation_status=CorrelationStatus.PENDING.value)
        session.add(a)
        alerts.append(a)
        return a

    # Historical alerts (already cased)
    hist = [
        (alert(h1, "FOREIGN_IP_HIGH_VALUE", "MEDIUM", ["geo_mismatch", "high_amount"], "High-value travel purchase from foreign IP",
               status="CASED"), [h1]),
        (alert(h2a, "HIGH_VALUE_ELECTRONICS", "HIGH", ["high_amount", "new_device"], "High-value electronics on new device", status="CASED"),
         [h2a, h2b]),
        (alert(h3, "HIGH_RISK_MCC", "HIGH", ["high_amount"], "Jewelry purchase above profile", status="CASED"), [h3]),
        (alert(h4, "GEO_VELOCITY_SOFT", "LOW", ["geo_mismatch"], "Streaming payment from IE IP", status="CASED"), [h4]),
        (alert(h5, "AMOUNT_SPIKE", "LOW", ["high_amount"], "Fuel amount above median", status="CASED"), [h5]),
    ]
    h2_extra = alert(h2b, "VELOCITY_3_IN_5M", "HIGH", ["velocity"], "Second high-value payment within 2 minutes", status="CASED")
    h3_extra = alert(h3, "NEW_MERCHANT", "LOW", ["new_merchant"], "First purchase at merchant", status="CASED")
    h1_extra = alert(h1, "CNP_HIGH_VALUE", "MEDIUM", ["high_amount"], "Card-not-present above threshold", status="CASED")
    hist_extras = {1: [h2_extra], 2: [h3_extra], 0: [h1_extra]}

    # Live alerts
    alert(d1, "HIGH_RISK_MCC", "HIGH", ["high_amount", "jewelry_mcc"], "Jewelry purchase above profile")
    alert(d2, "VELOCITY_3_IN_5M", "HIGH", ["velocity"], "Payment velocity threshold exceeded")
    alert(d3, "NEW_DEVICE_SIGNAL", "HIGH", ["new_device", "velocity"], "Payment from device first seen < 24h ago")
    alert(d1, "HIGH_RISK_MCC", "HIGH", ["high_amount"], "Jewelry purchase above profile (re-sent)", at=d1.occurred_at + timedelta(seconds=30))
    alert(e1, "UNUSUAL_MERCHANT", "MEDIUM", ["new_merchant", "geo_mismatch"], "Payment at merchant outside customer profile")
    alert(f1, "GEO_VELOCITY_SOFT", "LOW", [], "Low-confidence location signal")
    alert(g1, "GIFT_CARD_BURST", "HIGH", ["gift_cards"], "Gift card purchase burst")
    alert(g2, "GIFT_CARD_BURST", "HIGH", ["gift_cards", "velocity"], "Gift card purchase burst")
    await session.flush()

    # Historical cases with analyst dispositions
    dispositions = [
        ("FALSE_POSITIVE", CaseStatus.VERIFIED, 35, "MEDIUM", "Customer confirmed travel booking via verified channel.", "analyst@finflow.demo"),
        ("CONFIRMED_SUSPICIOUS", CaseStatus.VERIFIED, 80, "HIGH", "Device linked to prior compromised accounts; card reissue handled by issuer team.",
         "analyst2@finflow.demo"),
        ("ESCALATED", CaseStatus.ESCALATED, 45, "MEDIUM", "Pattern consistent with merchant-side issue; escalated to supervisor.", "analyst@finflow.demo"),
        ("FALSE_POSITIVE", CaseStatus.VERIFIED, 10, "LOW", "Known subscription renewal.", "analyst2@finflow.demo"),
        ("NEEDS_FURTHER_INVESTIGATION", CaseStatus.AWAITING_APPROVAL, 20, "LOW", "Awaiting customer callback.", "analyst@finflow.demo"),
    ]
    for i, ((a, ts), (disp, status, score_, level, note, who)) in enumerate(zip(hist, dispositions, strict=True)):
        group = [a, *hist_extras.get(i, [])]
        created = a.occurred_at + timedelta(minutes=3)
        corr = uuid.uuid4()
        case = InvestigationCase(
            case_ref=f"CASE-{created:%Y%m%d}-H{i + 1:05d}", idempotency_key=f"case:v1:{a.account_token}:{a.event_id}", correlation_id=corr,
            correlation_key=f"acct:{a.account_token}", account_token=a.account_token, status=status.value,
            priority={"LOW": "LOW", "MEDIUM": "MEDIUM", "HIGH": "HIGH"}[level], risk_score=score_, risk_level=level,
            evidence_completeness=Decimal("1.00"), is_evidence_complete=True,
            total_amount=sum((t.amount for t in ts), Decimal("0")), primary_transaction_ref=ts[0].transaction_ref,
            window_start=min(x.occurred_at for x in group), window_end=max(x.occurred_at for x in group),
            summary=f"Historical synthetic case. Analyst disposition: {disp.replace('_', ' ').lower()}.",
            assigned_to_id=users[who].id, disposition=disp, disposition_note=note, disposition_by_id=users[who].id,
            disposition_at=created + timedelta(hours=5), policy_version="policy-2026.11-v1", verification_status="PASSED",
            is_historical=True, investigation_started_at=created, investigation_completed_at=created + timedelta(seconds=42 + i * 9),
            status_history=[{"status": s, "at": (created + timedelta(seconds=k * 10)).isoformat(), "by": "seed", "note": None}
                            for k, s in enumerate(["RECEIVED", "VALIDATED", "PLANNED", "AWAITING_APPROVAL", "EXECUTING", status.value])],
            created_at=created, updated_at=created + timedelta(hours=5),
        )
        session.add(case)
        await session.flush()
        for x in group:
            x.case_id = case.id
            x.correlation_id = corr
            x.correlation_key = case.correlation_key
            x.correlation_status = CorrelationStatus.CORRELATED.value
        for t in ts:
            session.add(Evidence(evidence_ref=f"EV-TXN-{t.transaction_ref}", case_id=case.id, evidence_type="TRANSACTION",
                                 source_system="transaction_api", source_record_id=t.transaction_ref,
                                 description=f"USD {t.amount} payment at {t.merchant_ref}",
                                 facts={"transaction_ref": t.transaction_ref, "amount": str(t.amount), "merchant_ref": t.merchant_ref},
                                 observed_at=t.occurred_at, completeness=Decimal("1.00"), transaction_ref=t.transaction_ref,
                                 retrieval_status="RETRIEVED"))
        session.add(RiskAnalysis(case_id=case.id, version=1, risk_score=score_, risk_level=level, rule_set_version="rules-2026.11-v1",
                                 indicators=[], verified_facts=[], ai_summary=case.summary, ai_interpretations=[], hypotheses=[],
                                 missing_information=[], recommended_actions=[], security_flags=[], llm_provider="mock",
                                 llm_model="finflow-mock-explainer-v1", llm_output_valid=True, created_at=created))
    await session.commit()
    return {"users": len(USERS), "merchants": len(DEMO_MERCHANTS) + 1, "devices": 8, "transactions": len(txns), "alerts": len(alerts),
            "historical_cases": len(hist)}
