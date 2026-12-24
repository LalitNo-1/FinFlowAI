"""Measures the raw-transaction rules on a labelled file, end to end: feed → signals → alerts → agents → cases.

  python -m evaluation.run [--file evaluation/transactions.csv] [--json]

Uses a throwaway SQLite database and the offline mock model; it never touches the configured database.
Synthetic results show how the rules behave. They do not predict accuracy on real customers.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import tempfile
import uuid
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from typing import Any


async def evaluate(rows: list[dict[str, str]]) -> dict[str, Any]:
    from sqlalchemy import select

    from app.database import session as db
    from app.database.base import utcnow
    from app.models import Base, IntegrationClient, InvestigationCase, RiskAlert
    from app.policies.risk_policy import active_policy
    from app.services import transaction_feed as feed

    engine = db.get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = db.get_session_factory()
    async with sf() as s:
        client = IntegrationClient(name="evaluation", token_hash="-")
        s.add(client)
        await s.commit()
        version = (await active_policy(s)).version
    start = utcnow() - timedelta(minutes=max(float(r["minute"]) for r in rows) + 5)

    def event(r: dict[str, str]) -> dict[str, Any]:
        return {"event_id": str(uuid.uuid5(uuid.NAMESPACE_OID, r["transaction_ref"])), "transaction_ref": r["transaction_ref"],
                "account_token": r["account_token"], "occurred_at": (start + timedelta(minutes=float(r["minute"]))).isoformat(),
                "amount": r["amount"], "currency": "USD", "merchant_ref": r["merchant_ref"],
                "merchant": {"name": r["merchant_ref"], "category": "Synthetic", "mcc": r["mcc"], "country": "US"},
                "device_ref": r["device_ref"] or None, "device": {"country": r["device_country"] or None}, "ip_country": r["ip_country"] or None,
                "authentication_result": r["authentication_result"] or None}

    for phase in ("history", "live"):
        part = [r for r in rows if r["phase"] == phase]
        for i in range(0, len(part), feed.MAX_BATCH):
            res = await feed.ingest_batch(sf, client, [event(r) for r in part[i:i + feed.MAX_BATCH]], backfill=phase == "history")
            bad = [x for x in res if x.status != "accepted"]
            if bad:
                raise SystemExit(f"{len(bad)} rows not accepted, first: {bad[0]}")

    live = [r for r in rows if r["phase"] == "live"]

    async def flagged() -> set[str]:
        async with sf() as s:
            return set((await s.execute(select(RiskAlert.transaction_ref))).scalars().all())

    before_reports = await flagged()
    for r in live:
        if r["reported_later"] == "1":
            await feed.report_unauthorized(sf, client, r["transaction_ref"])
    after = await flagged()

    def score(hit: set[str]) -> dict[str, Any]:
        tp = sum(r["label"] == "fraud" and r["transaction_ref"] in hit for r in live)
        fp = sum(r["label"] == "legit" and r["transaction_ref"] in hit for r in live)
        fraud = sum(r["label"] == "fraud" for r in live)
        legit = len(live) - fraud
        return {"true_positives": tp, "false_positives": fp, "missed_fraud": fraud - tp, "correctly_ignored": legit - fp,
                "precision": round(tp / (tp + fp), 3) if tp + fp else None, "recall": round(tp / fraud, 3) if fraud else None,
                "false_positive_rate": round(fp / legit, 3) if legit else None}

    async with sf() as s:
        case_of = {ref: cid for ref, cid in (await s.execute(select(RiskAlert.transaction_ref, RiskAlert.case_id))).all()}
        n_cases = len((await s.execute(select(InvestigationCase.id))).scalars().all())
    patterns: dict[str, dict[str, int]] = defaultdict(lambda: {"payments": 0, "flagged": 0})
    groups: dict[tuple[str, str], set[Any]] = defaultdict(set)
    for r in live:
        p = patterns[f"{r['label']}: {r['pattern']}"]
        p["payments"] += 1
        p["flagged"] += r["transaction_ref"] in after
        if r["incident"] and r["transaction_ref"] in after:
            groups[(r["incident"], r["account_token"])].add(case_of[r["transaction_ref"]])
    await db.dispose_engine()
    return {"rule_set_version": version, "live_payments": len(live), "rules_only": score(before_reports),
            "with_customer_reports": score(after), "cases": n_cases,
            "incidents_split_across_cases": sum(len(c) > 1 for c in groups.values()), "patterns": dict(sorted(patterns.items()))}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", type=Path, default=Path(__file__).with_name("transactions.csv"))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    with args.file.open() as fh:
        rows = list(csv.DictReader(fh))
    with tempfile.TemporaryDirectory() as tmp:
        # Set before the app is imported, so a configured database, model or queue is never used.
        os.environ.update({"DATABASE_URL": f"sqlite+aiosqlite:///{tmp}/evaluation.db", "CHECKPOINTER": "memory", "PROCESS_INLINE": "true",
                           "LLM_PROVIDER": "mock", "FINFLOW_PROFILE": "local", "ENVIRONMENT": "local", "AUTH_MODE": "local", "LOG_LEVEL": "ERROR"})
        out = asyncio.run(evaluate(rows))
    if args.json:
        print(json.dumps(out, indent=2))
        return
    print(f"Rules {out['rule_set_version']} on {out['live_payments']} labelled synthetic payments\n")
    for name, key in (("Rules only", "rules_only"), ("After customer reports", "with_customer_reports")):
        m = out[key]
        pct = {k: "n/a" if m[k] is None else f"{m[k]:.1%}" for k in ("precision", "recall", "false_positive_rate")}
        print(f"{name}: precision {pct['precision']}, recall {pct['recall']}, false-positive rate {pct['false_positive_rate']} "
              f"(caught {m['true_positives']}, missed {m['missed_fraud']}, false alarms {m['false_positives']})")
    print(f"Cases opened: {out['cases']}; incidents split across cases: {out['incidents_split_across_cases']}\n")
    for k, v in out["patterns"].items():
        print(f"  {k:<42} {v['flagged']:>3} of {v['payments']:>3} flagged")


if __name__ == "__main__":
    main()
