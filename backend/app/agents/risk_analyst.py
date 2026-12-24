"""Agent 3 — Risk Analyst Agent.

Computes a deterministic rule-based score, then asks the LLM (mock or Azure OpenAI) only to
EXPLAIN it. Output is strictly separated into: verified source facts, deterministic rule outputs,
AI interpretations, and unknown/unavailable information. LLM output is schema-validated; if it is
invalid, attempts to alter the score, or the provider is unavailable, a deterministic template is
used instead and the fallback is flagged.
"""
from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from app.agents.base import AgentContext
from app.agents.risk_rules import RULE_SET_VERSION, evaluate_rules, risk_level_for, score, verified_facts
from app.core.logging import get_logger
from app.llm.provider import SYSTEM_PROMPT, LLMOutputInvalid, LLMUnavailable, MockLLMProvider, get_llm_provider
from app.llm.sanitizer import sanitize_context
from app.policies.risk_policy import active_policy
from app.schemas.agents import EvidenceRecord, LLMRiskExplanation

log = get_logger("finflow.agent.risk")


class RiskAnalysisOutput(BaseModel):
    risk_score: int
    risk_level: str
    rule_set_version: str = RULE_SET_VERSION
    indicators: list[dict[str, Any]]
    verified_facts: list[dict[str, Any]]
    ai_summary: str
    ai_interpretations: list[str]
    hypotheses: list[dict[str, Any]]
    missing_information: list[str]
    recommended_actions: list[dict[str, Any]]
    security_flags: list[str] = Field(default_factory=list)
    llm_provider: str
    llm_model: str | None
    llm_output_valid: bool


_LEVEL_RE = re.compile(r"\b(low|medium|high|critical)[- ](risk|severity|priority)\b", re.I)
_SCORE_RE = re.compile(r"\b(?:risk )?score (?:of |is |was |=|:)\s*(\d{1,3})\b", re.I)


def _check_stated_level(explanation: LLMRiskExplanation, level: str, total: int) -> None:
    """Narrative must not contradict the deterministic result in other phrasings ("low risk", "score of 20")."""
    for text in [explanation.summary, *explanation.interpretations]:
        stated = {m.group(1).upper() for m in _LEVEL_RE.finditer(text)}
        if stated - {level}:
            raise LLMOutputInvalid(f"model narrative states risk level {sorted(stated)} but the rule engine computed {level}")
        if any(int(m.group(1)) != total for m in _SCORE_RE.finditer(text)):
            raise LLMOutputInvalid("model narrative states a different risk score")


def _check_grounding(explanation: LLMRiskExplanation, indicators: list[Any]) -> None:
    """Hypotheses may only cite indicators that exist, and may only claim *support* from indicators that actually
    triggered. A model that invents or misattributes evidence is rejected and the deterministic template is used."""
    known = {i.code for i in indicators}
    fired = {i.code for i in indicators if i.triggered}
    for h in explanation.hypotheses:
        unknown = (set(h.supporting_indicators) | set(h.contradicting_indicators)) - known
        if unknown:
            raise LLMOutputInvalid(f"hypothesis cites unknown indicators: {sorted(unknown)}")
        misattributed = set(h.supporting_indicators) - fired - {i.code for i in indicators if not i.triggered and i.data_available}
        if h.plausibility == "more_plausible" and not (set(h.supporting_indicators) & fired):
            raise LLMOutputInvalid("hypothesis rated more plausible without any triggered supporting indicator")
        if misattributed:
            raise LLMOutputInvalid(f"hypothesis cites unevaluated indicators as support: {sorted(misattributed)}")


