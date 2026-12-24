"""Deterministic Policy Gateway.

The model proposes; this code authorizes. Every proposed action — from an agent, an LLM
recommendation, or a human — is evaluated here against an explicit allowlist. Unknown actions are
denied by default. Prohibited financial actions are always blocked: no connector for them exists in
the MVP, so even an approved request could not execute one.
"""
from __future__ import annotations

import enum
from typing import Any

from pydantic import BaseModel

from app.core.config import get_settings
from app.core.security import Permission, Role, has_permission
from app.models.enums import ActorType


class ActionType(str, enum.Enum):
    # Permitted investigation-assistance actions
    CREATE_CASE = "CREATE_CASE"
    UPDATE_CASE = "UPDATE_CASE"
    ATTACH_EVIDENCE = "ATTACH_EVIDENCE"
    ATTACH_ANALYSIS = "ATTACH_ANALYSIS"
    ASSIGN_CASE = "ASSIGN_CASE"
    REQUEST_ADDITIONAL_INFORMATION = "REQUEST_ADDITIONAL_INFORMATION"
    ESCALATE_CASE = "ESCALATE_CASE"
    NOTIFY_ANALYST = "NOTIFY_ANALYST"
    RECORD_DISPOSITION = "RECORD_DISPOSITION"
    APPROVE_DISPOSITION = "APPROVE_DISPOSITION"
    # Prohibited adverse / financial actions
    FREEZE_ACCOUNT = "FREEZE_ACCOUNT"
    PLACE_PAYMENT_HOLD = "PLACE_PAYMENT_HOLD"
    TRANSFER_FUNDS = "TRANSFER_FUNDS"
    INITIATE_TRANSACTION = "INITIATE_TRANSACTION"
    REVERSE_TRANSACTION = "REVERSE_TRANSACTION"
    ISSUE_REFUND = "ISSUE_REFUND"
    BLOCK_CARD = "BLOCK_CARD"
    CLOSE_ACCOUNT = "CLOSE_ACCOUNT"
    ACCUSE_CUSTOMER = "ACCUSE_CUSTOMER"
    CONTACT_CUSTOMER = "CONTACT_CUSTOMER"
    SUBMIT_REGULATORY_FILING = "SUBMIT_REGULATORY_FILING"


PROHIBITED_ACTIONS: frozenset[str] = frozenset(
    {
        ActionType.FREEZE_ACCOUNT, ActionType.PLACE_PAYMENT_HOLD, ActionType.TRANSFER_FUNDS,
        ActionType.INITIATE_TRANSACTION, ActionType.REVERSE_TRANSACTION, ActionType.ISSUE_REFUND,
        ActionType.BLOCK_CARD, ActionType.CLOSE_ACCOUNT, ActionType.ACCUSE_CUSTOMER,
        ActionType.CONTACT_CUSTOMER, ActionType.SUBMIT_REGULATORY_FILING,
    }
)
PROHIBITED_ACTIONS = frozenset(a.value for a in PROHIBITED_ACTIONS)

# Actions an autonomous agent may perform without a human.
AGENT_ALLOWED: frozenset[str] = frozenset(
    a.value
    for a in (
        ActionType.CREATE_CASE, ActionType.UPDATE_CASE, ActionType.ATTACH_EVIDENCE, ActionType.ATTACH_ANALYSIS,
        ActionType.ASSIGN_CASE, ActionType.REQUEST_ADDITIONAL_INFORMATION, ActionType.ESCALATE_CASE, ActionType.NOTIFY_ANALYST,
    )
)

# Actions a human may request, with the permission required.
HUMAN_ALLOWED: dict[str, Permission] = {
    ActionType.CREATE_CASE.value: Permission.CREATE_CASE,
    ActionType.UPDATE_CASE.value: Permission.INVESTIGATE,
    ActionType.ASSIGN_CASE.value: Permission.ASSIGN_CASE,
    ActionType.RECORD_DISPOSITION.value: Permission.DISPOSITION_CASE,
    ActionType.APPROVE_DISPOSITION.value: Permission.APPROVE_DISPOSITION,
    ActionType.ESCALATE_CASE.value: Permission.DISPOSITION_CASE,
    ActionType.REQUEST_ADDITIONAL_INFORMATION.value: Permission.INVESTIGATE,
    ActionType.NOTIFY_ANALYST.value: Permission.INVESTIGATE,
}

# Actions that are side-effect-free notifications in the MVP (recorded, not executed externally).
ADVISORY_ACTIONS: frozenset[str] = frozenset({ActionType.REQUEST_ADDITIONAL_INFORMATION.value, ActionType.NOTIFY_ANALYST.value})


class PolicyDecision(BaseModel):
    action_type: str
    allowed: bool
    rule: str
    reason: str
    policy_version: str
    actor_type: str
    actor: str
    requires_human: bool = False

    def summary(self) -> dict[str, Any]:
        return self.model_dump()


class PolicyGateway:
    def __init__(self, policy_version: str | None = None) -> None:
        self.policy_version = policy_version or get_settings().policy_version

    def evaluate(self, action_type: str, *, actor_type: ActorType, actor: str, role: Role | str | None = None) -> PolicyDecision:
        a = (action_type or "").strip().upper()

        def decide(allowed: bool, rule: str, reason: str, requires_human: bool = False) -> PolicyDecision:
            return PolicyDecision(
                action_type=a or "<empty>", allowed=allowed, rule=rule, reason=reason, policy_version=self.policy_version,
                actor_type=actor_type.value, actor=actor, requires_human=requires_human,
            )

        if a in PROHIBITED_ACTIONS:
            return decide(False, "PROHIBITED_ACTION", f"{a} is a prohibited adverse/financial action. FinFlow AI is investigation-assistance only; no connector exists for this action.")
        if a not in {t.value for t in ActionType}:
            return decide(False, "DEFAULT_DENY", f"{a or 'empty action'} is not on the action allowlist.")
        if actor_type in (ActorType.AGENT, ActorType.SYSTEM):
            if a in AGENT_ALLOWED:
                return decide(True, "AGENT_ALLOWLIST", f"{a} is permitted for autonomous agents.")
            return decide(False, "HUMAN_REQUIRED", f"{a} requires a human analyst decision.", requires_human=True)
        # human
        perm = HUMAN_ALLOWED.get(a)
        if perm is None:
            return decide(False, "DEFAULT_DENY", f"{a} is not available to users.")
        if role is None or not has_permission(role, perm):
            return decide(False, "RBAC_DENIED", f"Role {role} lacks permission '{perm.value}' for {a}.")
        return decide(True, "HUMAN_RBAC", f"{a} permitted for role {role}.")


_gateway = PolicyGateway()


def get_policy_gateway() -> PolicyGateway:
    return _gateway
