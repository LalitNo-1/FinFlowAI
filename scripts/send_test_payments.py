#!/usr/bin/env python3
"""Send made-up payments to a FinFlow deployment to prove feed -> queue -> agents works.

    python3 scripts/send_test_payments.py https://<console address>

Asks for a transaction feed credential (Connectors > Transaction feed) without showing it. Sends eight past payments as
history, then three unusual ones. The records are labelled TEST and stay in the database and audit trail.
"""
import getpass
import json
import sys
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta


def main() -> int:
    if len(sys.argv) != 2 or not sys.argv[1].startswith(("https://", "http://localhost")):
        print(__doc__)
        return 2
    url = sys.argv[1].rstrip("/") + "/api/v1/feed/transactions"
    token = getpass.getpass("Feed credential (hidden): ").strip()
    run, now = uuid.uuid4().hex[:8].upper(), datetime.now(UTC)

    def payment(at: datetime, amount: str, device: str, merchant: str) -> dict:
        return {"event_id": str(uuid.uuid4()), "transaction_ref": f"TXN-TEST-{uuid.uuid4().hex[:10].upper()}",
                "account_token": f"tok_test{run.lower()}", "occurred_at": at.isoformat(), "amount": amount, "currency": "USD",
                "merchant_ref": f"MRC-TEST-{merchant}", "device_ref": f"DEV-TEST-{run}-{device}", "ip_country": "US",
                "merchant": {"name": f"TEST {merchant.title()} Shop", "category": merchant.title(), "mcc": "5732", "country": "US"},
                "device": {"device_type": "Laptop", "os": "Linux", "country": "US"}}

    def send(events: list[dict], backfill: bool) -> dict:
        req = urllib.request.Request(url, method="POST", data=json.dumps({"events": events, "backfill": backfill}).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)

    try:
        old = send([payment(now - timedelta(days=60 - 5 * i), "40.00", "OLD", "GROCERY") for i in range(8)], True)
        new = send([payment(now - timedelta(minutes=6 - 2 * i), "470.00", "NEW", "ELECTRONICS") for i in range(3)], False)
    except urllib.error.HTTPError as e:
        print(f"FinFlow refused the request ({e.code}): {e.read()[:300].decode(errors='replace')}")
        return 1
    except urllib.error.URLError as e:
        print(f"Could not reach FinFlow: {e.reason}")
        return 1
    raised = sum(r["alert_raised"] for r in new["results"])
    print(f"History accepted: {old['accepted']} of 8\nUnusual payments accepted: {new['accepted']} of 3\nPayments that raised an alert: {raised}")
    ok = old["accepted"] == 8 and new["accepted"] == 3 and raised > 0
    print("Now open Investigations: one case for this test should appear." if ok else "Not as expected.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
