"""Shared agent infrastructure: run context and durable execution tracking."""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import redact
from app.database.base import utcnow
from app.models import AgentExecution
from app.models.enums import ExecutionStatus

AGENT_ALERT_CORRELATOR = "Alert Correlator"
AGENT_EVIDENCE = "Evidence Collection Agent"
AGENT_RISK_ANALYST = "Risk Analyst Agent"
AGENT_CASE_ORCHESTRATOR = "Case Orchestrator"
AGENT_SAFETY = "Safety & Verification Agent"
AGENT_SUPERVISOR = "LangGraph Supervisor"

ALL_AGENTS = (AGENT_ALERT_CORRELATOR, AGENT_EVIDENCE, AGENT_RISK_ANALYST, AGENT_CASE_ORCHESTRATOR, AGENT_SAFETY)


@dataclass
class AgentContext:
    session_factory: async_sessionmaker[AsyncSession]
    run_id: str
    correlation_id: str | None = None
    settings: Settings = field(default_factory=get_settings)


def _uuid(v: Any) -> uuid.UUID | None:
    if v is None:
        return None
    return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))


class ExecutionTracker:
    """Persists an AgentExecution row for one agent step (committed independently)."""

    def __init__(self, ctx: AgentContext, agent_name: str, node_name: str, *, case_id: Any = None, alert_id: Any = None,
                 input_summary: dict[str, Any] | None = None) -> None:
        self.ctx = ctx
        self.agent_name = agent_name
        self.node_name = node_name
        self.case_id = _uuid(case_id)
        self.alert_id = _uuid(alert_id)
        self.input_summary = redact(input_summary or {})
        self.execution_id: uuid.UUID | None = None
        self._t0 = 0.0
        self.retry_count = 0

    async def start(self) -> None:
        self._t0 = time.perf_counter()
        async with self.ctx.session_factory() as s:
            row = AgentExecution(
                workflow_run_id=self.ctx.run_id, correlation_id=_uuid(self.ctx.correlation_id), case_id=self.case_id,
                alert_id=self.alert_id, agent_name=self.agent_name, node_name=self.node_name,
                status=ExecutionStatus.RUNNING.value, input_summary=self.input_summary,
            )
            s.add(row)
            await s.commit()
            self.execution_id = row.id

    async def finish(self, status: ExecutionStatus, *, output: dict[str, Any] | None = None, error: str | None = None,
                     case_id: Any = None, correlation_id: Any = None) -> None:
        async with self.ctx.session_factory() as s:
            row = await s.get(AgentExecution, self.execution_id)
            if row is None:
                return
            row.status = status.value
            row.finished_at = utcnow()
            row.duration_ms = int((time.perf_counter() - self._t0) * 1000)
            row.output_summary = redact(output or {})
            row.error = error[:2000] if error else None
            row.retry_count = self.retry_count
            if case_id is not None:
                row.case_id = _uuid(case_id)
            if correlation_id is not None:
                row.correlation_id = _uuid(correlation_id)
            await s.commit()
