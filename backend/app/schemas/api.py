"""Request/response schemas for the REST API (v1)."""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.enums import Disposition

T = TypeVar("T")


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int


# ---------------------------------------------------------------- auth
class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)


class UserOut(ORM):
    id: uuid.UUID
    email: str
    full_name: str
    role: str
    is_active: bool


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut
    permissions: list[str]


class MeResponse(BaseModel):
    user: UserOut
    permissions: list[str]


# ---------------------------------------------------------------- alerts
class AlertOut(ORM):
    id: uuid.UUID
    alert_ref: str
    event_id: uuid.UUID
    source: str
    schema_version: str
    transaction_ref: str
    account_token: str
    rule_code: str
    rule_description: str | None
    severity: str
    risk_signals: list[str]
    occurred_at: datetime
    received_at: datetime
    correlation_id: uuid.UUID | None
    correlation_key: str | None
    correlation_status: str
    investigation_status: str
    duplicate_of_id: uuid.UUID | None
    case_id: uuid.UUID | None
    case_ref: str | None = None
    amount: Decimal | None = None
    currency: str | None = None
    merchant_ref: str | None = None
    merchant_name: str | None = None


class AlertDetail(AlertOut):
    transaction: dict[str, Any] | None = None
    related_alerts: list[AlertOut] = Field(default_factory=list)


class IngestResponse(BaseModel):
    alert_id: uuid.UUID
    alert_ref: str
    event_id: uuid.UUID
    duplicate_event: bool
    queued: bool


class ReplayRequest(BaseModel):
    scenario: Literal["electronics_890", "duplicate_alerts", "missing_evidence", "prompt_injection", "normal_activity"] | None = None
    alert_ids: list[uuid.UUID] | None = Field(default=None, max_length=100)
    dead_letter_ids: list[uuid.UUID] | None = Field(default=None, max_length=100)


class ReplayResponse(BaseModel):
    mode: str
    scenario: str | None = None
    account_token: str | None = None
    submitted: int
    accepted: int
    duplicate_events: int
    rejected: int
    alert_ids: list[uuid.UUID]
    notes: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- cases
class CaseListItem(ORM):
    id: uuid.UUID
    case_ref: str
    status: str
    priority: str
    risk_score: int | None
    risk_level: str | None
    account_token: str
    total_amount: Decimal
    currency: str
    primary_transaction_ref: str | None
    evidence_completeness: Decimal
    is_evidence_complete: bool
    assigned_to_id: uuid.UUID | None
    assignee_name: str | None = None
    alert_count: int = 0
    disposition: str | None
    verification_status: str | None
    is_historical: bool
    pending_approval: bool = False
    created_at: datetime
    updated_at: datetime


class EvidenceOut(ORM):
    id: uuid.UUID
    evidence_ref: str
    evidence_type: str
    source_system: str
    source_record_id: str | None
    description: str
    facts: dict[str, Any]
    observed_at: datetime
    completeness: Decimal
    transaction_ref: str | None
    retrieval_status: str
    error_detail: str | None


class RiskAnalysisOut(ORM):
    id: uuid.UUID
    version: int
    risk_score: int
    risk_level: str
    rule_set_version: str
    indicators: list[dict[str, Any]]
    verified_facts: list[dict[str, Any]]
    ai_summary: str | None
    ai_interpretations: list[str]
    hypotheses: list[dict[str, Any]]
    missing_information: list[str]
    recommended_actions: list[dict[str, Any]]
    security_flags: list[str]
    llm_provider: str
    llm_model: str | None
    llm_output_valid: bool
    evidence_snapshot: list[dict[str, Any]] | None = None
    created_at: datetime


class ApprovalOut(ORM):
    id: uuid.UUID
    action_type: str
    proposed_by: str
    status: str
    reason: str | None
    policy_version: str
    decided_at: datetime | None
    expires_at: datetime | None = None
    created_at: datetime


