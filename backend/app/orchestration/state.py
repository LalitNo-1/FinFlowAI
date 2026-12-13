"""Typed LangGraph state for the investigation workflow (checkpointed after every node)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class InvestigationState(BaseModel):
    run_id: str
    trigger: Literal["alert", "manual", "replay"] = "alert"
    started_at: str | None = None
    alert_id: str | None = None
    case_id: str | None = None
    account_token: str | None = None

    # correlation
    correlation_id: str | None = None
    correlation_key: str | None = None
    idempotency_key: str | None = None
    alert_ids: list[str] = Field(default_factory=list)
    mode: Literal["create", "update"] | None = None
    duplicate_of: str | None = None
    window_start: str | None = None
    window_end: str | None = None

    # validation
    validation_errors: list[str] = Field(default_factory=list)

    # evidence
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    evidence_completeness: float = 0.0
    evidence_complete: bool = False
    missing_evidence: list[str] = Field(default_factory=list)
    connector_failures: list[str] = Field(default_factory=list)
    total_amount: str | None = None
    currency: str | None = None
    primary_transaction_ref: str | None = None

    # analysis / policy
    analysis: dict[str, Any] | None = None
    required_actions: list[str] = Field(default_factory=list)
    policy: dict[str, Any] | None = None

    # case write / verification
    case_write: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None

    # control
    error: dict[str, Any] | None = None
    outcome: str | None = None
    executed_nodes: list[str] = Field(default_factory=list)
