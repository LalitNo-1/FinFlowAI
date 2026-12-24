"""Versioned risk policy: the thresholds, weights and references the deterministic rules use.

A policy version tunes *how risk is scored and when a raw transaction raises an alert*. It cannot change what the
platform is allowed to do: the prohibited-action list lives in code (``gateway.py``) and is not a parameter.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import RiskPolicyVersion

BUILT_IN_VERSION = "rules-2026.12-v2"
PUBLISHED = "PUBLISHED"

INDICATOR_CODES = ("VELOCITY_BURST", "NEW_DEVICE", "AMOUNT_ANOMALY", "HIGH_RISK_MCC", "PRIOR_ALERTS", "GEO_MISMATCH", "CORRELATED_ALERTS",
                   "CUSTOMER_REPORT", "AUTH_FAILED", "SHARED_DEVICE")
IndicatorCode = Literal["VELOCITY_BURST", "NEW_DEVICE", "AMOUNT_ANOMALY", "HIGH_RISK_MCC", "PRIOR_ALERTS", "GEO_MISMATCH", "CORRELATED_ALERTS",
                        "CUSTOMER_REPORT", "AUTH_FAILED", "SHARED_DEVICE"]
SignalCode = Literal["customer_report", "velocity", "shared_device", "new_device", "amount_anomaly", "auth_failed", "geo_mismatch"]


class RiskParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$", description="Currency of amount_floor and of accepted transactions")
    velocity_window_minutes: int = Field(default=5, ge=1, le=120)
    velocity_min_count: int = Field(default=3, ge=2, le=50)
    new_device_hours: int = Field(default=24, ge=1, le=720)
    amount_multiplier: Decimal = Field(default=Decimal("3"), ge=Decimal("1.1"), le=100)
    amount_floor: Decimal = Field(default=Decimal("200"), ge=0, le=1_000_000)
    shared_device_accounts: int = Field(default=3, ge=2, le=50, description="Distinct accounts on one device in 30 days")
    high_risk_mccs: dict[str, str] = Field(default_factory=lambda: {
        "5732": "Electronics stores", "5734": "Computer software stores", "5944": "Jewelry stores", "6051": "Crypto / quasi-cash",
        "4829": "Money transfer"})
    weights: dict[IndicatorCode, int] = Field(default_factory=lambda: {
        "VELOCITY_BURST": 25, "NEW_DEVICE": 20, "AMOUNT_ANOMALY": 20, "HIGH_RISK_MCC": 10, "PRIOR_ALERTS": 10, "GEO_MISMATCH": 10,
        "CORRELATED_ALERTS": 5, "CUSTOMER_REPORT": 30, "AUTH_FAILED": 15, "SHARED_DEVICE": 15})
    medium_from: int = Field(default=30, ge=1, le=100)
    high_from: int = Field(default=60, ge=1, le=100)
    critical_from: int = Field(default=85, ge=1, le=100)
    # Raw feed: a transaction raises an alert when the points of its signals reach alert_threshold.
    min_history: int = Field(default=5, ge=1, le=100, description="Earlier payments needed before an amount is called unusual")
    alert_threshold: int = Field(default=2, ge=1, le=10)
    alert_points: dict[SignalCode, int] = Field(default_factory=lambda: {
        "customer_report": 3, "velocity": 1, "shared_device": 2, "new_device": 1, "amount_anomaly": 1, "auth_failed": 1, "geo_mismatch": 1})

    @field_validator("high_risk_mccs")
    @classmethod
    def _mccs(cls, v: dict[str, str]) -> dict[str, str]:
        if any(not (len(k) == 4 and k.isdigit()) or not 0 < len(name) <= 60 for k, name in v.items()):
            raise ValueError("merchant category codes are four digits with a short name")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> RiskParameters:
        if not self.medium_from < self.high_from < self.critical_from:
            raise ValueError("levels must increase: medium_from < high_from < critical_from")
        if set(self.weights) != set(INDICATOR_CODES):
            raise ValueError("weights must cover every indicator")
        if any(not 0 <= w <= 100 for w in self.weights.values()) or any(not 0 <= p <= 10 for p in self.alert_points.values()):
            raise ValueError("weights must be 0-100 and alert points 0-10")
        if len(self.alert_points) != 7:
            raise ValueError("alert_points must cover every signal")
        if self.alert_points["customer_report"] < self.alert_threshold:
            raise ValueError("a customer's report of an unauthorised payment must always raise an alert")
        return self


class PolicyReference(BaseModel):
    """Where a rule comes from. The platform stores and shows it; it does not check that it is current or correct."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=200)
    clause: str | None = Field(default=None, max_length=200)
    url: HttpUrl | None = None
    summary: str | None = Field(default=None, max_length=1000)
    applies_to: list[IndicatorCode] = Field(default_factory=list)
    compliance_reviewed: bool = False

    @field_validator("url")
    @classmethod
    def _https(cls, v: HttpUrl | None) -> HttpUrl | None:
        if v is not None and v.scheme != "https":
            raise ValueError("reference links must use https")
        return v


class RiskPolicy(BaseModel):
    version: str = BUILT_IN_VERSION
    parameters: RiskParameters = Field(default_factory=RiskParameters)
    references: list[PolicyReference] = Field(default_factory=list)


def from_row(row: RiskPolicyVersion) -> RiskPolicy:
    return RiskPolicy(version=row.version, parameters=RiskParameters.model_validate(row.parameters),
                      references=[PolicyReference.model_validate(r) for r in row.references or []])


async def active_policy(session: AsyncSession) -> RiskPolicy:
    """The published version, or the built-in defaults when none has been published."""
    row = (await session.execute(select(RiskPolicyVersion).where(RiskPolicyVersion.status == PUBLISHED))).scalar_one_or_none()
    return from_row(row) if row else RiskPolicy()


def stored(parameters: RiskParameters, references: list[PolicyReference]) -> dict[str, Any]:
    return {"parameters": parameters.model_dump(mode="json"), "references": [r.model_dump(mode="json") for r in references]}
