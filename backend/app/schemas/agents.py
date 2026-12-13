"""Typed inputs/outputs for agents and the LLM structured-output contract."""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ------------------------------------------------------------------ evidence


class EvidenceRecord(BaseModel):
    evidence_ref: str
    evidence_type: str
    source_system: str
    source_record_id: str | None
    description: str
    facts: dict[str, Any] = Field(default_factory=dict)
    observed_at: str
    completeness: float = Field(ge=0, le=1)
    transaction_ref: str | None = None
    retrieval_status: str
    error_detail: str | None = None


# ------------------------------------------------------------------ risk


class RiskIndicator(BaseModel):
    code: str
    name: str
    triggered: bool
    weight: int
    score_contribution: int
    threshold: str
    observed_value: str | None
    explanation: str
    evidence_refs: list[str] = Field(default_factory=list)
    data_available: bool = True


class VerifiedFact(BaseModel):
    statement: str
    source_system: str
    source_record_id: str | None
    evidence_ref: str


class RecommendedAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_type: str = Field(..., max_length=60, pattern=r"^[A-Z_]+$")
    rationale: str = Field(..., max_length=500)


class Hypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., max_length=120)
    description: str = Field(..., max_length=800)
    supporting_indicators: list[str] = Field(default_factory=list)
    contradicting_indicators: list[str] = Field(default_factory=list)
    plausibility: Literal["more_plausible", "plausible", "less_plausible"]


_VERDICT_PATTERNS = [
    re.compile(p, re.I)
    for p in (
        r"\b(is|was|are|were) (definitely |certainly |clearly )?(fraud|fraudulent)\b",
        r"\bcommitted fraud\b",
        r"\bconfirmed fraud\b",
        r"\bguilty\b",
        r"\bthe customer is a fraudster\b",
    )
]


class LLMRiskExplanation(BaseModel):
    """Strict schema every LLM explanation must satisfy before it is used."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(..., min_length=20, max_length=2500)
    interpretations: list[str] = Field(default_factory=list, max_length=10)
    hypotheses: list[Hypothesis] = Field(..., min_length=2, max_length=5)
    missing_information: list[str] = Field(default_factory=list, max_length=15)
    recommended_actions: list[RecommendedAction] = Field(default_factory=list, max_length=10)

    @field_validator("interpretations", "missing_information")
    @classmethod
    def _item_length(cls, v: list[str]) -> list[str]:
        if any(len(item) > 600 for item in v):
            raise ValueError("list items must be at most 600 characters")
        return v

    @model_validator(mode="after")
    def _no_verdict_anywhere(self) -> LLMRiskExplanation:
        """Every piece of model text shown to an analyst — not only the summary — must avoid a fraud verdict."""
        texts = [("summary", self.summary), *(("interpretations", t) for t in self.interpretations),
                 *(("missing_information", t) for t in self.missing_information),
                 *(("hypotheses", f"{h.title} {h.description}") for h in self.hypotheses),
                 *(("recommended_actions", a.rationale) for a in self.recommended_actions)]
        for field, text in texts:
            if any(p.search(text) for p in _VERDICT_PATTERNS):
                raise ValueError(f"AI {field} must not contain a definitive fraud verdict")
        return self