class RiskAnalystAgent:
    def __init__(self, ctx: AgentContext, *, sanitize: bool = True) -> None:
        self.ctx = ctx
        self.sanitize = sanitize  # disabled only in tests proving the policy gateway is an independent control

    async def analyze(self, *, evidence: list[dict[str, Any]], alert_count: int, missing_evidence: list[str],
                      case_summary: dict[str, Any]) -> RiskAnalysisOutput:
        records = [EvidenceRecord.model_validate(e) for e in evidence]
        async with self.ctx.session_factory() as s:
            policy = await active_policy(s)
        indicators = evaluate_rules(records, alert_count, policy.parameters)
        total = score(indicators)
        level = risk_level_for(total, policy.parameters)
        facts = verified_facts(records)

        untrusted = {
            "merchant_descriptions": [r.facts.get("description_untrusted") for r in records
                                      if r.evidence_type == "MERCHANT" and r.facts.get("description_untrusted")],
        }
        flags: list[str] = []
        if self.sanitize:
            untrusted, flags = sanitize_context(untrusted)
        # Facts, indicator explanations and the case summary embed connector-sourced strings (merchant names,
        # categories, device labels). They are system-verified *values* but still attacker-influenced text, so
        # they get the same neutralisation as free text before they reach the model.
        derived: dict[str, Any] = {
            "case": case_summary,
            "indicators": [i.model_dump(include={"code", "name", "triggered", "explanation", "data_available"}) for i in indicators],
            "facts": [f["statement"] for f in facts],
            "missing_evidence": missing_evidence,
        }
        if self.sanitize:
            derived, derived_flags = sanitize_context(derived)
            flags.extend(f for f in derived_flags if f not in flags)
        context = {
            **derived,
            "risk_score": total,
            "risk_level": level,
            "untrusted_external_text": untrusted,
        }
        security_flags = [f"prompt_injection_detected:{f}" for f in flags]

        provider = get_llm_provider()
        valid = True
        try:
            if flags:
                # Injection was detected in source data. The score is unaffected, but attacker-controlled text is not sent
                # to a model whose narrative analysts would read: the deterministic template is used instead.
                raise LLMOutputInvalid("prompt injection detected in source data; model narrative not used")
            explanation = await provider.generate_structured(system_prompt=SYSTEM_PROMPT, context=context, schema=LLMRiskExplanation)
            claimed = [int(m) for m in re.findall(r"\b(\d{1,3})\s*/\s*100\b", explanation.summary)]
            if any(c != total for c in claimed):
                raise LLMOutputInvalid("LLM summary stated a risk score different from the deterministic score")
            _check_grounding(explanation, indicators)
            _check_stated_level(explanation, level, total)

            provider_name, model = provider.name, provider.model
        except (LLMOutputInvalid, LLMUnavailable) as exc:
            log.warning("LLM explanation rejected; using deterministic template", extra={"reason": str(exc)[:200]})
            security_flags.append(f"llm_fallback:{type(exc).__name__}")
            valid = False
            explanation = await MockLLMProvider().generate_structured(system_prompt=SYSTEM_PROMPT, context=context, schema=LLMRiskExplanation)
            provider_name, model = f"{provider.name}->deterministic_template", "template-v1"

        # Model-suggested gaps are labelled so they cannot pass for system-detected missing evidence.
        model_gaps = [m if m in missing_evidence else f"AI-suggested (unverified): {m}" for m in explanation.missing_information]
        missing = list(dict.fromkeys([*missing_evidence, *model_gaps]))
        unavailable_ind = [f"Indicator '{i.name}' could not be evaluated: source data unavailable" for i in indicators if not i.data_available]
        missing = list(dict.fromkeys([*missing, *unavailable_ind]))
        return RiskAnalysisOutput(
            risk_score=total, risk_level=level, rule_set_version=policy.version, indicators=[i.model_dump() for i in indicators], verified_facts=facts,
            ai_summary=explanation.summary, ai_interpretations=explanation.interpretations,
            hypotheses=[h.model_dump() for h in explanation.hypotheses], missing_information=missing,
            recommended_actions=[a.model_dump() for a in explanation.recommended_actions], security_flags=security_flags,
            llm_provider=provider_name, llm_model=model, llm_output_valid=valid,
        )
