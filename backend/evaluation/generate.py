"""Writes evaluation/transactions.csv: synthetic, labelled card payments. Deterministic (fixed seed).

Hard cases are included on purpose: fraud that looks normal (should be missed unless the customer reports it) and
honest behaviour that looks suspicious (should cause some false alarms). A set with neither would flatter the rules.
"""
from __future__ import annotations

import csv
import random
from pathlib import Path

OUT = Path(__file__).with_name("transactions.csv")
FIELDS = ["minute", "transaction_ref", "account_token", "device_ref", "device_country", "merchant_ref", "mcc", "amount", "ip_country",
          "authentication_result", "reported_later", "phase", "label", "pattern", "incident"]
MCCS = {"5411": "MRC-GROC-1", "5814": "MRC-FOOD-1", "5732": "MRC-ELEC-1", "5651": "MRC-CLTH-1", "4121": "MRC-TAXI-1", "5944": "MRC-JEWL-1"}


def build() -> list[dict[str, object]]:
    rng = random.Random(20261223)
    rows: list[dict[str, object]] = []
    n_inc = 0

    def add(minute: float, acct: int, amount: float, mcc: str, *, device: str | None = None, country: str = "US", ip: str = "US", auth: str = "PASSED",
            reported: bool = False, phase: str = "live", label: str = "legit", pattern: str = "normal", incident: str = "") -> None:
        rows.append({"minute": round(minute, 2), "transaction_ref": f"TXN-EV{len(rows):05d}", "account_token": f"tok_eval{acct:06d}",
                     "device_ref": device or f"DEV-EVHOME{acct:03d}", "device_country": country, "merchant_ref": MCCS[mcc], "mcc": mcc,
                     "amount": f"{amount:.2f}", "ip_country": ip, "authentication_result": auth, "reported_later": int(reported),
                     "phase": phase, "label": label, "pattern": pattern, "incident": incident})

    def incident(pattern: str, label: str) -> dict[str, str]:
        nonlocal n_inc
        n_inc += 1
        return {"pattern": pattern, "label": label, "incident": f"I{n_inc:03d}"}

    everyday = ["5411", "5814", "5651", "4121"]
    accounts = 70
    for a in range(accounts):  # 60 days of history
        for _ in range(12):
            add(-rng.uniform(1, 60) * 1440, a, rng.uniform(8, 95), rng.choice(everyday), phase="history")
    live = 5 * 1440
    for a in range(accounts):  # ordinary payments during the live period
        for _ in range(4):
            add(rng.uniform(0, live), a, rng.uniform(8, 110), rng.choice(everyday))

    ids = iter(range(accounts))
    at = lambda: rng.uniform(0, live)  # noqa: E731
    for k in range(6):
        a, t, inc = next(ids), at(), incident("takeover_burst", "fraud")
        for j in range(rng.choice([3, 4])):
            add(t + j * rng.uniform(0.4, 1.1), a, rng.uniform(120, 900), "5732", device=f"DEV-EVTKO{k}", **inc)
    for k in range(5):
        add(at(), next(ids), rng.uniform(450, 1900), rng.choice(["5732", "5944"]), device=f"DEV-EVBIG{k}", **incident("single_large_new_device", "fraud"))
    for k in range(2):
        t, inc = at(), incident("card_testing_ring", "fraud")
        for j in range(5):
            add(t + j * 3, next(ids), rng.uniform(1, 6), "5814", device=f"DEV-EVRING{k}", **inc)
    for k in range(3):
        a, t, inc = next(ids), at(), incident("failed_auth_new_device", "fraud")
        add(t, a, 60, "5651", device=f"DEV-EVAUTH{k}", auth="FAILED", **inc)
        add(t + 2, a, 60, "5651", device=f"DEV-EVAUTH{k}", **inc)
    for k in range(6):
        add(at(), next(ids), rng.uniform(40, 150), rng.choice(everyday), reported=k < 3, **incident("looks_normal", "fraud"))

    for k in range(8):
        add(at(), next(ids), rng.uniform(10, 90), "5411", device=f"DEV-EVNEW{k}", **incident("new_phone", "legit"))
    for _ in range(8):
        add(at(), next(ids), rng.uniform(400, 1500), rng.choice(["5732", "5944"]), **incident("planned_large_purchase", "legit"))
    for k in range(3):
        add(at(), next(ids), rng.uniform(400, 900), "5732", device=f"DEV-EVNWB{k}", **incident("new_phone_large_purchase", "legit"))
    for k in range(6):
        a, t, inc = next(ids), at(), incident("quick_shopping_session" if k < 4 else "quick_session_with_large_item", "legit")
        for j in range(3):
            add(t + j * 1.4, a, 520 if k >= 4 and j == 2 else rng.uniform(10, 70), "5651", **inc)
    for k in range(4):
        members, t, inc = (3 if k == 3 else 2), at(), incident("family_tablet", "legit")
        for j in range(members):
            add(t + j * 200, next(ids), rng.uniform(10, 60), "5814", device=f"DEV-EVFAM{k}", **inc)
    for _ in range(5):
        add(at(), next(ids), rng.uniform(15, 90), "5814", ip="FR", **incident("travelling", "legit"))
    return sorted(rows, key=lambda r: float(str(r["minute"])))


if __name__ == "__main__":
    data = build()
    with OUT.open("w", newline="") as fh:
        w = csv.DictWriter(fh, FIELDS)
        w.writeheader()
        w.writerows(data)
    print(f"{len(data)} rows -> {OUT}")
