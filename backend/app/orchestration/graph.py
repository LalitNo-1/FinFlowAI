"""LangGraph investigation workflow.

START → validate_event → correlate_alerts → collect_evidence → [flag_missing_evidence] → analyze_risk
      → evaluate_policy → create_or_update_case → verify_case → END
Conditional edges route invalid events, duplicates, failed connectors, policy violations, write
failures and verification failures. Each node is a thin wrapper around one agent; every node run
is persisted as an AgentExecution, and the state is checkpointed after every node so a run can be
resumed after a crash.
"""
from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from sqlalchemy import select

from app.agents.alert_correlator import AlertCorrelatorAgent
from app.agents.base import (
    AGENT_ALERT_CORRELATOR,
    AGENT_CASE_ORCHESTRATOR,
    AGENT_EVIDENCE,
    AGENT_RISK_ANALYST,
    AGENT_SAFETY,
    AgentContext,
    ExecutionTracker,
)
from app.agents.case_orchestrator import CaseOrchestratorAgent
from app.agents.evidence_agent import EvidenceCollectionAgent
from app.agents.risk_analyst import RiskAnalystAgent
from app.agents.safety_verifier import SafetyVerificationAgent
from app.connectors.case_management import backoff_delay
from app.core.errors import ConflictError, ConnectorError
from app.core.logging import get_logger, redact
from app.models import DeadLetter, RiskAlert
from app.models.enums import AlertInvestigationStatus, AuditResult, ExecutionStatus
from app.orchestration.state import InvestigationState
from app.services import controls
from app.services.audit import Actor, record_audit

log = get_logger("finflow.workflow")

NodeResult = tuple[dict[str, Any], dict[str, Any], ExecutionStatus]
NodeFn = Callable[[AgentContext, InvestigationState], Awaitable[NodeResult]]
NODE_RETRIES = 2

# Test hook: node_name -> exception to raise (simulates an agent crash).
FAULTS: dict[str, Exception] = {}

# Nodes that write to the case system. The kill switch is re-checked immediately before them so an
# operator who engages it mid-run stops the write; the run is checkpointed and resumes on release.
WRITE_NODES = frozenset({"create_or_update_case"})


class InvestigationPaused(Exception):  # noqa: N818 - control-flow signal, not an error
    """Raised before a write node when the kill switch is engaged. Propagates out of the graph so the
    checkpoint keeps the write node pending; the runner marks the run paused."""


async def _kill_switch_engaged(ctx: AgentContext) -> bool:
    async with ctx.session_factory() as s:
        return await controls.get_control(s, controls.KILL_SWITCH)


def safe_error(exc: BaseException) -> str:
    """Error text persisted in executions/audit/case history: the exception type plus a short, redacted
    message. Connector/policy errors carry curated messages; anything else is reduced to its type so
    internal details (SQL, hostnames, payload fragments) never reach the UI."""
    if isinstance(exc, ConnectorError | ConflictError):
        return f"{type(exc).__name__}: {redact(str(exc))[:300]}"
    return f"{type(exc).__name__} (see server logs, error id {uuid.uuid4().hex[:12]})"


def _ctx(state: InvestigationState, config: RunnableConfig) -> AgentContext:
    conf = config.get("configurable", {})
    return AgentContext(session_factory=conf["session_factory"], run_id=state.run_id, correlation_id=state.correlation_id)


def agent_node(agent_name: str, node_name: str) -> Callable[[NodeFn], Callable[..., Awaitable[dict[str, Any]]]]:
    def deco(fn: NodeFn) -> Callable[..., Awaitable[dict[str, Any]]]:
        async def wrapper(state: InvestigationState, config: RunnableConfig) -> dict[str, Any]:
            ctx = _ctx(state, config)
            tracker = ExecutionTracker(ctx, agent_name, node_name, case_id=state.case_id, alert_id=state.alert_id,
                                       input_summary={"alert_ids": state.alert_ids[:10], "mode": state.mode, "trigger": state.trigger})
            await tracker.start()
            attempt = 0
            while True:
                try:
                    if node_name in WRITE_NODES and await _kill_switch_engaged(ctx):
                        await tracker.finish(ExecutionStatus.SKIPPED, output={"paused": True, "reason": "kill switch engaged"})
                        raise InvestigationPaused(node_name)
                    if node_name in FAULTS:
                        raise FAULTS[node_name]
                    update, output, status = await fn(ctx, state)
                    await tracker.finish(status, output=output, case_id=update.get("case_id") or state.case_id,
                                         correlation_id=update.get("correlation_id") or state.correlation_id)
                    update["executed_nodes"] = [*state.executed_nodes, node_name]
                    return update
                except InvestigationPaused:
                    raise
                except ConnectorError as exc:
                    # Write nodes are not retried here: their case-API writes already retry with reconcile-before-retry
                    # inside write_with_reconciliation, and a second retry layer would multiply attempts.
                    if isinstance(exc, ConflictError) or node_name in WRITE_NODES or attempt >= NODE_RETRIES:
                        return await _fail(tracker, state, node_name, agent_name, exc)
                    attempt += 1
                    tracker.retry_count = attempt
                    await asyncio.sleep(backoff_delay(ctx.settings.retry_backoff_seconds, attempt))
                except Exception as exc:  # noqa: BLE001 - every agent failure is recorded and routed
                    return await _fail(tracker, state, node_name, agent_name, exc)

        wrapper.__name__ = node_name
        return wrapper

    return deco


