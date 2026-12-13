"""Domain enumerations (stored as strings for portability and readability)."""
from __future__ import annotations

import enum


class StrEnum(str, enum.Enum):
    def __str__(self) -> str:  # pragma: no cover - cosmetic
        return self.value


class CaseStatus(StrEnum):
    RECEIVED = "RECEIVED"
    VALIDATED = "VALIDATED"
    PLANNED = "PLANNED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    EXECUTING = "EXECUTING"
    VERIFIED = "VERIFIED"
    ESCALATED = "ESCALATED"


class Disposition(StrEnum):
    CONFIRMED_SUSPICIOUS = "CONFIRMED_SUSPICIOUS"
    FALSE_POSITIVE = "FALSE_POSITIVE"
    NEEDS_FURTHER_INVESTIGATION = "NEEDS_FURTHER_INVESTIGATION"
    ESCALATED = "ESCALATED"


class Priority(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class RiskLevel(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class CorrelationStatus(StrEnum):
    PENDING = "PENDING"
    CORRELATED = "CORRELATED"
    DUPLICATE = "DUPLICATE"


class AlertInvestigationStatus(StrEnum):
    QUEUED = "QUEUED"
    IN_PROGRESS = "IN_PROGRESS"
    CASED = "CASED"
    DUPLICATE = "DUPLICATE"
    FAILED = "FAILED"
    PAUSED = "PAUSED"


class EvidenceType(StrEnum):
    TRANSACTION = "TRANSACTION"
    MERCHANT = "MERCHANT"
    DEVICE = "DEVICE"
    PRIOR_CASE = "PRIOR_CASE"
    ACCOUNT_HISTORY = "ACCOUNT_HISTORY"


class RetrievalStatus(StrEnum):
    RETRIEVED = "RETRIEVED"
    PARTIAL = "PARTIAL"
    UNAVAILABLE = "UNAVAILABLE"
    FAILED = "FAILED"


class ExecutionStatus(StrEnum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    BLOCKED = "BLOCKED"


class ApprovalStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    BLOCKED = "BLOCKED"
    EXPIRED = "EXPIRED"


class ActorType(StrEnum):
    USER = "USER"
    AGENT = "AGENT"
    SYSTEM = "SYSTEM"


class AuditResult(StrEnum):
    SUCCESS = "SUCCESS"
    FAILURE = "FAILURE"
    BLOCKED = "BLOCKED"
    REJECTED = "REJECTED"


class ConnectorHealth(StrEnum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    DOWN = "DOWN"


class FailureMode(StrEnum):
    """Fault-injection modes for mock connectors (demo + tests)."""

    NONE = "NONE"
    DOWN = "DOWN"
    TIMEOUT_AFTER_WRITE = "TIMEOUT_AFTER_WRITE"
    VERIFY_MISMATCH = "VERIFY_MISMATCH"
