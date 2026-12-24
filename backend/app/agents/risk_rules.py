"""Deterministic, versioned risk rules. The LLM never computes or alters these scores."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from app.policies.risk_policy import BUILT_IN_VERSION, RiskParameters
from app.schemas.agents import EvidenceRecord, RiskIndicator

RULE_SET_VERSION = BUILT_IN_VERSION
DEFAULTS = RiskParameters()


def risk_level_for(score: int, p: RiskParameters = DEFAULTS) -> str:
    if score >= p.critical_from:
        return "CRITICAL"
    if score >= p.high_from:
        return "HIGH"
    if score >= p.medium_from:
        return "MEDIUM"
    return "LOW"


def priority_for(level: str, complete: bool) -> str:
    return {"CRITICAL": "CRITICAL", "HIGH": "HIGH", "MEDIUM": "MEDIUM", "LOW": "LOW"}[level] if complete or level != "LOW" else "MEDIUM"


def _ind(code: str, name: str, triggered: bool, threshold: str, observed: str | None, explanation: str,
         refs: list[str], available: bool = True) -> RiskIndicator:
    return RiskIndicator(code=code, name=name, triggered=triggered and available, weight=0,
                         score_contribution=0, threshold=threshold,
                         observed_value=observed, explanation=explanation, evidence_refs=refs, data_available=available)


def evaluate_rules(records: list[EvidenceRecord], alert_count: int, p: RiskParameters = DEFAULTS) -> list[RiskIndicator]:
    out = _evaluate(records, alert_count, p)
    for i in out:
        i.weight = p.weights[i.code]  # type: ignore[index]
        i.score_contribution = i.weight if i.triggered else 0
    return out


def _evaluate(records: list[EvidenceRecord], alert_count: int, p: RiskParameters) -> list[RiskIndicator]:
    window = timedelta(minutes=p.velocity_window_minutes)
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
        win = [x for x in times[i:] if x[0] - times[i][0] <= window]
        if len(win) > len(best):
            best = win
    span = (best[-1][0] - best[0][0]).total_seconds() / 60 if len(best) > 1 else 0
    trig = len(best) >= p.velocity_min_count
    out.append(_ind("VELOCITY_BURST", "Multiple payments in a short period", trig,
                    f">= {p.velocity_min_count} payments within {p.velocity_window_minutes} minutes",
                    f"{len(best)} payment(s) within {span:.1f} minute(s)" if txns else None,
                    (f"{len(best)} payments on the same tokenized account occurred within {span:.1f} minutes, meeting the velocity threshold."
                     if trig else f"Only {len(best)} payment(s) fell within any {p.velocity_window_minutes}-minute window."),
                    [r for _, r in best] if trig else [t.evidence_ref for t in txns], available=bool(txns)))

    # 2. New device — two separate conditions, each only when its data exists:
    #    (a) the device was first seen < p.new_device_hours before the first payment (device intel), or
    #    (b) the device does not appear in the account's 90-day history (only if history was actually RETRIEVED;
    #        a failed/empty history must not make every device look new).
    hist_ok = history is not None and history.retrieval_status == "RETRIEVED"
    known = set(history.facts.get("known_device_refs") or []) if hist_ok else set()
    young = [d for d in devices if not d.facts.get("is_trusted")
             and d.facts.get("device_age_hours_at_first_txn") is not None
             and d.facts["device_age_hours_at_first_txn"] < p.new_device_hours]
    unseen = [d for d in devices if not d.facts.get("is_trusted") and hist_ok and d.facts.get("device_ref") not in known]
    new_devs = list({d.evidence_ref: d for d in [*young, *unseen]}.values())
    reasons = []
    if young:
        reasons.append("Device " + ", ".join(f"{d.facts['device_ref']} ({d.facts['device_age_hours_at_first_txn']}h old)" for d in young)
                       + f" was first observed less than {p.new_device_hours} hours before these payments")
    if unseen:
        reasons.append("Device " + ", ".join(d.facts["device_ref"] for d in unseen) + " does not appear in the account's 90-day history")
    if new_devs:
        expl = "; ".join(reasons) + ", and is not a trusted device for this account."
    elif devices and not hist_ok:
        expl = "Observed devices are not newly seen; account history was unavailable, so device familiarity could not be checked."
    else:
        expl = "All observed devices are established for this account."
    out.append(_ind("NEW_DEVICE", "New or untrusted device", bool(new_devs),
                    f"device first seen < {p.new_device_hours}h before payment, or not in 90-day history, and not trusted",
                    ", ".join(f"{d.facts['device_ref']} ({d.facts.get('device_age_hours_at_first_txn')}h old)" for d in (new_devs or devices)) or None,
                    expl,
                    [d.evidence_ref for d in (new_devs or devices)] + ([history.evidence_ref] if hist_ok and (unseen or not new_devs) else []),
                    available=bool(devices)))

    # 3. Amount anomaly
    median = Decimal(history.facts["median_amount"]) if history and history.facts.get("median_amount") else None
    max_txn = max((Decimal(t.facts["amount"]) for t in txns), default=None)
    avail = median is not None and max_txn is not None
    trig = bool(avail and max_txn >= p.amount_floor and max_txn >= median * p.amount_multiplier)  # type: ignore[operator]
    out.append(_ind("AMOUNT_ANOMALY", "Unusual transaction amount", trig,
                    f">= {p.amount_multiplier}x 90-day median and >= {p.amount_floor} {p.currency}",
                    f"max {max_txn} vs median {median}" if avail else (f"max {max_txn}; no baseline" if max_txn else None),
                    (f"The largest payment ({max_txn} {p.currency}) is {(max_txn / median):.1f}x the account's 90-day median ({median} {p.currency})." if trig and median
                     else ("Payment amounts are within the account's normal range." if avail else
                           "No spending baseline is available, so amount anomaly could not be evaluated.")),
                    [r for r in ([history.evidence_ref] if history else []) + [t.evidence_ref for t in txns]], available=avail))

    # 4. Merchant category
    risky = [m for m in merchants if m.facts.get("mcc") in p.high_risk_mccs or m.facts.get("risk_tier") == "HIGH"]
    out.append(_ind("HIGH_RISK_MCC", "Higher-risk merchant category", bool(risky),
                    "MCC in " + ", ".join(sorted(p.high_risk_mccs)) + " or merchant risk tier HIGH",
                    ", ".join(f"{m.facts['name']} (MCC {m.facts['mcc']})" for m in merchants) or None,
                    ("Merchant category " + ", ".join(f"{m.facts['mcc']} ({p.high_risk_mccs.get(m.facts['mcc'], m.facts['category'])})" for m in risky) +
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
    geo_avail = any(dev_geo.get(t.facts.get("device_ref")) and t.facts.get("ip_country") for t in txns)
    out.append(_ind("GEO_MISMATCH", "Location mismatch", bool(mism), "payment IP country differs from device country",
                    ", ".join(f"{t.facts['transaction_ref']}: IP {t.facts['ip_country']} vs device {dev_geo[t.facts['device_ref']]}" for t in mism) or None,
                    ("Payment IP geolocation differs from the device's registered country." if mism else "IP and device locations are consistent."),
                    [t.evidence_ref for t in mism], available=geo_avail))

    # 7. Correlated alerts
    out.append(_ind("CORRELATED_ALERTS", "Multiple correlated alerts", alert_count >= 2, ">= 2 alerts correlated into this case",
                    f"{alert_count} alert(s)", f"{alert_count} alert(s) were correlated for this account within the configured window.",
                    [t.evidence_ref for t in txns]))

    # 8-10. Facts only the raw transaction feed supplies. They are listed only when a source supplied them, so a case
    # from a source that never sends them is not shown as having evidence gaps.
    stated = [t for t in txns if t.facts.get("reported_unauthorized") is not None]
    if stated:
        rep = [t for t in stated if t.facts["reported_unauthorized"]]
        out.append(_ind("CUSTOMER_REPORT", "Customer reported the payment as unauthorised", bool(rep), "any payment reported by the customer",
                        f"{len(rep)} of {len(txns)} payment(s) reported",
                        ("The customer reported " + ", ".join(t.facts["transaction_ref"] for t in rep) + " as not authorised. This is a claim "
                         "to investigate, not a finding." if rep else "The customer has not reported these payments."),
                        [t.evidence_ref for t in (rep or stated)]))
    authed = [t for t in txns if t.facts.get("authentication_result")]
    if authed:
        failed = [t for t in authed if t.facts["authentication_result"] == "FAILED"]
        out.append(_ind("AUTH_FAILED", "Failed payment authentication", bool(failed), "any payment with a failed authentication result",
                        f"{len(failed)} of {len(authed)} failed",
                        (f"Authentication failed on {len(failed)} payment(s)." if failed else "Authentication passed where a result was supplied."),
                        [t.evidence_ref for t in (failed or authed)]))
    counted = [d for d in devices if d.facts.get("accounts_on_device_30d") is not None]
    if counted:
        shared = [d for d in counted if d.facts["accounts_on_device_30d"] >= p.shared_device_accounts]
        out.append(_ind("SHARED_DEVICE", "Device used by several accounts", bool(shared),
                        f">= {p.shared_device_accounts} accounts paying from one device in 30 days",
                        ", ".join(f"{d.facts['device_ref']}: {d.facts['accounts_on_device_30d']} account(s)" for d in counted),
                        ("One device was used to pay from several accounts, which can indicate card testing or account takeover, or a shared "
                         "household or business device." if shared else "No device was shared by an unusual number of accounts."),
                        [d.evidence_ref for d in (shared or counted)]))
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
