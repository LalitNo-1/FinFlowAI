"""Runs (or resumes) the investigation workflow and records the supervisor-level execution."""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.base import AGENT_SUPERVISOR, AgentContext, ExecutionTracker
from app.core.logging import correlation_id_var, get_logger
from app.database.base import utcnow
from app.models import AgentExecution, InvestigationCase, RiskAlert
from app.models.enums import AlertInvestigationStatus, AuditResult, ExecutionStatus
from app.orchestration.checkpoint import get_checkpointer
from app.orchestration.graph import InvestigationPaused, compile_graph, safe_error
from app.orchestration.run_lease import run_lease, serial_lock
from app.orchestration.state import InvestigationState
from app.services.audit import Actor, record_audit

log = get_logger("finflow.runner")

_graph_cache: dict[int, Any] = {}


def _graph() -> Any:
    cp = get_checkpointer()
    key = id(cp)
    if key not in _graph_cache:
        _graph_cache.clear()
        _graph_cache[key] = compile_graph(cp)
    return _graph_cache[key]


async def _link_run_to_case(sf: async_sessionmaker[AsyncSession], run_id: str, case_id: str, correlation_id: str | None) -> None:
    """Steps that ran before the case existed (validation, correlation, evidence, risk, policy) are linked to the
    case once it is known, so the case's agent timeline shows the complete workflow run."""
    async with sf() as s:
        await s.execute(update(AgentExecution).where(AgentExecution.workflow_run_id == run_id, AgentExecution.case_id.is_(None))
                        .values(case_id=uuid.UUID(str(case_id))))
        if correlation_id:
            await s.execute(update(AgentExecution).where(AgentExecution.workflow_run_id == run_id, AgentExecution.correlation_id.is_(None))
                            .values(correlation_id=uuid.UUID(str(correlation_id))))
        await s.commit()


async def run_investigation(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    alert_id: str | None = None,
    case_id: str | None = None,
    trigger: str = "alert",
    thread_id: str | None = None,
    graph: Any = None,
) -> dict[str, Any]:
    """Run the workflow for an alert (or a case re-investigation).

    If a checkpoint exists for the thread with pending nodes, the run is RESUMED from the last
    completed node instead of restarting — no node that already committed work is re-executed.
    """
    graph = graph or _graph()
    if thread_id is None:
        thread_id = f"alert:{alert_id}" if alert_id else f"case:{case_id}:{uuid.uuid4().hex[:8]}"
    async with run_lease(session_factory, thread_id) as acquired:
        if not acquired:
            # Another worker/replica is running this thread (duplicate delivery or startup recovery race).
            log.info("workflow thread already running elsewhere; skipping", extra={"thread_id": thread_id})
            return {"outcome": "ALREADY_RUNNING", "thread_id": thread_id, "resumed": False}
        token = await _account_token(session_factory, alert_id, case_id)
        async with serial_lock(session_factory, f"account:{token}" if token else None):
            return await _run_locked(session_factory, graph, alert_id=alert_id, case_id=case_id, trigger=trigger, thread_id=thread_id)


async def _account_token(sf: async_sessionmaker[AsyncSession], alert_id: str | None, case_id: str | None) -> str | None:
    try:
        async with sf() as s:
            if alert_id:
                a = await s.get(RiskAlert, uuid.UUID(alert_id))
                return a.account_token if a else None
            if case_id:
                c = await s.get(InvestigationCase, uuid.UUID(case_id))
                return c.account_token if c else None
    except ValueError:
        return None
    return None


async def _interrupt_stale_steps(sf: async_sessionmaker[AsyncSession], thread_id: str) -> int:
    """Executions left RUNNING by a crashed worker. We hold the thread's lease, so nothing else is running them."""
    async with sf() as s:
        res = await s.execute(update(AgentExecution).where(AgentExecution.workflow_run_id == thread_id,
                                                            AgentExecution.status == ExecutionStatus.RUNNING.value)
                              .values(status=ExecutionStatus.FAILED.value, finished_at=utcnow(),
                                      error="Interrupted: worker stopped before this step finished; resumed from checkpoint"))
        await s.commit()
        return res.rowcount or 0