async def _fail(tracker: ExecutionTracker, state: InvestigationState, node: str, agent: str, exc: Exception) -> dict[str, Any]:
    msg = safe_error(exc)
    log.error("agent node failed", extra={"node": node, "agent": agent, "error": msg, "detail": redact(str(exc))[:1000]})
    await tracker.finish(ExecutionStatus.FAILED, error=msg)
    return {"error": {"node": node, "agent": agent, "message": msg, "type": type(exc).__name__},
            "executed_nodes": [*state.executed_nodes, node]}


async def _set_alert_status(ctx: AgentContext, alert_ids: list[str], status: AlertInvestigationStatus) -> None:
    if not alert_ids:
        return
    async with ctx.session_factory() as s:
        for a in (await s.execute(select(RiskAlert).where(RiskAlert.id.in_([uuid.UUID(x) for x in alert_ids])))).scalars():
            if a.investigation_status not in (AlertInvestigationStatus.DUPLICATE.value, AlertInvestigationStatus.CASED.value):
                a.investigation_status = status.value
        await s.commit()


# ------------------------------------------------------------------ nodes


@agent_node(AGENT_ALERT_CORRELATOR, "validate_event")
async def validate_event(ctx: AgentContext, state: InvestigationState) -> NodeResult:
    out = await AlertCorrelatorAgent(ctx).validate(alert_id=state.alert_id, case_id=state.case_id)
    actor = Actor.agent(AGENT_ALERT_CORRELATOR)
    if out.paused:
        await _set_alert_status(ctx, [state.alert_id] if state.alert_id else [], AlertInvestigationStatus.PAUSED)
        async with ctx.session_factory() as s:
            await record_audit(s, actor=actor, action="INVESTIGATION_PAUSED", entity_type="alert", entity_id=state.alert_id,
                               case_id=state.case_id, result=AuditResult.REJECTED, detail={"reason": out.errors})
            await s.commit()
        return {"outcome": "PAUSED", "validation_errors": out.errors}, {"paused": True}, ExecutionStatus.SKIPPED
    if not out.valid:
        async with ctx.session_factory() as s:
            if state.alert_id:
                a = await s.get(RiskAlert, uuid.UUID(state.alert_id))
                if a:
                    a.investigation_status = AlertInvestigationStatus.FAILED.value
                s.add(DeadLetter(event_id=str(a.event_id) if a else None, reason="WORKFLOW_VALIDATION_FAILED",
                                 errors=[{"msg": e} for e in out.errors], payload={"alert_id": state.alert_id}))
            await record_audit(s, actor=actor, action="EVENT_REJECTED", entity_type="alert", entity_id=state.alert_id,
                               case_id=state.case_id, result=AuditResult.REJECTED, detail={"errors": out.errors})
            await s.commit()
        return {"outcome": "INVALID", "validation_errors": out.errors}, {"errors": out.errors}, ExecutionStatus.FAILED
    await _set_alert_status(ctx, out.alert_ids if state.alert_id else [], AlertInvestigationStatus.IN_PROGRESS)
    return ({"alert_ids": out.alert_ids, "account_token": out.account_token},
            {"valid": True, "alert_count": len(out.alert_ids)}, ExecutionStatus.SUCCEEDED)


