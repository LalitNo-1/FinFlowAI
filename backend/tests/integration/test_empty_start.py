"""Demo mode is off by default: no synthetic scenarios, and real accounts get their password at a prompt."""
from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import delete, func, select

from app import manage_users
from app.connectors.base import CONNECTOR_CATALOG, register_connectors
from app.core.config import Settings, get_settings
from app.core.security import verify_password
from app.models import AuditLog, ConnectorStatus, User


def test_demo_mode_is_off_by_default(monkeypatch: Any) -> None:
    monkeypatch.delenv("SEED_ON_START")
    assert Settings(_env_file=None).seed_on_start is False


async def test_scenarios_are_unavailable_without_demo_mode(client: Any, admin: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(get_settings(), "seed_on_start", False)
    assert (await client.get("/api/v1/alerts/scenarios", headers=admin)).json() == []
    r = await client.post("/api/v1/alerts/replay", json={"scenario": "electronics_890"}, headers=admin)
    assert r.status_code == 422


async def test_add_user_with_prompted_password(sf: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(manage_users.getpass, "getpass", lambda _: "a long test password")
    args = manage_users.parser().parse_args(["add", "--email", "New@bank.example", "--name", "New", "--role", "ADMIN", "--password"])
    async with sf() as db:
        await manage_users.run(args, db, None)
    async with sf() as db:
        user = (await db.execute(select(User).where(User.email == "new@bank.example"))).scalar_one()
        assert verify_password("a long test password", user.hashed_password)
        logs = (await db.execute(select(AuditLog).where(AuditLog.entity_id == str(user.id)))).scalars().all()
        assert logs and "a long test password" not in str([x.new_state for x in logs])


@pytest.mark.parametrize("answers", [["short"], ["long enough password", "a different password"], ["é" * 40]])
def test_weak_or_mismatched_passwords_are_refused(answers: list[str], monkeypatch: Any) -> None:
    it = iter(answers)
    monkeypatch.setattr(manage_users.getpass, "getpass", lambda _: next(it))
    with pytest.raises(SystemExit):
        manage_users.ask_password()


async def test_connectors_exist_without_demo_data(sf: Any) -> None:
    async with sf() as db:
        await db.execute(delete(ConnectorStatus))
        await db.commit()
        await register_connectors(db)
        await register_connectors(db)  # idempotent
        assert (await db.execute(select(func.count()).select_from(ConnectorStatus))).scalar_one() == len(CONNECTOR_CATALOG)
