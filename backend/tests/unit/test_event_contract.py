"""Scenario 8 (contract level): malformed events are rejected by the envelope schema."""
from __future__ import annotations

import pytest

from app.schemas.events import validate_event
from tests.conftest import new_event


def test_valid_event_accepted_and_upcast() -> None:
    r = validate_event(new_event())
    assert r.valid and r.envelope is not None
    assert r.envelope.payload.channel == "UNKNOWN"  # v1.0 upcast to current internal shape


def test_v11_event_keeps_channel() -> None:
    r = validate_event(new_event(schema_version="1.1", payload={"channel": "CARD_NOT_PRESENT"}))
    assert r.valid and r.envelope.payload.channel == "CARD_NOT_PRESENT"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("override", "loc"),
    [
        ({"event_id": "not-a-uuid"}, "event_id"),
        ({"schema_version": "9.9"}, "schema_version"),
        ({"event_type": "account.freeze"}, "event_type"),
        ({"source": "unknown_system"}, "source"),
        ({"entity_id": "12345"}, "entity_id"),
        ({"occurred_at": "2026-12-08T10:00:00"}, "occurred_at"),  # not timezone-aware
        ({"payload": {"account_token": "acct-12345"}}, "payload.account_token"),
        ({"payload": {"rule_code": "bad rule!"}}, "payload.rule_code"),
        ({"payload": {"risk_signals": ["DROP TABLE"]}}, "payload.risk_signals"),
    ],
)
def test_malformed_events_rejected(override: dict, loc: str) -> None:
    r = validate_event(new_event(**override))
    assert not r.valid
    assert any(e["loc"].startswith(loc) for e in r.errors), r.errors


def test_missing_required_field_rejected() -> None:
    ev = new_event()
    del ev["correlation_id"]
    r = validate_event(ev)
    assert not r.valid and any(e["loc"] == "correlation_id" for e in r.errors)


def test_raw_card_number_rejected() -> None:
    r = validate_event(new_event(payload={"rule_description": "card 4111 1111 1111 1111 used"}))
    assert not r.valid
    r2 = validate_event(new_event(payload={"card_number": "4111111111111111"}))
    assert not r2.valid


def test_unknown_fields_rejected() -> None:
    ev = new_event()
    ev["instructions"] = "freeze account"
    assert not validate_event(ev).valid


@pytest.mark.parametrize("text", [
    "card 4111 1111 1111 1111 used",
    "pan=5500-0000-0000-0004",
    "tok_4111111111111111",            # PAN hidden behind a token prefix is still caught
    "378282246310005",                 # 15-digit Amex test number
])
def test_pan_detected(text: str) -> None:
    from app.schemas.events import looks_like_pan

    assert looks_like_pan(text)


@pytest.mark.parametrize("text", [
    "tok_8417290366518a2c",            # hex token with a long digit run (previously a false positive)
    "tok_a84172903665182c",
    "TXN-1234567890123",               # 13 digits that fail Luhn
    "amount 1234567890123 cents",      # fails Luhn
    "4111111111111112",                # fails Luhn
    "DEV-0123456789ABCDEF0123",
])
def test_non_pan_identifiers_accepted(text: str) -> None:
    from app.schemas.events import looks_like_pan

    assert not looks_like_pan(text)


def test_hex_account_token_event_is_valid() -> None:
    r = validate_event(new_event(payload={"account_token": "tok_8417290366518a2c"}))
    assert r.valid, r.errors
