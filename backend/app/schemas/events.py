"""Standardized event envelope contract (schema_version 1.0 / 1.1).

Every inbound event is validated here before anything is persisted. Malformed events are
rejected and dead-lettered by the intake service. Account identifiers must be tokenized; any
value that looks like a raw card number (PAN) is rejected outright.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SUPPORTED_SCHEMA_VERSIONS = ("1.0", "1.1")
ALLOWED_SOURCES = ("risk_engine", "rules_engine", "scenario_replay")
ALLOWED_EVENT_TYPES = ("transaction.risk_alert",)

TOKEN_RE = re.compile(r"^tok_[a-z0-9]{8,40}$")
TXN_RE = re.compile(r"^TXN-[A-Z0-9-]{4,32}$")
# A candidate card number: 13-19 digits (optionally space/dash separated) that is not embedded in a longer
# alphanumeric identifier — hex tokens such as "tok_8417290366518a2c" must not be mistaken for a PAN.
_PAN_RE = re.compile(r"(?<![A-Za-z0-9])\d(?:[ -]?\d){12,18}(?![A-Za-z0-9])")


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def looks_like_pan(text: str) -> bool:
    """True if the text contains a standalone 13-19 digit number that passes the Luhn checksum."""
    for m in _PAN_RE.finditer(text):
        digits = re.sub(r"[ -]", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            return True
    return False


def _contains_pan(value: Any) -> bool:
    if isinstance(value, str):
        return looks_like_pan(value)
    if isinstance(value, dict):
        return any(looks_like_pan(str(k)) or _contains_pan(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_contains_pan(v) for v in value)
    return False


class RiskAlertPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    account_token: str = Field(..., description="Tokenized account identifier (never a raw PAN).")
    rule_code: str = Field(..., min_length=2, max_length=40, pattern=r"^[A-Z0-9_]+$")
    rule_description: str | None = Field(default=None, max_length=500)
    severity: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"] = "MEDIUM"
    risk_signals: list[str] = Field(default_factory=list, max_length=20)
    alert_ref: str | None = Field(default=None, max_length=40, pattern=r"^ALT-[A-Z0-9-]+$")
    amount: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    # v1.1 additions (optional, backward compatible)
    channel: str | None = Field(default=None, max_length=20)

    @field_validator("account_token")
    @classmethod
    def _tokenized(cls, v: str) -> str:
        if not TOKEN_RE.match(v):
            raise ValueError("account_token must be a tokenized identifier (tok_...)")
        return v

    @field_validator("risk_signals")
    @classmethod
    def _signals(cls, v: list[str]) -> list[str]:
        for s in v:
            if not re.match(r"^[a-z0-9_]{2,40}$", s):
                raise ValueError(f"invalid risk signal '{s}'")
        return v


class EventEnvelope(BaseModel):
    """Shared event envelope. `payload` carries the event-type specific body."""

    model_config = ConfigDict(extra="forbid")

    event_id: uuid.UUID
    source: str
    event_type: str
    entity_id: str = Field(..., description="Transaction reference the alert relates to")
    occurred_at: datetime
    schema_version: str
    correlation_id: uuid.UUID
    payload: RiskAlertPayload

    @field_validator("source")
    @classmethod
    def _source(cls, v: str) -> str:
        if v not in ALLOWED_SOURCES:
            raise ValueError(f"unknown source '{v}'")
        return v

    @field_validator("event_type")
    @classmethod
    def _type(cls, v: str) -> str:
        if v not in ALLOWED_EVENT_TYPES:
            raise ValueError(f"unsupported event_type '{v}'")
        return v

    @field_validator("schema_version")
    @classmethod
    def _version(cls, v: str) -> str:
        if v not in SUPPORTED_SCHEMA_VERSIONS:
            raise ValueError(f"unsupported schema_version '{v}' (supported: {', '.join(SUPPORTED_SCHEMA_VERSIONS)})")
        return v

    @field_validator("entity_id")
    @classmethod
    def _entity(cls, v: str) -> str:
        if not TXN_RE.match(v):
            raise ValueError("entity_id must be a transaction reference (TXN-...)")
        return v

    @field_validator("occurred_at")
    @classmethod
    def _tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("occurred_at must be timezone-aware ISO-8601")
        return v

    @model_validator(mode="before")
    @classmethod
    def _no_raw_card_data(cls, data: Any) -> Any:
        if isinstance(data, dict):
            payload = data.get("payload")
            forbidden = {"card_number", "pan", "cvv", "cvc", "security_code"}
            if isinstance(payload, dict) and forbidden & {k.lower() for k in payload}:
                raise ValueError("raw card data fields are not accepted")
            if _contains_pan({k: v for k, v in data.items() if k not in ("event_id", "correlation_id", "occurred_at")}):
                raise ValueError("payload appears to contain a raw card number; only tokenized IDs are accepted")
        return data

    def upcast(self) -> EventEnvelope:
        """Normalize older schema versions to the current internal representation."""
        if self.schema_version == "1.0" and self.payload.channel is None:
            return self.model_copy(update={"payload": self.payload.model_copy(update={"channel": "UNKNOWN"})})
        return self


class EventValidationResult(BaseModel):
    valid: bool
    envelope: EventEnvelope | None = None
    errors: list[dict[str, Any]] = Field(default_factory=list)


def validate_event(raw: dict[str, Any]) -> EventValidationResult:
    from pydantic import ValidationError

    try:
        env = EventEnvelope.model_validate(raw)
        return EventValidationResult(valid=True, envelope=env.upcast())
    except ValidationError as exc:
        errors = [{"loc": ".".join(str(p) for p in e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        return EventValidationResult(valid=False, errors=errors)
