"""Behaviour a cloud deployment depends on: startup rules, readiness, first administrator, model differences."""
from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from sqlalchemy import func, select

from app.core.config import Settings
from app.llm.provider import SYSTEM_PROMPT
from app.manage_users import bootstrap
from app.models import IdentityLink, User
from app.schemas.agents import LLMRiskExplanation
from tests.integration.test_signup import _remove_users
from tests.unit.test_llm_azure_provider import CONTEXT, GOOD, provider

PROD = {"environment": "prod", "jwt_secret": "x" * 40, "_env_file": None}


def test_production_refuses_demo_data_and_a_half_configured_model() -> None:
    with pytest.raises(ValueError, match="SEED_ON_START"):
        Settings(**PROD, seed_on_start=True)
    with pytest.raises(ValueError, match="AZURE_OPENAI"):
        Settings(**PROD, seed_on_start=False, llm_provider="azure_openai", azure_openai_endpoint="")


async def test_readiness_fails_when_the_database_is_down(client: Any) -> None:
    from app.database.session import get_db
    from app.main import app

    assert (await client.get("/api/v1/health/ready")).status_code == 200

    class Down:
        async def execute(self, *_: Any) -> None:
            raise OSError("down")

    app.dependency_overrides[get_db] = lambda: Down()
    try:
        assert (await client.get("/api/v1/health/ready")).status_code == 503
        assert (await client.get("/api/v1/health")).status_code == 200  # alive: a restart would not fix the database
    finally:
        app.dependency_overrides.pop(get_db)


@pytest.mark.parametrize("mode", ["entra", "both"])
async def test_first_administrator_is_created_once(sf: Any, mode: str) -> None:
    await _remove_users(sf)
    s = SimpleNamespace(auth_mode=mode, entra_tenant_id=str(uuid.uuid4()), first_admin_email="Ops@bank.example",
                        first_admin_name="Ops", first_admin_object_id=str(uuid.uuid4()))
    async with sf() as db:
        assert "ops@bank.example (ADMIN)" in await bootstrap(db, s)  # type: ignore[arg-type]
    async with sf() as db:
        assert "users exist" in await bootstrap(db, s)  # type: ignore[arg-type]
        assert (await db.execute(select(func.count()).select_from(User))).scalar_one() == 1
        assert (await db.execute(select(IdentityLink.object_id))).scalar_one() == s.first_admin_object_id


async def test_models_that_refuse_a_temperature_still_work() -> None:
    import json

    class Reasoning:
        calls: list[dict[str, Any]] = []

        async def create(self, **kw: Any) -> Any:
            self.calls.append(kw)
            if "temperature" in kw:
                resp = httpx.Response(400, request=httpx.Request("POST", "https://example.invalid"))
                raise openai.BadRequestError("Unsupported value: 'temperature'", response=resp, body=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(GOOD)))])

    fake = Reasoning()
    out = await provider(fake).generate_structured(system_prompt=SYSTEM_PROMPT, context=CONTEXT, schema=LLMRiskExplanation)  # type: ignore[arg-type]
    assert out.summary and len(fake.calls) == 2