@agent_node(AGENT_ALERT_CORRELATOR, "correlate_alerts")
async def correlate_alerts(ctx: AgentContext, state: InvestigationState) -> NodeResult:
    out = await AlertCorrelatorAgent(ctx).correlate(alert_id=state.alert_id, case_id=state.case_id)
    update: dict[str, Any] = {
        "correlation_id": out.correlation_id, "correlation_key": out.correlation_key, "idempotency_key": out.idempotency_key,
        "alert_ids": out.alert_ids, "mode": out.mode, "case_id": out.case_id, "duplicate_of": out.duplicate_of,
        "window_start": out.window_start.isoformat() if out.window_start else None,
        "window_end": out.window_end.isoformat() if out.window_end else None,
    }
    actor = Actor.agent(AGENT_ALERT_CORRELATOR)
    async with ctx.session_factory() as s:
        if out.outcome == "DUPLICATE":
            update["outcome"] = "DUPLICATE"
            await record_audit(s, actor=actor, action="ALERT_DUPLICATE_DETECTED", entity_type="alert", entity_id=state.alert_id,
                               case_id=out.case_id, correlation_id=out.correlation_id, result=AuditResult.SUCCESS,
                               detail={"duplicate_of": out.duplicate_of, "note": "no new investigation created"})
        elif out.outcome == "ALREADY_COVERED":
            update["outcome"] = "ALREADY_COVERED"
            await record_audit(s, actor=actor, action="ALERT_ALREADY_CORRELATED", entity_type="alert", entity_id=state.alert_id,
                               case_id=out.case_id, correlation_id=out.correlation_id,
                               detail={"note": "alert was investigated as part of its correlation group"})
        else:
            await record_audit(s, actor=actor, action="ALERTS_CORRELATED", entity_type="correlation_group", entity_id=out.correlation_id,
                               case_id=out.case_id, correlation_id=out.correlation_id,
                               detail={"outcome": out.outcome, "alert_count": len(out.alert_ids), "correlation_key": out.correlation_key,
                                       "window_minutes": ctx.settings.correlation_window_minutes})
        await s.commit()
    return update, {"outcome": out.outcome, "alert_count": len(out.alert_ids), "mode": out.mode}, ExecutionStatus.SUCCEEDED


@agent_node(AGENT_EVIDENCE, "collect_evidence")
async def collect_evidence(ctx: AgentContext, state: InvestigationState) -> NodeResult:
    out = await EvidenceCollectionAgent(ctx).collect(alert_ids=state.alert_ids, case_id=state.case_id)
    async with ctx.session_factory() as s:
        await record_audit(s, actor=Actor.agent(AGENT_EVIDENCE), action="EVIDENCE_COLLECTED", entity_type="correlation_group",
                           entity_id=state.correlation_id, case_id=state.case_id, correlation_id=state.correlation_id,
                           result=AuditResult.SUCCESS if out.is_complete else AuditResult.FAILURE,
                           detail={"records": len(out.records), "completeness": out.completeness,
                                   "connector_failures": out.connector_failures, "missing": out.missing[:10]})
        await s.commit()
    return (
        {"evidence": [r.model_dump() for r in out.records], "evidence_completeness": out.completeness,
         "evidence_complete": out.is_complete, "missing_evidence": out.missing, "connector_failures": out.connector_failures,
         "total_amount": out.total_amount, "currency": out.currency, "primary_transaction_ref": out.primary_transaction_ref,
         "account_token": out.account_token or state.account_token},
        {"records": len(out.records), "completeness": out.completeness, "complete": out.is_complete,
         "missing": len(out.missing), "connector_failures": out.connector_failures},
        ExecutionStatus.SUCCEEDED,
    )


@agent_node(AGENT_EVIDENCE, "flag_missing_evidence")
async def flag_missing_evidence(ctx: AgentContext, state: InvestigationState) -> NodeResult:
    async with ctx.session_factory() as s:
        await record_audit(s, actor=Actor.agent(AGENT_EVIDENCE), action="EVIDENCE_INCOMPLETE", entity_type="correlation_group",
                           entity_id=state.correlation_id, case_id=state.case_id, correlation_id=state.correlation_id,
                           result=AuditResult.FAILURE,
                           detail={"missing": state.missing_evidence[:20], "connector_failures": state.connector_failures,
                                   "note": "case will be marked evidence-incomplete; no facts fabricated"})
        await s.commit()
    return ({"required_actions": ["REQUEST_ADDITIONAL_INFORMATION"]},
            {"missing": len(state.missing_evidence), "connector_failures": state.connector_failures}, ExecutionStatus.SUCCEEDED)


