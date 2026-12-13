"""Domain exceptions mapped to safe HTTP responses (no internals leaked)."""
from __future__ import annotations


class FinFlowError(Exception):
    status_code = 400
    code = "finflow_error"

    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class NotFoundError(FinFlowError):
    status_code = 404
    code = "not_found"


class ConflictError(FinFlowError):
    status_code = 409
    code = "conflict"


class ValidationFailed(FinFlowError):
    status_code = 422
    code = "validation_failed"


class PolicyViolation(FinFlowError):
    status_code = 403
    code = "policy_violation"


class PermissionDenied(FinFlowError):
    status_code = 403
    code = "permission_denied"


class TooManyRequests(FinFlowError):
    status_code = 429
    code = "too_many_requests"


class ProcessingPaused(FinFlowError):
    status_code = 503
    code = "processing_paused"


class ConnectorError(FinFlowError):
    status_code = 502
    code = "connector_error"


class ConnectorTimeout(ConnectorError):
    code = "connector_timeout"
