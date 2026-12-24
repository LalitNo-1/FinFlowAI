"""Shared fixtures.

Default: each test gets a fresh SQLite database (fast, hermetic). Set TEST_DATABASE_URL to run
the same suite against PostgreSQL, e.g.
  TEST_DATABASE_URL=postgresql+asyncpg://finflow:finflow@localhost:5433/finflow_test pytest
"""
from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret")
os.environ["CHECKPOINTER"] = "memory"
os.environ["PROCESS_INLINE"] = "true"
os.environ["LLM_PROVIDER"] = "mock"
os.environ["RETRY_BACKOFF_SECONDS"] = "0"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["SEED_ON_START"] = "true"  # tests use the synthetic scenarios
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./.pytest-placeholder.db")

import httpx  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.database import session as db_session  # noqa: E402
from app.llm.provider import set_llm_provider  # noqa: E402
from app.models import Base, User  # noqa: E402
from app.orchestration import checkpoint, graph, runner  # noqa: E402
from app.seed.dataset import DEMO_PASSWORD, seed_base  # noqa: E402

PASSWORD = DEMO_PASSWORD


@pytest.fixture
async def sf(tmp_path: Any) -> AsyncIterator[Any]:
    url = os.getenv("TEST_DATABASE_URL") or f"sqlite+aiosqlite:///{tmp_path}/finflow-test.db"
    settings = get_settings()
    settings.database_url = url
    engine = db_session.init_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    factory = db_session.get_session_factory()
    async with factory() as s:
        await seed_base(s)
    checkpoint._saver = None  # fresh in-memory checkpointer per test
    runner._graph_cache.clear()
    graph.FAULTS.clear()
    set_llm_provider(None)
    window = settings.correlation_window_minutes
    backoff = settings.retry_backoff_seconds
    settings.retry_backoff_seconds = 0.01  # keep fault-injection tests fast
    yield factory
    settings.correlation_window_minutes = window
    settings.retry_backoff_seconds = backoff
    graph.FAULTS.clear()
    set_llm_provider(None)
    await db_session.dispose_engine()


@pytest.fixture
async def client(sf: Any) -> AsyncIterator[httpx.AsyncClient]:
    from app.main import app

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def auth_headers(client: httpx.AsyncClient, email: str) -> dict[str, str]:
    r = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
async def analyst(client: httpx.AsyncClient) -> dict[str, str]:
    return await auth_headers(client, "analyst@finflow.demo")


@pytest.fixture
async def supervisor(client: httpx.AsyncClient) -> dict[str, str]:
    return await auth_headers(client, "supervisor@finflow.demo")


@pytest.fixture
async def admin(client: httpx.AsyncClient) -> dict[str, str]:
    return await auth_headers(client, "admin@finflow.demo")


@pytest.fixture
async def auditor(client: httpx.AsyncClient) -> dict[str, str]:
    return await auth_headers(client, "auditor@finflow.demo")


async def get_user(sf: Any, email: str) -> User:
    async with sf() as s:
        return (await s.execute(select(User).where(User.email == email))).scalar_one()


def new_event(**overrides: Any) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "event_id": str(uuid.uuid4()), "source": "risk_engine", "event_type": "transaction.risk_alert", "entity_id": "TXN-L0005",
        "occurred_at": "2026-12-08T10:00:00+00:00", "schema_version": "1.0", "correlation_id": str(uuid.uuid4()),
        "payload": {"account_token": "tok_f1a2b3c4d5e60006", "rule_code": "TEST_RULE", "severity": "LOW", "risk_signals": []},
    }
    payload = overrides.pop("payload", None)
    ev.update(overrides)
    if payload:
        ev["payload"].update(payload)
    return ev
