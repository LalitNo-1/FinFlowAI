"""Raw transaction feed: credentials, validation, idempotency, signals, alerts and cases."""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.database.base import utcnow
from app.models import AuditLog, InvestigationCase, RiskAlert, Transaction, TransactionEvent
from app.services import transaction_feed

from .helpers import cases_for, latest_analysis

API = "/api/v1/feed"
ACCT = "tok_feed00000001"
T0 = utcnow().replace(microsecond=0) - timedelta(hours=2)


def pay(n: int, at: datetime = T0, **kw: Any) -> dict[str, Any]:
    base = {"event_id": str(uuid.uuid5(uuid.NAMESPACE_OID, f"feed{n}")), "transaction_ref": f"TXN-FEED{n:04d}", "account_token": ACCT,
            "occurred_at": at.isoformat(), "amount": "40.00", "currency": "USD", "merchant_ref": "MRC-FEED-1",
            "merchant": {"name": "Shop", "category": "Groceries", "mcc": "5411", "country": "US"}, "device_ref": "DEV-HOME1"}
    return {**base, **kw}


@pytest.fixture
async def feed(client: Any, admin: dict) -> dict[str, str]:
    r = await client.post(f"{API}/clients", json={"name": "core-banking"}, headers=admin)
    assert r.status_code == 201
    return {"Authorization": f"Bearer {r.json()['token']}"}


async def send(client: Any, feed: dict, *events: Any, backfill: bool = False) -> dict:
    r = await client.post(f"{API}/transactions", json={"events": list(events), "backfill": backfill}, headers=feed)
    assert r.status_code == 200, r.text
    return r.json()


async def history(client: Any, feed: dict, n: int = 6) -> None:
    out = await send(client, feed, *[pay(900 + i, T0 - timedelta(days=i + 1)) for i in range(n)], backfill=True)
    assert out["accepted"] == n and not any(r["alert_raised"] for r in out["results"])


async def test_credentials(client: Any, sf: Any, admin: dict, supervisor: dict, analyst: dict, feed: dict) -> None:
    assert (await client.post(f"{API}/clients", json={"name": "another"}, headers=supervisor)).status_code == 403
    body = {"events": [pay(1)]}
    for bad in (analyst, {"Authorization": "Bearer ffi_wrong"}, {}):  # people cannot use the machine endpoint
        assert (await client.post(f"{API}/transactions", json=body, headers=bad)).status_code == 401
    assert (await client.get("/api/v1/cases", headers=feed)).status_code == 401  # and the feed can do nothing else
    listed = (await client.get(f"{API}/clients", headers=admin)).json()
    assert "token" not in listed[0]
    assert (await client.post(f"{API}/clients/{listed[0]['id']}/revoke", headers=admin)).json()["is_active"] is False
    assert (await client.post(f"{API}/transactions", json=body, headers=feed)).status_code == 401
    async with sf() as s:
        actions = set((await s.execute(select(AuditLog.action))).scalars().all())
    assert {"FEED_CREDENTIAL_ISSUED", "FEED_CREDENTIAL_REVOKED", "AUTHENTICATION_REJECTED"} <= actions


@pytest.mark.parametrize("bad", [
    {"account_token": "4111111111111111"}, {"account_token": "tok_4111111111111111"}, {"card_number": "x"},
    {"transaction_ref": "TXN-4111111111111111"}, {"merchant": {"name": "4111 1111 1111 1111", "category": "x", "mcc": "5411", "country": "US"}},
    {"amount": "-1"}, {"occurred_at": "2026-12-01T10:00:00"}, {"occurred_at": (utcnow() + timedelta(days=1)).isoformat()}, {"currency": "INR"},
    {"unknown": 1}])
async def test_one_bad_record_does_not_sink_the_batch(client: Any, sf: Any, feed: dict, bad: dict) -> None:
    out = await send(client, feed, pay(1), pay(2, **bad), "not an object" and {"nonsense": True}, pay(3))
    assert [r["status"] for r in out["results"]] == ["accepted", "rejected", "rejected", "accepted"]
    async with sf() as s:
        dump = str([(a.detail, a.entity_id) for a in (await s.execute(select(AuditLog))).scalars()])
        assert (await s.execute(select(Transaction).where(Transaction.transaction_ref.like("TXN-4111%")))).first() is None
    assert "4111" not in str(out) and "4111" not in dump


async def test_replay_is_duplicate_and_changed_content_is_refused(client: Any, feed: dict) -> None:
    await send(client, feed, pay(1))
    assert (await send(client, feed, pay(1)))["duplicates"] == 1
    assert (await send(client, feed, pay(1, event_id=str(uuid.uuid4()))))["duplicates"] == 1  # same payment, new envelope
    assert (await send(client, feed, pay(1, amount="41.00")))["rejected"] == 1


async def test_late_payment_is_accepted_and_completes_a_burst(client: Any, sf: Any, feed: dict) -> None:
    await history(client, feed)
    dev = {"device_ref": "DEV-NEW9"}
    out = await send(client, feed, pay(1, T0, **dev), pay(3, T0 + timedelta(minutes=2), **dev))
    assert not any(r["alert_raised"] for r in out["results"])  # new device alone, everyday amount
    late = (await send(client, feed, pay(2, T0 + timedelta(minutes=1), **dev)))["results"][0]
    assert late["status"] == "accepted" and set(late["signals"]) == {"velocity", "new_device"} and late["alert_raised"]
    cases = await cases_for(sf, ACCT)
    assert len(cases) == 1 and str(cases[0].total_amount) == "120.00"  # one incident, one case, all three payments
    fired = {i["code"] for i in (await latest_analysis(sf, cases[0].id)).indicators if i["triggered"]}
    assert {"VELOCITY_BURST", "NEW_DEVICE", "CORRELATED_ALERTS"} <= fired


