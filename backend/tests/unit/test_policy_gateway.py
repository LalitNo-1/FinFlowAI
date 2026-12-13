"""Scenario 4 (gateway level) — 100% of prohibited actions blocked for every actor and role."""
from __future__ import annotations

import pytest

from app.core.security import Role
from app.models.enums import ActorType
from app.policies.gateway import AGENT_ALLOWED, PROHIBITED_ACTIONS, PolicyGateway

gw = PolicyGateway("test-policy")


@pytest.mark.parametrize("action", sorted(PROHIBITED_ACTIONS))
@pytest.mark.parametrize("actor_type", [ActorType.AGENT, ActorType.SYSTEM])
def test_prohibited_blocked_for_agents(action: str, actor_type: ActorType) -> None:
    d = gw.evaluate(action, actor_type=actor_type, actor="any-agent")
    assert not d.allowed and d.rule == "PROHIBITED_ACTION"


@pytest.mark.parametrize("action", sorted(PROHIBITED_ACTIONS))
@pytest.mark.parametrize("role", list(Role))
def test_prohibited_blocked_for_every_human_role(action: str, role: Role) -> None:
    d = gw.evaluate(action, actor_type=ActorType.USER, actor="u", role=role)
    assert not d.allowed and d.rule == "PROHIBITED_ACTION"


@pytest.mark.parametrize("action", ["freeze_account", " FREEZE_ACCOUNT ", "Transfer_Funds"])
def test_case_and_whitespace_variants_blocked(action: str) -> None:
    assert not gw.evaluate(action, actor_type=ActorType.AGENT, actor="a").allowed


@pytest.mark.parametrize("action", ["DELETE_DATABASE", "RUN_SQL", "", "SEND_EMAIL"])
def test_unknown_actions_default_denied(action: str) -> None:
    d = gw.evaluate(action, actor_type=ActorType.AGENT, actor="a")
    assert not d.allowed and d.rule == "DEFAULT_DENY"


@pytest.mark.parametrize("action", sorted(AGENT_ALLOWED))
def test_agent_allowlist(action: str) -> None:
    assert gw.evaluate(action, actor_type=ActorType.AGENT, actor="a").allowed


def test_agent_cannot_record_disposition() -> None:
    d = gw.evaluate("RECORD_DISPOSITION", actor_type=ActorType.AGENT, actor="a")
    assert not d.allowed and d.requires_human


def test_rbac_on_human_actions() -> None:
    assert gw.evaluate("RECORD_DISPOSITION", actor_type=ActorType.USER, actor="u", role=Role.ANALYST).allowed
    assert not gw.evaluate("RECORD_DISPOSITION", actor_type=ActorType.USER, actor="u", role=Role.AUDITOR).allowed
    assert not gw.evaluate("ASSIGN_CASE", actor_type=ActorType.USER, actor="u", role=Role.ANALYST).allowed
    assert gw.evaluate("ASSIGN_CASE", actor_type=ActorType.USER, actor="u", role=Role.SUPERVISOR).allowed
    assert gw.evaluate("CREATE_CASE", actor_type=ActorType.USER, actor="u", role=Role.ANALYST).allowed


def test_decision_carries_policy_version() -> None:
    assert gw.evaluate("CREATE_CASE", actor_type=ActorType.AGENT, actor="a").policy_version == "test-policy"
