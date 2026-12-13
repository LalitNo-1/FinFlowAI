"""Deterministic risk rules — the LLM never computes the score."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.agents.risk_rules import evaluate_rules, risk_level_for, score
from app.schemas.agents import EvidenceRecord

T0 = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


def txn(ref: str, amount: str, secs: int, device: str | None = "DEV-NEW1", ip: str = "US") -> EvidenceRecord:
    return EvidenceRecord(evidence_ref=f"EV-TXN-{ref}", evidence_type="TRANSACTION", source_system="transaction_api", source_record_id=ref,
                          description="t", facts={"transaction_ref": ref, "amount": amount, "occurred_at": (T0 + timedelta(seconds=secs)).isoformat(),
                                                  "device_ref": device, "ip_country": ip},
                          observed_at=T0.isoformat(), completeness=1, retrieval_status="RETRIEVED")


def device(ref: str, age_h: float, trusted: bool, geo: str = "US") -> EvidenceRecord:
    return EvidenceRecord(evidence_ref=f"EV-DEV-{ref}", evidence_type="DEVICE", source_system="device_intel_api", source_record_id=ref,
                          description="d", facts={"device_ref": ref, "is_trusted": trusted, "device_age_hours_at_first_txn": age_h, "geo_country": geo},
                          observed_at=T0.isoformat(), completeness=1, retrieval_status="RETRIEVED")


def merchant(mcc: str) -> EvidenceRecord:
    return EvidenceRecord(evidence_ref="EV-MRC-X", evidence_type="MERCHANT", source_system="merchant_api", source_record_id="MRC-X",
                          description="m", facts={"name": "Synthetic", "mcc": mcc, "category": "Electronics stores", "risk_tier": "STANDARD"},
                          observed_at=T0.isoformat(), completeness=1, retrieval_status="RETRIEVED")


def history(median: str | None, known: list[str]) -> EvidenceRecord:
    return EvidenceRecord(evidence_ref="EV-HIST-x", evidence_type="ACCOUNT_HISTORY", source_system="transaction_api", source_record_id="tok",
                          description="h", facts={"median_amount": median, "known_device_refs": known},
                          observed_at=T0.isoformat(), completeness=1, retrieval_status="RETRIEVED")


def by_code(inds: list) -> dict:
    return {i.code: i for i in inds}


def test_primary_890_scenario_triggers_expected_indicators() -> None:
    recs = [txn("A", "890.00", 0), txn("B", "245.50", 110), txn("C", "129.99", 230), device("DEV-NEW1", 0.2, False),
            merchant("5732"), history("55.00", ["DEV-OLD"])]
    inds = by_code(evaluate_rules(recs, alert_count=3))
    for code in ("VELOCITY_BURST", "NEW_DEVICE", "AMOUNT_ANOMALY", "HIGH_RISK_MCC", "CORRELATED_ALERTS"):
        assert inds[code].triggered, code
    assert not inds["GEO_MISMATCH"].triggered
    assert "3 payment(s) within 3.8 minute(s)" == inds["VELOCITY_BURST"].observed_value
    s = score(list(inds.values()))
    assert s == 80 and risk_level_for(s) == "HIGH"


def test_missing_data_marks_indicators_unavailable_not_triggered() -> None:
    recs = [txn("A", "500.00", 0, device=None)]
    inds = by_code(evaluate_rules(recs, alert_count=1))
    assert not inds["NEW_DEVICE"].data_available and not inds["NEW_DEVICE"].triggered
    assert not inds["AMOUNT_ANOMALY"].data_available
    assert not inds["HIGH_RISK_MCC"].data_available
    assert score(list(inds.values())) == 0


def test_every_triggered_indicator_links_to_evidence() -> None:
    recs = [txn("A", "890.00", 0), txn("B", "245.50", 60), txn("C", "129.99", 120), device("DEV-NEW1", 1, False), merchant("5732"),
            history("40.00", [])]
    for ind in evaluate_rules(recs, alert_count=3):
        if ind.triggered:
            assert ind.evidence_refs, ind.code


def test_risk_levels() -> None:
    assert [risk_level_for(x) for x in (0, 29, 30, 59, 60, 84, 85, 100)] == ["LOW", "LOW", "MEDIUM", "MEDIUM", "HIGH", "HIGH", "CRITICAL", "CRITICAL"]