class PendingDisposition(BaseModel):
    approval_id: uuid.UUID
    disposition: str
    note: str | None
    proposed_by_id: uuid.UUID
    proposed_by: str
    proposed_at: datetime
    expires_at: datetime


class ExecutionOut(ORM):
    id: uuid.UUID
    workflow_run_id: str
    correlation_id: uuid.UUID | None
    case_id: uuid.UUID | None
    alert_id: uuid.UUID | None
    agent_name: str
    node_name: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int | None
    input_summary: dict[str, Any]
    output_summary: dict[str, Any]
    error: str | None
    retry_count: int
    case_ref: str | None = None


class AuditOut(ORM):
    id: uuid.UUID
    occurred_at: datetime
    actor_type: str
    actor_id: str | None
    actor_name: str
    action: str
    entity_type: str
    entity_id: str | None
    case_id: uuid.UUID | None
    previous_state: dict[str, Any] | None
    new_state: dict[str, Any] | None
    result: str
    correlation_id: str | None
    detail: dict[str, Any] | None
    case_ref: str | None = None


class CaseDetail(CaseListItem):
    idempotency_key: str
    correlation_id: uuid.UUID
    correlation_key: str
    summary: str | None
    missing_evidence: list[str]
    disposition_note: str | None
    disposition_by_name: str | None = None
    disposition_at: datetime | None
    disposition_approved_by_name: str | None = None
    pending_disposition: PendingDisposition | None = None
    policy_version: str | None
    verification_detail: dict[str, Any] | None
    status_history: list[dict[str, Any]]
    window_start: datetime | None
    window_end: datetime | None
    version: int
    investigation_started_at: datetime | None
    investigation_completed_at: datetime | None
    alerts: list[AlertOut] = Field(default_factory=list)
    evidence: list[EvidenceOut] = Field(default_factory=list)
    analysis: RiskAnalysisOut | None = None
    analysis_history: list[dict[str, Any]] = Field(default_factory=list)
    transactions: list[dict[str, Any]] = Field(default_factory=list)
    merchants: list[dict[str, Any]] = Field(default_factory=list)
    devices: list[dict[str, Any]] = Field(default_factory=list)
    history: dict[str, Any] | None = None
    approvals: list[ApprovalOut] = Field(default_factory=list)
    executions: list[ExecutionOut] = Field(default_factory=list)


class CreateCaseRequest(BaseModel):
    alert_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)


class AssignRequest(BaseModel):
    analyst_id: uuid.UUID


class DispositionRequest(BaseModel):
    disposition: Disposition
    note: str | None = Field(default=None, max_length=2000)


class DispositionApprovalRequest(BaseModel):
    decision: Literal["approve", "reject"]
    note: str | None = Field(default=None, max_length=2000)


class ActionRequest(BaseModel):
    action_type: str = Field(min_length=2, max_length=60, pattern=r"^[A-Za-z_]+$")
    reason: str | None = Field(default=None, max_length=1000)


class OperationResponse(BaseModel):
    case_id: uuid.UUID
    case_ref: str
    status: str
    verified: bool
    checks: list[dict[str, Any]]
    reconciled: bool = False
    attempts: int = 1
    idempotent_replay: bool = False
    pending_approval: bool = False
    approval_id: uuid.UUID | None = None


class InvestigateResponse(BaseModel):
    case_id: uuid.UUID
    queued: bool
    outcome: str | None = None
    thread_id: str | None = None


# ---------------------------------------------------------------- system
class ConnectorOut(ORM):
    connector_name: str
    display_name: str
    status: str
    latency_ms: int | None
    last_checked_at: datetime | None
    last_error: str | None
    failure_mode: str
    success_count: int
    failure_count: int
    is_mock: bool


class ConnectorFaultRequest(BaseModel):
    failure_mode: Literal["NONE", "DOWN", "TIMEOUT_AFTER_WRITE", "VERIFY_MISMATCH"]


class ControlRequest(BaseModel):
    enabled: bool
    reason: str | None = Field(default=None, max_length=500)