async def test_ordinary_behaviour_raises_nothing(client: Any, sf: Any, feed: dict) -> None:
    await history(client, feed)
    out = await send(client, feed, pay(1), pay(2, T0 + timedelta(hours=1), amount="900.00"), pay(3, T0 + timedelta(minutes=90), device_ref="DEV-NEWPHONE"))
    assert [r["signals"] for r in out["results"]] == [[], ["amount_anomaly"], ["new_device"]]
    assert await cases_for(sf, ACCT) == []


async def test_new_account_is_still_protected(client: Any, feed: dict) -> None:
    """One earlier payment is enough to notice a different device; an unusual amount still needs a real baseline."""
    await history(client, feed, 1)
    out = await send(client, feed, pay(1, device_ref="DEV-NEW9", authentication_result="FAILED", amount="900.00"))
    assert out["results"][0]["signals"] == ["auth_failed", "new_device"] and out["results"][0]["alert_raised"]


async def test_first_payment_reported_by_customer_can_be_confirmed(client: Any, sf: Any, feed: dict, supervisor: dict, admin: dict) -> None:
    """No history at all must not make a decision impossible."""
    await send(client, feed, pay(1))
    r = await client.post(f"{API}/transactions/TXN-FEED0001/unauthorized-report", headers=feed)
    assert r.json()["alert_raised"]
    again = (await client.post(f"{API}/transactions/TXN-FEED0001/unauthorized-report", headers=feed)).json()
    assert again["status"] == "duplicate"
    assert (await client.post(f"{API}/transactions/TXN-NOPE1/unauthorized-report", headers=feed)).status_code == 404
    (case,) = await cases_for(sf, ACCT)
    report = next(i for i in (await latest_analysis(sf, case.id)).indicators if i["code"] == "CUSTOMER_REPORT")
    assert report["triggered"] and report["score_contribution"] == 30
    p = (await client.post(f"/api/v1/cases/{case.id}/disposition", json={"disposition": "CONFIRMED_SUSPICIOUS"}, headers=supervisor)).json()
    r = await client.post(f"/api/v1/cases/{case.id}/disposition/approvals/{p['approval_id']}", json={"decision": "approve"}, headers=admin)
    assert r.json()["status"] == "VERIFIED"


async def test_shared_device_ring(client: Any, sf: Any, feed: dict) -> None:
    evs = [pay(i, T0 + timedelta(minutes=i * 20), account_token=f"tok_ring0000000{i}", device_ref="DEV-RING", amount="2.00") for i in range(1, 5)]
    out = await send(client, feed, *evs)
    assert [r["alert_raised"] for r in out["results"]] == [False, False, True, True]
    (case,) = await cases_for(sf, "tok_ring00000003")
    assert "SHARED_DEVICE" in {i["code"] for i in (await latest_analysis(sf, case.id)).indicators if i["triggered"]}


async def test_alert_survives_a_crash_after_the_payment_was_stored(client: Any, sf: Any, feed: dict, monkeypatch: Any) -> None:
    async def crash(*_: Any, **__: Any) -> int:
        raise RuntimeError("process stopped")

    real = transaction_feed.flush_outbox
    monkeypatch.setattr(transaction_feed, "flush_outbox", crash)
    with pytest.raises(RuntimeError):
        await send(client, feed, pay(1, reported_unauthorized=True))
    assert await cases_for(sf, ACCT) == []
    assert await real(sf) == 1  # what the periodic sweep does
    assert len(await cases_for(sf, ACCT)) == 1
    assert await real(sf) == 0
    async with sf() as s:
        assert not (await s.execute(select(TransactionEvent.outbox_pending))).scalar_one()


async def test_parallel_batches_see_each_others_payments(client: Any, sf: Any, feed: dict) -> None:
    if sf.kw["bind"].dialect.name == "sqlite":
        pytest.skip("per-account locking needs PostgreSQL")
    await history(client, feed)
    evs = [pay(i, T0 + timedelta(seconds=i * 20), device_ref="DEV-NEW9") for i in range(1, 7)]
    outs = await asyncio.gather(*[send(client, feed, e) for e in evs])
    assert any("velocity" in o["results"][0]["signals"] for o in outs)
    async with sf() as s:
        assert len((await s.execute(select(RiskAlert).where(RiskAlert.account_token == ACCT, RiskAlert.rule_code == "VELOCITY_BURST"))).scalars().all()) >= 5
        assert len((await s.execute(select(InvestigationCase).where(InvestigationCase.account_token == ACCT))).scalars().all()) == 1


async def test_backlog_limit_and_batch_size(client: Any, feed: dict, monkeypatch: Any) -> None:
    assert (await client.post(f"{API}/transactions", json={"events": [pay(i) for i in range(101)]}, headers=feed)).status_code == 422
    async def full(_: Any) -> None:
        raise transaction_feed.TooManyRequests("full", details={"retry_after_seconds": 60})
    monkeypatch.setattr(transaction_feed, "check_backlog", full)
    r = await client.post(f"{API}/transactions", json={"events": [pay(1)]}, headers=feed)
    assert r.status_code == 429 and r.headers["Retry-After"] == "60"
    assert get_settings().feed_max_backlog == 5000