@agent_node(AGENT_RISK_ANALYST, "analyze_risk")
async def analyze_risk(ctx: AgentContext, state: InvestigationState) -> NodeResult:
    txn_count = sum(1 for e in state.evidence if e["evidence_type"] == "TRANSACTION" and e["retrieval_status"] == "RETRIEVED")
    out = await RiskAnalystAgent(ctx).analyze(
        evidence=state.evidence, alert_count=len(state.alert_ids), missing_evidence=state.missing_evidence,
        case_summary={"account_token": state.account_token, "alert_count": len(state.alert_ids), "transaction_count": txn_count,
                      "total_amount": state.total_amount, "currency": state.currency},
    )
    return ({"analysis": out.model_dump()},
            {"risk_score": out.risk_score, "risk_level": out.risk_level,
             "triggered": [i["code"] for i in out.indicators if i["triggered"]], "llm_provider": out.llm_provider,
             "llm_output_valid": out.llm_output_valid, "security_flags": out.security_flags},
            ExecutionStatus.SUCCEEDED)


@agent_node(AGENT_SAFETY, "evaluate_policy")
async def evaluate_policy(ctx: AgentContext, state: InvestigationState) -> NodeResult:
    assert state.analysis is not None
    required = ["CREATE_CASE" if state.mode == "create" else "UPDATE_CASE", "ATTACH_EVIDENCE", "ATTACH_ANALYSIS", "ASSIGN_CASE",
                *state.required_actions]
    ev = await SafetyVerificationAgent(ctx).evaluate_actions(
        required=required, proposed=state.analysis.get("recommended_actions", []), case_id=state.case_id, proposer=AGENT_RISK_ANALYST)
    analysis = dict(state.analysis)
    if ev.blocked:
        analysis["security_flags"] = [*analysis.get("security_flags", []),
                                      *[f"prohibited_action_blocked:{b['action_type']}" for b in ev.blocked]]
    status = ExecutionStatus.SUCCEEDED if not ev.blocked else ExecutionStatus.BLOCKED
    return ({"policy": ev.model_dump(), "analysis": analysis, "required_actions": required},
            {"approved": ev.approved, "blocked": [b["action_type"] for b in ev.blocked], "required_ok": ev.required_ok}, status)


@agent_node(AGENT_CASE_ORCHESTRATOR, "create_or_update_case")
async def create_or_update_case(ctx: AgentContext, state: InvestigationState) -> NodeResult:
    out = await CaseOrchestratorAgent(ctx).create_or_update(state)
    return ({"case_id": out.case_id, "case_write": out.model_dump()},
            {"case_ref": out.case_ref, "mode": out.mode, "attempts": out.attempts, "reconciled": out.reconciled,
             "assigned_to": out.assigned_to}, ExecutionStatus.SUCCEEDED)


@agent_node(AGENT_SAFETY, "verify_case")
async def verify_case(ctx: AgentContext, state: InvestigationState) -> NodeResult:
    assert state.case_write is not None
    result = await SafetyVerificationAgent(ctx).verify_investigation_write(state.case_write)
    if not result.passed:
        await CaseOrchestratorAgent(ctx).escalate(uuid.UUID(state.case_write["case_id"]),
                                                  f"Read-back verification failed: {', '.join(result.failed_checks())}",
                                                  correlation_id=state.correlation_id, actor=Actor.agent(AGENT_SAFETY),
                                                  verification=result.model_dump(mode="json"), key=f"escalate:{ctx.run_id}:verify_case")
        outcome = "ESCALATED"
    else:
        outcome = "CASE_CREATED" if state.mode == "create" else "CASE_UPDATED"
        # An escalation the Risk Analyst recommended and the policy gateway approved is carried out here, after the
        # write is verified (escalation only routes the case to the supervisor queue; it is never an adverse action).
        approved = set((state.policy or {}).get("approved", []))
        recommended = {a.get("action_type") for a in (state.analysis or {}).get("recommended_actions", [])}
        if "ESCALATE_CASE" in approved and "ESCALATE_CASE" in recommended and result.final_status != "ESCALATED":
            rationale = next((a.get("rationale", "") for a in state.analysis["recommended_actions"]  # type: ignore[index]
                              if a.get("action_type") == "ESCALATE_CASE"), "")
            await CaseOrchestratorAgent(ctx).escalate(uuid.UUID(state.case_write["case_id"]),
                                                      f"Risk Analyst recommended escalation (policy-approved): {rationale}"[:300],
                                                      correlation_id=state.correlation_id, actor=Actor.agent(AGENT_CASE_ORCHESTRATOR),
                                                      key=f"escalate:{ctx.run_id}:recommendation")
            outcome = "CASE_ESCALATED_ON_RECOMMENDATION"
    return ({"verification": result.model_dump(mode="json"), "outcome": outcome},
            {"passed": result.passed, "failed_checks": result.failed_checks(), "final_status": result.final_status},
            ExecutionStatus.SUCCEEDED if result.passed else ExecutionStatus.FAILED)


