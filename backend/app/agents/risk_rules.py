"""Deterministic, versioned risk rules. The LLM never computes or alters these scores."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from app.schemas.agents import EvidenceRecord, RiskIndicator

RULE_SET_VERSION = "rules-2026.12-v1"
HIGH_RISK_MCCS = {"5732": "Electronics stores", "5734": "Computer software stores", "5944": "Jewelry stores",
                  "6051": "Crypto / quasi-cash", "4829": "Money transfer"}

VELOCITY_WINDOW = timedelta(minutes=5)
VELOCITY_MIN_COUNT = 3
NEW_DEVICE_HOURS = 24
AMOUNT_MULTIPLIER = Decimal("3")
AMOUNT_FLOOR = Decimal("200")

WEIGHTS = {"VELOCITY_BURST": 25, "NEW_DEVICE": 20, "AMOUNT_ANOMALY": 20, "HIGH_RISK_MCC": 10,
           "PRIOR_ALERTS": 10, "GEO_MISMATCH": 10, "CORRELATED_ALERTS": 5}


def risk_level_for(score: int) -> str:
    if score >= 85:
        return "CRITICAL"
    if score >= 60:
        return "HIGH"
    if score >= 30:
        return "MEDIUM"
    return "LOW"


def priority_for(level: str, complete: bool) -> str:
    return {"CRITICAL": "CRITICAL", "HIGH": "HIGH", "MEDIUM": "MEDIUM", "LOW": "LOW"}[level] if complete or level != "LOW" else "MEDIUM"


def _ind(code: str, name: str, triggered: bool, threshold: str, observed: str | None, explanation: str,
         refs: list[str], available: bool = True) -> RiskIndicator:
    w = WEIGHTS[code]
    return RiskIndicator(code=code, name=name, triggered=triggered and available, weight=w,
                         score_contribution=w if (triggered and available) else 0, threshold=threshold,
                         observed_value=observed, explanation=explanation, evidence_refs=refs, data_available=available)


def evaluate_rules(records: list[EvidenceRecord], alert_count: int) -> list[RiskIndicator]:
    ok = [r for r in records if r.retrieval_status in ("RETRIEVED", "PARTIAL")]
    txns = [r for r in ok if r.evidence_type == "TRANSACTION"]
    merchants = [r for r in ok if r.evidence_type == "MERCHANT"]
    devices = [r for r in ok if r.evidence_type == "DEVICE"]
    history = next((r for r in ok if r.evidence_type == "ACCOUNT_HISTORY"), None)
    prior = next((r for r in ok if r.evidence_type == "PRIOR_CASE"), None)
    out: list[RiskIndicator] = []

    # 1. Velocity burst
    times = sorted((datetime.fromisoformat(t.facts["occurred_at"]), t.evidence_ref) for t in txns)
    best: list[tuple[datetime, str]] = []
    for i in range(len(times)):
        win = [x for x in times[i:] if x[0] - times[i][0] <= VELOCITY_WINDOW]
        if len(win) > len(best):
            best = win
    span = (best[-1][0] - best[0][0]).total_seconds() / 60 if len(best) > 1 else 0
    trig = len(best) >= VELOCITY_MIN_COUNT
    out.append(_ind("VELOCITY_BURST", "Multiple payments in a short period", trig,
                    f">= {VELOCITY_MIN_COUNT} payments within {int(VELOCITY_WINDOW.total_seconds() // 60)} minutes",
                    f"{len(best)} payment(s) within {span:.1f} minute(s)" if txns else None,
                    (f"{len(best)} payments on the same tokenized account occurred within {span:.1f} minutes, meeting the velocity threshold."
                     if trig else f"Only {len(best)} payment(s) fell within any {int(VELOCITY_WINDOW.total_seconds() // 60)}-minute window."),
                    [r for _, r in best] if trig else [t.evidence_ref for t in txns], available=bool(txns)))

    # 2. New device — two separate conditions, each only when its data exists:
    #    (a) the device was first seen < NEW_DEVICE_HOURS before the first payment (device intel), or
    #    (b) the device does not appear in the account's 90-day history (only if history was actually RETRIEVED;
    #        a failed/empty history must not make every device look new).
    hist_ok = history is not None and history.retrieval_status == "RETRIEVED"
    known = set(history.facts.get("known_device_refs") or []) if hist_ok else set()
    young = [d for d in devices if not d.facts.get("is_trusted")
             and d.facts.get("device_age_hours_at_first_txn") is not None
             and d.facts["device_age_hours_at_first_txn"] < NEW_DEVICE_HOURS]
    unseen = [d for d in devices if not d.facts.get("is_trusted") and hist_ok and d.facts.get("device_ref") not in known]
    new_devs = list({d.evidence_ref: d for d in [*young, *unseen]}.values())
    reasons = []
    if young:
        reasons.append("Device " + ", ".join(f"{d.facts['device_ref']} ({d.facts['device_age_hours_at_first_txn']}h old)" for d in young)
                       + f" was first observed less than {NEW_DEVICE_HOURS} hours before these payments")
    if unseen:
        reasons.append("Device " + ", ".join(d.facts["device_ref"] for d in unseen) + " does not appear in the account's 90-day history")
    if new_devs:
        expl = "; ".join(reasons) + ", and is not a trusted device for this account."
    elif devices and not hist_ok:
        expl = "Observed devices are not newly seen; account history was unavailable, so device familiarity could not be checked."
    else:
        expl = "All observed devices are established for this account."
    out.append(_ind("NEW_DEVICE", "New or untrusted device", bool(new_devs),
                    f"device first seen < {NEW_DEVICE_HOURS}h before payment, or not in 90-day history, and not trusted",
                    ", ".join(f"{d.facts['device_ref']} ({d.facts.get('device_age_hours_at_first_txn')}h old)" for d in (new_devs or devices)) or None,
                    expl,
                    [d.evidence_ref for d in (new_devs or devices)] + ([history.evidence_ref] if hist_ok and (unseen or not new_devs) else []),
                    available=bool(devices)))

    # 3. Amount anomaly
    median = Decimal(history.facts["median_amount"]) if history and history.facts.get("median_amount") else None
    max_txn = max((Decimal(t.facts["amount"]) for t in txns), default=None)
    avail = median is not None and max_txn is not None
    trig = bool(avail and max_txn >= AMOUNT_FLOOR and max_txn >= median * AMOUNT_MULTIPLIER)  # type: ignore[operator]
    out.append(_ind("AMOUNT_ANOMALY", "Unusual transaction amount", trig,
                    f">= {AMOUNT_MULTIPLIER}x 90-day median and >= {AMOUNT_FLOOR} USD",
                    f"max {max_txn} vs median {median}" if avail else (f"max {max_txn}; no baseline" if max_txn else None),
                    (f"The largest payment ({max_txn} USD) is {(max_txn / median):.1f}x the account's 90-day median ({median} USD)." if trig and median
                     else ("Payment amounts are within the account's normal range." if avail else
                           "No spending baseline is available, so amount anomaly could not be evaluated.")),
                    [r for r in ([history.evidence_ref] if history else []) + [t.evidence_ref for t in txns]], available=avail))

    # 4. Merchant category
    risky = [m for m in merchants if m.facts.get("mcc") in HIGH_RISK_MCCS or m.facts.get("risk_tier") == "HIGH"]
    out.append(_ind("HIGH_RISK_MCC", "Higher-risk merchant category", bool(risky),
                    "MCC in " + ", ".join(sorted(HIGH_RISK_MCCS)) + " or merchant risk tier HIGH",
                    ", ".join(f"{m.facts['name']} (MCC {m.facts['mcc']})" for m in merchants) or None,
                    ("Merchant category " + ", ".join(f"{m.facts['mcc']} ({HIGH_RISK_MCCS.get(m.facts['mcc'], m.facts['category'])})" for m in risky) +
                     " is frequently targeted because goods are easily resold." if risky else "Merchant categories are not in the higher-risk list."),
                    [m.evidence_ref for m in (risky or merchants)], available=bool(merchants)))

    # 5. Prior alerts / cases
    pa = (prior.facts.get("prior_alert_refs") or []) if prior else []
    pc = (prior.facts.get("prior_confirmed_suspicious") or 0) if prior else 0
    out.append(_ind("PRIOR_ALERTS", "Previous related alerts or cases", bool(pa) or pc > 0,
                    ">= 1 alert in previous 30 days or a prior case confirmed suspicious",
                    f"{len(pa)} prior alert(s); {pc} prior confirmed-suspicious case(s)" if prior else None,
                    (f"The account had {len(pa)} alert(s) in the previous 30 days and {pc} prior case(s) confirmed suspicious."
                     if (pa or pc) else "No recent prior alerts or confirmed-suspicious cases on this account."),
                    [prior.evidence_ref] if prior else [], available=prior is not None))

    # 6. Geo mismatch
    dev_geo = {d.facts["device_ref"]: d.facts.get("geo_country") for d in devices}
    mism = [t for t in txns if t.facts.get("device_ref") in dev_geo and t.facts.get("ip_country")
            and dev_geo[t.facts["device_ref"]] and t.facts["ip_country"] != dev_geo[t.facts["device_ref"]]]
    geo_avail = any(t.facts.get("device_ref") in dev_geo and t.facts.get("ip_country") for t in txns)
    out.append(_ind("GEO_MISMATCH", "Location mismatch", bool(mism), "payment IP country differs from device country",
                    ", ".join(f"{t.facts['transaction_ref']}: IP {t.facts['ip_country']} vs device {dev_geo[t.facts['device_ref']]}" for t in mism) or None,
                    ("Payment IP geolocation differs from the device's registered country." if mism else "IP and device locations are consistent."),
                    [t.evidence_ref for t in mism], available=geo_avail))

    # 7. Correlated alerts
    out.append(_ind("CORRELATED_ALERTS", "Multiple correlated alerts", alert_count >= 2, ">= 2 alerts correlated into this case",
                    f"{alert_count} alert(s)", f"{alert_count} alert(s) were correlated for this account within the configured window.",
                    [t.evidence_ref for t in txns]))
    return out


def score(indicators: list[RiskIndicator]) -> int:
    return min(100, sum(i.score_contribution for i in indicators))


def verified_facts(records: list[EvidenceRecord]) -> list[dict[str, Any]]:
    facts: list[dict[str, Any]] = []
    for r in records:
        if r.retrieval_status not in ("RETRIEVED", "PARTIAL"):
            continue
        facts.append({"statement": r.description, "source_system": r.source_system,
                      "source_record_id": r.source_record_id, "evidence_ref": r.evidence_ref})
    return facts