async def _mark_paused(sf: async_sessionmaker[AsyncSession], alert_id: str | None, case_id: str | None, thread_id: str) -> None:
    async with sf() as s:
        if alert_id:
            ids = [uuid.UUID(alert_id)]
        elif case_id:
            ids = list((await s.execute(select(RiskAlert.id).where(RiskAlert.case_id == uuid.UUID(case_id)))).scalars())
        else:
            ids = []
        for a in (await s.execute(select(RiskAlert).where(RiskAlert.id.in_(ids)))).scalars() if ids else []:
            if a.investigation_status in (AlertInvestigationStatus.QUEUED.value, AlertInvestigationStatus.IN_PROGRESS.value):
                a.investigation_status = AlertInvestigationStatus.PAUSED.value
        await record_audit(s, actor=Actor.system("workflow"), action="INVESTIGATION_PAUSED", entity_type="workflow", entity_id=thread_id,
                           case_id=case_id, result=AuditResult.REJECTED,
                           detail={"reason": "kill switch engaged before a case write; run checkpointed"})
        await s.commit()


async def _run_locked(session_factory: async_sessionmaker[AsyncSession], graph: Any, *, alert_id: str | None,
                      case_id: str | None, trigger: str, thread_id: str) -> dict[str, Any]:
    config: dict[str, Any] = {"configurable": {"thread_id": thread_id, "session_factory": session_factory}, "recursion_limit": 30}

    snapshot = await graph.aget_state(config)
    resuming = bool(snapshot and snapshot.next)
    if resuming:
        stale = await _interrupt_stale_steps(session_factory, thread_id)
        if stale:
            log.warning("marked interrupted steps from a previous attempt", extra={"thread_id": thread_id, "count": stale})
    if snapshot and snapshot.values and not snapshot.next:
        # A completed run exists for this thread: start a fresh run (replay) under a new thread id.
        thread_id = f"{thread_id}:r{uuid.uuid4().hex[:6]}"
        config["configurable"]["thread_id"] = thread_id

    ctx = AgentContext(session_factory=session_factory, run_id=thread_id)
    tracker = ExecutionTracker(ctx, AGENT_SUPERVISOR, "workflow", alert_id=alert_id, case_id=case_id,
                               input_summary={"trigger": trigger, "resumed": resuming, "thread_id": thread_id})
    await tracker.start()
    try:
        if resuming:
            log.info("resuming workflow from checkpoint", extra={"thread_id": thread_id, "next": list(snapshot.next)})
            result = await graph.ainvoke(None, config)
        else:
            init = InvestigationState(run_id=thread_id, trigger=trigger, alert_id=alert_id, case_id=case_id,  # type: ignore[arg-type]
                                      started_at=utcnow().isoformat())
            result = await graph.ainvoke(init, config)
        values = result if isinstance(result, dict) else result.model_dump()
        if values.get("correlation_id"):
            correlation_id_var.set(values["correlation_id"])
        failed = values.get("outcome") in ("FAILED_ESCALATED",) or values.get("error")
        await tracker.finish(
            ExecutionStatus.FAILED if failed else ExecutionStatus.SUCCEEDED,
            output={"outcome": values.get("outcome"), "case_id": values.get("case_id"), "nodes": values.get("executed_nodes"),
                    "resumed": resuming},
            error=(values.get("error") or {}).get("message") if failed else None,
            case_id=values.get("case_id"), correlation_id=values.get("correlation_id"),
        )
        if values.get("case_id"):
            await _link_run_to_case(session_factory, thread_id, values["case_id"], values.get("correlation_id"))
        return {**values, "thread_id": thread_id, "resumed": resuming}
    except InvestigationPaused:
        await tracker.finish(ExecutionStatus.SKIPPED, output={"outcome": "PAUSED", "resumed": resuming})
        await _mark_paused(session_factory, alert_id, case_id, thread_id)
        return {"outcome": "PAUSED", "thread_id": thread_id, "resumed": resuming, "case_id": case_id}
    except Exception as exc:
        await tracker.finish(ExecutionStatus.FAILED, error=safe_error(exc))
        raise