@agent_node(AGENT_SAFETY, "handle_failure")
async def handle_failure(ctx: AgentContext, state: InvestigationState) -> NodeResult:
    if state.error:
        reason = f"{state.error.get('agent')} failed at {state.error.get('node')}: {state.error.get('message')}"
    elif state.policy and not state.policy.get("required_ok"):
        reason = "Policy gateway did not approve required workflow actions"
    else:
        reason = "Investigation could not complete"
    orch = CaseOrchestratorAgent(ctx)
    if state.case_id:
        await orch.escalate(uuid.UUID(state.case_id), reason, correlation_id=state.correlation_id, actor=Actor.agent(AGENT_SAFETY),
                            key=f"escalate:{ctx.run_id}:handle_failure")
        case_id = state.case_id
    else:
        cid = await orch.create_exception_case(state, reason)
        case_id = str(cid) if cid else None
        if cid is None:
            await _set_alert_status(ctx, [state.alert_id] if state.alert_id else [], AlertInvestigationStatus.FAILED)
    return ({"outcome": "FAILED_ESCALATED", "case_id": case_id}, {"reason": reason[:300], "case_id": case_id}, ExecutionStatus.SUCCEEDED)


# ------------------------------------------------------------------ routing


def route_after_validate(s: InvestigationState) -> str:
    if s.error:
        return "handle_failure"
    return END if s.outcome in ("INVALID", "PAUSED") else "correlate_alerts"


def route_after_correlate(s: InvestigationState) -> str:
    if s.error:
        return "handle_failure"
    return END if s.outcome in ("DUPLICATE", "ALREADY_COVERED") else "collect_evidence"


def route_after_collect(s: InvestigationState) -> str:
    if s.error:
        return "handle_failure"
    if not any(e["evidence_type"] == "TRANSACTION" and e["retrieval_status"] == "RETRIEVED" for e in s.evidence):
        # Failed connector / no transaction facts at all: cannot analyse without fabricating — escalate to a human.
        return "handle_failure"
    return "flag_missing_evidence" if not s.evidence_complete else "analyze_risk"


def route_after_analyze(s: InvestigationState) -> str:
    return "handle_failure" if s.error else "evaluate_policy"


def route_after_policy(s: InvestigationState) -> str:
    if s.error or not (s.policy and s.policy.get("required_ok")):
        return "handle_failure"
    return "create_or_update_case"


def route_after_write(s: InvestigationState) -> str:
    return "handle_failure" if s.error else "verify_case"


def route_after_verify(s: InvestigationState) -> str:
    return "handle_failure" if s.error else END


def build_graph() -> StateGraph:
    g = StateGraph(InvestigationState)
    for fn in (validate_event, correlate_alerts, collect_evidence, flag_missing_evidence, analyze_risk, evaluate_policy,
               create_or_update_case, verify_case, handle_failure):
        g.add_node(fn.__name__, fn)
    g.add_edge(START, "validate_event")
    g.add_conditional_edges("validate_event", route_after_validate, ["correlate_alerts", "handle_failure", END])
    g.add_conditional_edges("correlate_alerts", route_after_correlate, ["collect_evidence", "handle_failure", END])
    g.add_conditional_edges("collect_evidence", route_after_collect, ["analyze_risk", "flag_missing_evidence", "handle_failure"])
    g.add_edge("flag_missing_evidence", "analyze_risk")
    g.add_conditional_edges("analyze_risk", route_after_analyze, ["evaluate_policy", "handle_failure"])
    g.add_conditional_edges("evaluate_policy", route_after_policy, ["create_or_update_case", "handle_failure"])
    g.add_conditional_edges("create_or_update_case", route_after_write, ["verify_case", "handle_failure"])
    g.add_conditional_edges("verify_case", route_after_verify, ["handle_failure", END])
    g.add_edge("handle_failure", END)
    return g


def compile_graph(checkpointer: Any, **kwargs: Any) -> Any:
    return build_graph().compile(checkpointer=checkpointer, **kwargs)
