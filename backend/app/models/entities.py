"""SQLAlchemy ORM models for FinFlow AI.

Monetary amounts use Numeric(14, 2). Accounts are referenced only by tokenized IDs;
no raw card numbers (PAN) or CVVs are stored anywhere.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, IdMixin, JSONType, TimestampMixin, UTCDateTime, utcnow
from app.models.enums import (
    AlertInvestigationStatus,
    ApprovalStatus,
    CaseStatus,
    ConnectorHealth,
    CorrelationStatus,
    ExecutionStatus,
    FailureMode,
    Priority,
    RetrievalStatus,
)


class User(IdMixin, TimestampMixin, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20), index=True)
    hashed_password: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    assigned_cases: Mapped[list[InvestigationCase]] = relationship(
        back_populates="assignee", foreign_keys="InvestigationCase.assigned_to_id"
    )


class SignupRequest(IdMixin, TimestampMixin, Base):
    """Someone asked for an account. Not a user: it grants nothing until an administrator approves it with a role."""

    __tablename__ = "signup_requests"

    email: Mapped[str] = mapped_column(String(255), unique=True)
    full_name: Mapped[str] = mapped_column(String(200))
    hashed_password: Mapped[str] = mapped_column(String(200))


class Merchant(IdMixin, TimestampMixin, Base):
    """Synthetic merchant directory (backs the mock Merchant API)."""

    __tablename__ = "merchants"

    merchant_ref: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(100))
    mcc: Mapped[str] = mapped_column(String(4))
    country: Mapped[str] = mapped_column(String(2))
    risk_tier: Mapped[str] = mapped_column(String(10), default="STANDARD")
    # Free text from an external system: treated as UNTRUSTED input.
    description: Mapped[str | None] = mapped_column(Text)


class Device(IdMixin, TimestampMixin, Base):
    """Synthetic device-intelligence records (backs the mock Device Intelligence API)."""

    __tablename__ = "devices"

    device_ref: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    account_token: Mapped[str] = mapped_column(String(64), index=True)
    device_type: Mapped[str] = mapped_column(String(40))
    os: Mapped[str] = mapped_column(String(40))
    fingerprint_hash: Mapped[str] = mapped_column(String(64))
    geo_country: Mapped[str] = mapped_column(String(2))
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime())
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime())
    is_trusted: Mapped[bool] = mapped_column(Boolean, default=False)


class Transaction(IdMixin, TimestampMixin, Base):
    __tablename__ = "transactions"

    transaction_ref: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    account_token: Mapped[str] = mapped_column(String(64), index=True)
    merchant_ref: Mapped[str] = mapped_column(String(40), index=True)
    device_ref: Mapped[str | None] = mapped_column(String(40))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    channel: Mapped[str] = mapped_column(String(20), default="CARD_NOT_PRESENT")
    status: Mapped[str] = mapped_column(String(20), default="AUTHORIZED")
    ip_country: Mapped[str | None] = mapped_column(String(2))
    # Facts supplied by the raw transaction feed. NULL means the source did not say, which is not the same as "no".
    authentication_result: Mapped[str | None] = mapped_column(String(10))
    reported_unauthorized: Mapped[bool | None] = mapped_column(Boolean)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)

    alerts: Mapped[list[RiskAlert]] = relationship(back_populates="transaction")

    __table_args__ = (
        Index("ix_transactions_account_time", "account_token", "occurred_at"),
        Index("ix_transactions_device_time", "device_ref", "occurred_at"),
    )


class InvestigationCase(IdMixin, TimestampMixin, Base):
    __tablename__ = "investigation_cases"

    case_ref: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    correlation_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    correlation_key: Mapped[str] = mapped_column(String(128), index=True)
    account_token: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(30), default=CaseStatus.RECEIVED.value, index=True)
    priority: Mapped[str] = mapped_column(String(10), default=Priority.MEDIUM.value, index=True)
    risk_score: Mapped[int | None] = mapped_column(Integer)
    risk_level: Mapped[str | None] = mapped_column(String(10), index=True)
    evidence_completeness: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("0"))
    is_evidence_complete: Mapped[bool] = mapped_column(Boolean, default=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    primary_transaction_ref: Mapped[str | None] = mapped_column(String(40))
    window_start: Mapped[datetime | None] = mapped_column(UTCDateTime())
    window_end: Mapped[datetime | None] = mapped_column(UTCDateTime())
    summary: Mapped[str | None] = mapped_column(Text)
    assigned_to_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    disposition: Mapped[str | None] = mapped_column(String(40))
    disposition_note: Mapped[str | None] = mapped_column(Text)
    disposition_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    disposition_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    # Second person who approved the disposition (dual control); NULL when the decision did not need one.
    disposition_approved_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    policy_version: Mapped[str | None] = mapped_column(String(40))
    verification_status: Mapped[str | None] = mapped_column(String(20))
    verification_detail: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    action_receipt: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    status_history: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)
    missing_evidence: Mapped[list[str]] = mapped_column(JSONType, default=list)
    is_historical: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    investigation_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    investigation_completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    assignee: Mapped[User | None] = relationship(back_populates="assigned_cases", foreign_keys=[assigned_to_id])
    disposition_by: Mapped[User | None] = relationship(foreign_keys=[disposition_by_id])
    alerts: Mapped[list[RiskAlert]] = relationship(back_populates="case")
    evidence: Mapped[list[Evidence]] = relationship(back_populates="case", order_by="Evidence.observed_at")
    analyses: Mapped[list[RiskAnalysis]] = relationship(back_populates="case", order_by="RiskAnalysis.version")
    executions: Mapped[list[AgentExecution]] = relationship(back_populates="case")
    approvals: Mapped[list[Approval]] = relationship(back_populates="case")

    __table_args__ = (Index("ix_cases_status_created", "status", "created_at"),)


class RiskAlert(IdMixin, TimestampMixin, Base):
    __tablename__ = "risk_alerts"

    event_id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True)
    alert_ref: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    source: Mapped[str] = mapped_column(String(50))
    event_type: Mapped[str] = mapped_column(String(80))
    schema_version: Mapped[str] = mapped_column(String(10))
    transaction_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("transactions.id"), index=True)
    transaction_ref: Mapped[str] = mapped_column(String(40), index=True)
    account_token: Mapped[str] = mapped_column(String(64), index=True)
    rule_code: Mapped[str] = mapped_column(String(40))
    rule_description: Mapped[str | None] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(10), default="MEDIUM")
    risk_signals: Mapped[list[str]] = mapped_column(JSONType, default=list)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    correlation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    correlation_key: Mapped[str | None] = mapped_column(String(128), index=True)
    correlation_status: Mapped[str] = mapped_column(String(20), default=CorrelationStatus.PENDING.value)
    investigation_status: Mapped[str] = mapped_column(String(20), default=AlertInvestigationStatus.QUEUED.value, index=True)
    duplicate_of_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("risk_alerts.id"))
    case_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("investigation_cases.id"), index=True)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=True)
    submitted_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))

    transaction: Mapped[Transaction | None] = relationship(back_populates="alerts")
    case: Mapped[InvestigationCase | None] = relationship(back_populates="alerts")

    __table_args__ = (Index("ix_alerts_account_time", "account_token", "occurred_at"),)


class Evidence(IdMixin, TimestampMixin, Base):
    __tablename__ = "evidence"

    evidence_ref: Mapped[str] = mapped_column(String(60), index=True)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("investigation_cases.id", ondelete="CASCADE"), index=True)
    evidence_type: Mapped[str] = mapped_column(String(30))
    source_system: Mapped[str] = mapped_column(String(60))
    source_record_id: Mapped[str | None] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text)
    facts: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    completeness: Mapped[Decimal] = mapped_column(Numeric(4, 2), default=Decimal("1.00"))
    transaction_ref: Mapped[str | None] = mapped_column(String(40))
    retrieval_status: Mapped[str] = mapped_column(String(20), default=RetrievalStatus.RETRIEVED.value)
    error_detail: Mapped[str | None] = mapped_column(Text)

    case: Mapped[InvestigationCase] = relationship(back_populates="evidence")

    __table_args__ = (UniqueConstraint("case_id", "evidence_ref", name="uq_evidence_case_ref"),)


class RiskAnalysis(IdMixin, TimestampMixin, Base):
    __tablename__ = "risk_analyses"
    __table_args__ = (
        UniqueConstraint("case_id", "version", name="uq_analysis_case_version"),
        UniqueConstraint("case_id", "analysis_key", name="uq_analysis_case_key"),
    )

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("investigation_cases.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    analysis_key: Mapped[str | None] = mapped_column(String(160))  # workflow run that produced it (idempotency)
    risk_score: Mapped[int] = mapped_column(Integer)
    risk_level: Mapped[str] = mapped_column(String(10))
    rule_set_version: Mapped[str] = mapped_column(String(40))
    indicators: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)
    verified_facts: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)
    ai_summary: Mapped[str | None] = mapped_column(Text)
    ai_interpretations: Mapped[list[str]] = mapped_column(JSONType, default=list)
    hypotheses: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)
    missing_information: Mapped[list[str]] = mapped_column(JSONType, default=list)
    recommended_actions: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)
    security_flags: Mapped[list[str]] = mapped_column(JSONType, default=list)
    llm_provider: Mapped[str] = mapped_column(String(40))
    llm_model: Mapped[str | None] = mapped_column(String(80))
    llm_output_valid: Mapped[bool] = mapped_column(Boolean, default=True)
    # Frozen copy of the evidence records this analysis was based on. Evidence rows are refreshed in place by
    # later runs; this snapshot keeps every analysis version traceable to exactly what it saw.
    evidence_snapshot: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONType)

    case: Mapped[InvestigationCase] = relationship(back_populates="analyses")


class AgentExecution(IdMixin, TimestampMixin, Base):
    __tablename__ = "agent_executions"

    workflow_run_id: Mapped[str] = mapped_column(String(80), index=True)
    correlation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    case_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("investigation_cases.id"), index=True)
    alert_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("risk_alerts.id"), index=True)
    agent_name: Mapped[str] = mapped_column(String(60), index=True)
    node_name: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20), default=ExecutionStatus.RUNNING.value, index=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    input_summary: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    output_summary: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)

    case: Mapped[InvestigationCase | None] = relationship(back_populates="executions")


class Approval(IdMixin, TimestampMixin, Base):
    """A policy-gateway decision on a proposed action (agent- or human-initiated)."""

    __tablename__ = "approvals"

    case_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("investigation_cases.id"), index=True)
    action_type: Mapped[str] = mapped_column(String(60))
    proposed_by: Mapped[str] = mapped_column(String(80))
    proposed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))  # set for dual-control proposals
    case_version: Mapped[int | None] = mapped_column(Integer)  # the case state the proposer was looking at
    status: Mapped[str] = mapped_column(String(20), default=ApprovalStatus.PENDING.value, index=True)
    reason: Mapped[str | None] = mapped_column(Text)
    policy_version: Mapped[str] = mapped_column(String(40))
    action_payload: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    decided_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)

    case: Mapped[InvestigationCase | None] = relationship(back_populates="approvals")


class AuditLog(IdMixin, TimestampMixin, Base):
    __tablename__ = "audit_logs"

    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    actor_type: Mapped[str] = mapped_column(String(10))
    actor_id: Mapped[str | None] = mapped_column(String(80))
    actor_name: Mapped[str] = mapped_column(String(120), index=True)
    action: Mapped[str] = mapped_column(String(80), index=True)
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[str | None] = mapped_column(String(80))
    case_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    previous_state: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    new_state: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    result: Mapped[str] = mapped_column(String(20), index=True)
    correlation_id: Mapped[str | None] = mapped_column(String(80), index=True)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONType)


class ConnectorStatus(IdMixin, TimestampMixin, Base):
    __tablename__ = "connector_statuses"

    connector_name: Mapped[str] = mapped_column(String(60), unique=True)
    display_name: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default=ConnectorHealth.HEALTHY.value)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_error: Mapped[str | None] = mapped_column(Text)
    failure_mode: Mapped[str] = mapped_column(String(30), default=FailureMode.NONE.value)
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    is_mock: Mapped[bool] = mapped_column(Boolean, default=True)


class DeadLetter(IdMixin, TimestampMixin, Base):
    __tablename__ = "dead_letters"

    event_id: Mapped[str | None] = mapped_column(String(80), index=True)
    reason: Mapped[str] = mapped_column(String(80))
    errors: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    replayed: Mapped[bool] = mapped_column(Boolean, default=False)


class SystemControl(IdMixin, TimestampMixin, Base):
    """Operational switches: kill switch, queue pause."""

    __tablename__ = "system_controls"

    key: Mapped[str] = mapped_column(String(60), unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str | None] = mapped_column(Text)
    updated_by: Mapped[str | None] = mapped_column(String(120))


class CaseUpdateReceipt(IdMixin, TimestampMixin, Base):
    """Durable record of every idempotency key applied to a case (one row per key, never pruned), so a late
    retry of any earlier write is still recognised as already applied."""

    __tablename__ = "case_update_receipts"
    __table_args__ = (UniqueConstraint("case_id", "update_key", name="uq_case_update_receipt"),)

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("investigation_cases.id", ondelete="CASCADE"), index=True)
    update_key: Mapped[str] = mapped_column(String(200))


class LoginAttempt(Base):
    """Shared sign-in throttle state (all API replicas see the same counters). Keyed by a hash of the email,
    so the table does not become a list of addresses people tried."""

    __tablename__ = "login_attempts"

    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    window_started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime())


class IdentityLink(IdMixin, TimestampMixin, Base):
    """Maps one Microsoft Entra ID person (directory + object ID) to one FinFlow user. Roles always come from the
    FinFlow user, never from token claims, and a person with no link cannot sign in."""

    __tablename__ = "identity_links"
    __table_args__ = (UniqueConstraint("directory_id", "object_id", name="uq_identity_directory_object"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    directory_id: Mapped[str] = mapped_column(String(36))
    object_id: Mapped[str] = mapped_column(String(36))


class SsoSignIn(Base):
    """One in-progress single sign-on attempt. Secrets the browser holds (state, hand-off code) are stored hashed."""

    __tablename__ = "sso_sign_ins"

    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    nonce: Mapped[str] = mapped_column(String(64))
    code_verifier: Mapped[str] = mapped_column(String(128))
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    callback_used: Mapped[bool] = mapped_column(Boolean, default=False)
    handoff_hash: Mapped[str | None] = mapped_column(String(64))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))


class IntegrationClient(IdMixin, TimestampMixin, Base):
    """A machine allowed to submit raw transactions. The credential is shown once and stored only as a hash."""

    __tablename__ = "integration_clients"

    name: Mapped[str] = mapped_column(String(80), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class TransactionEvent(IdMixin, TimestampMixin, Base):
    """Receipt for one raw transaction: makes intake idempotent and records which signals were derived from it."""

    __tablename__ = "transaction_events"

    event_id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True)
    transaction_ref: Mapped[str] = mapped_column(String(40), unique=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("integration_clients.id"), index=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    signals: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)
    rule_set_version: Mapped[str] = mapped_column(String(40))
    # Alert events still to be handed to alert intake (outbox). Emptied once they are stored as alerts.
    outbox: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)
    outbox_pending: Mapped[bool] = mapped_column(Boolean, default=False, index=True)


class RiskPolicyVersion(IdMixin, TimestampMixin, Base):
    """A versioned set of risk thresholds and the references behind them. Written by one person and published by
    another; a published version is never edited, so any past score can be traced to the exact rules it used."""

    __tablename__ = "risk_policy_versions"
    __table_args__ = (  # at most one published version, whatever two publishers do at the same moment
        Index("uq_risk_policy_one_published", "status", unique=True, postgresql_where=text("status = 'PUBLISHED'"),
              sqlite_where=text("status = 'PUBLISHED'")),
    )

    version: Mapped[str] = mapped_column(String(40), unique=True)
    status: Mapped[str] = mapped_column(String(12), default="DRAFT", index=True)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSONType)
    references: Mapped[list[dict[str, Any]]] = mapped_column("reference_list", JSONType, default=list)
    change_note: Mapped[str] = mapped_column(Text)
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    published_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    retired_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
