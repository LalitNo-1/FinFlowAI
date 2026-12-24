# Architecture

## Components

| Layer | Local (Docker Compose) | Azure |
|-------|------------------------|-------|
| Web console | nginx serving the Vite build, proxying `/api` | Container App (external ingress) |
| API + workers | FastAPI (uvicorn) with an in-process queue consumer | Container App (internal ingress), min 1 replica |
| Database | PostgreSQL 16 | Azure Database for PostgreSQL Flexible Server (TLS) |
| Workflow checkpoints | LangGraph `AsyncPostgresSaver` in the same database | same |
| Alert queue | `LocalQueue` (asyncio) | Azure Service Bus queue + dead-letter sub-queue |
| Evidence exports | `LocalBlobStore` (volume) | Azure Blob Storage (managed identity, no shared keys) |
| Secrets | environment variables | Key Vault references via user-assigned managed identity |
| LLM | deterministic `MockLLMProvider` | Azure OpenAI (`json_object` mode, managed identity) |
| Telemetry | structured JSON logs | Application Insights (OpenTelemetry) |

Switching is configuration only (`FINFLOW_PROFILE`, `QUEUE_BACKEND`, `BLOB_BACKEND`, `LLM_PROVIDER`,
`CHECKPOINTER`); application code is identical.

## Event intake

Every alert arrives as an envelope:

```json
{
  "event_id": "uuid", "source": "risk_engine", "event_type": "risk_alert.created",
  "entity_id": "TXN-…", "occurred_at": "2026-12-08T14:31:00Z", "schema_version": "1.1",
  "correlation_id": "uuid", "payload": { "account_token": "tok_…", "rule_code": "…", "severity": "HIGH", … }
}
```

`app/services/intake.py`:

1. **Validate** against the Pydantic contract (supported schema versions 1.0/1.1, upcasting 1.0 → 1.1;
   raw card numbers are rejected). Invalid events go to the **dead-letter** table with errors and a
   redacted payload, and are audited `EVENT_REJECTED`. Dead letters can be replayed after correction.
2. **Idempotent intake** — a repeated `event_id` is ignored (`EVENT_DUPLICATE_IGNORED`).
3. Persist the `RiskAlert`, audit `ALERT_RECEIVED`, publish `{alert_id}` to the queue.

The consumer (`app/services/dispatch.py`) honours the **kill switch** and **queue pause**: held alerts
become `PAUSED` and are re-queued on release. The kill switch is checked when a run starts *and* again
immediately before the case write (`create_or_update_case`); a run stopped there is checkpointed, marked
`PAUSED`, and resumes from that node on release.

Concurrency and recovery (safe with several API/worker replicas):

* **Run lease** — a workflow thread runs on one worker at a time (PostgreSQL advisory lock held on a
  dedicated connection for the run; released automatically if the worker dies). A duplicate delivery
  returns `ALREADY_RUNNING` instead of executing twice.
* **Per-account serialisation** — investigations for the same account run one at a time, so correlation
  ("open case or new group?") and the case write cannot interleave and open two cases.
* **Held runs are kept, not dropped** — a delivery for a run another replica holds is rescheduled
  (Service Bus scheduled message, 30 s) before the original is completed; receivers take one message at a
  time so every in-flight message has its lock renewed.
* **Stale-alert sweeper** — every 5 minutes (one replica) alerts left `QUEUED`/`IN_PROGRESS` for more than
  15 minutes are re-dispatched; a client retrying an event whose alert is still `QUEUED` also re-dispatches
  it (covers a publish that failed after the alert was stored).
* **Failures after a case exists** — if a later step fails after the case was created, the case is escalated
  (not left `PLANNED`); escalations carry a per-run key so a replayed step escalates once. A replayed
  `verify_case` recognises its own completed hand-over and does not re-verify against stale expectations.
  A resumed create keeps the stored assignee.
* **Startup recovery** — one replica at a time re-dispatches unfinished `IN_PROGRESS` alerts (and `QUEUED`
  ones with the in-memory queue; Service Bus still holds those messages). Steps left `RUNNING` by a crashed
  worker are marked interrupted when the run resumes.
* **Schema** — Alembic and the LangGraph checkpoint-table setup share one advisory lock; `alembic check`
  runs in CI to catch model/migration drift.
* **Analyses** — each run attaches at most one analysis per case (`analysis_key` = run id, unique per case),
  so a resumed write never duplicates it.

## Investigation workflow (LangGraph)

`app/orchestration/graph.py` — a `StateGraph` over a typed Pydantic `InvestigationState`.

```
START → validate_event ─┬─► correlate_alerts ─┬─► collect_evidence ─┬─► analyze_risk ─► evaluate_policy ─► create_or_update_case ─► verify_case ─► END
                        │                     │                     └─► flag_missing_evidence ─┘
                        │                     └─► END  (DUPLICATE / ALREADY_COVERED)
                        └─► END (INVALID / PAUSED)
  any node error, no transaction facts, policy not satisfied, verification failure ─► handle_failure ─► END (exception case, ESCALATED)
```

| Node | Agent | Responsibility |
|------|-------|----------------|
| `validate_event` | Alert Correlator | re-check alert state, kill switch |
| `correlate_alerts` | Alert Correlator | group alerts by `acct:{token}` within `CORRELATION_WINDOW_MINUTES`; same `transaction_ref + rule_code` ⇒ duplicate; deterministic idempotency key `case:v1:{token}:{anchor_event_id}` |
| `collect_evidence` | Evidence Collection | allowlisted tools only: transaction, account history (90 d), merchant, device, prior cases/alerts. Each record cites `source_system` + `source_record_id` |
| `flag_missing_evidence` | Evidence Collection | records gaps; case marked evidence-incomplete; nothing fabricated |
| `analyze_risk` | Risk Analyst | deterministic rules → score/level; LLM produces explanation + hypotheses (schema-validated, score-tamper check, template fallback) |
| `evaluate_policy` | Safety & Verification | every proposed action through the policy gateway; prohibited actions recorded as `BLOCKED` |
| `create_or_update_case` | Case Orchestrator | idempotent create/update via Case Management connector, evidence + analysis attached, analyst assigned (submitter, else least-loaded) |
| `verify_case` | Safety & Verification | authoritative read-back: case exists, status, alerts, evidence, analysis, score, assignment |
| `handle_failure` | Case Orchestrator | exception case `ESCALATED` with the error; never silently dropped |

Every node runs inside `agent_node`, which records an `AgentExecution` row (inputs, outputs, duration,
retries, error) and retries bounded transient failures. A supervisor-level execution wraps the run.
When the case id becomes known, earlier steps of the same run are linked to it, so the case timeline
shows the complete workflow.

**Checkpointing and resume.** State is checkpointed after every node (Postgres in compose/Azure). If a
run is interrupted, re-invoking it for the same thread resumes from the next pending node
(`graph.aget_state(...).next`) — nodes that already committed work are not repeated.

## Raw transaction feed

`app/services/transaction_feed.py` stores each payment, derives signals **as of the time it happened** and queues alerts
in the same database transaction (outbox), so a crash cannot store a payment and lose its alert. Alert ids are derived
from the payment and rule, so a retry never raises a second one. Payments of one account are evaluated one at a time on
PostgreSQL. A payment raises an alert when its signals reach the policy's threshold.

## Risk policy versions

Thresholds, weights, alert points and references live in a risk policy version. A draft is published by someone other than
its author, published versions never change, and only one is in use. Every analysis records the version it used. A policy
covers one currency; payments in another are rejected. Prohibited actions are in code and are not part of the policy.

## Risk scoring (defaults, `rules-2026.12-v2`)

| Indicator | Weight | Trigger |
|-----------|-------:|---------|
| VELOCITY_BURST | 25 | ≥3 payments within 5 min |
| NEW_DEVICE | 20 | device first seen < 24 h before payment (or absent from 90-day history) and not trusted |
| AMOUNT_ANOMALY | 20 | max ≥ 3× 90-day median and ≥ 200 USD |
| HIGH_RISK_MCC | 10 | MCC 5732 electronics, 5734 software, 5944 jewellery, 6051 crypto/quasi-cash, 4829 money transfer |
| PRIOR_ALERTS | 10 | ≥ 1 alert in previous 30 days or a prior confirmed-suspicious case |
| GEO_MISMATCH | 10 | transaction IP country ≠ device country |
| CORRELATED_ALERTS | 5 | ≥ 2 alerts correlated into the case |

| CUSTOMER_REPORT | 30 | the customer reported a payment as unauthorised |
| AUTH_FAILED | 15 | an authentication attempt failed |
| SHARED_DEVICE | 15 | device used by ≥ 3 accounts in 30 days |

Levels: LOW < 30 ≤ MEDIUM < 60 ≤ HIGH < 85 ≤ CRITICAL. Indicators whose data is unavailable are shown
as "no data" and contribute nothing.

## Case lifecycle

```
RECEIVED → VALIDATED → PLANNED → AWAITING_APPROVAL ──(analyst disposition)──► VERIFIED
                                         │                                    ▲ override
                                         └─────────► ESCALATED ◄──────────────┘
```

A `CONFIRMED_SUSPICIOUS` decision waits for a second person before it is written; the case does not move until then.

Dispositions: `CONFIRMED_SUSPICIOUS` / `FALSE_POSITIVE` → VERIFIED, `NEEDS_FURTHER_INVESTIGATION` →
AWAITING_APPROVAL, `ESCALATED` → ESCALATED. Analysts may only disposition cases assigned to
them; escalated cases and overrides of someone else's decision need a supervisor.

## Write reliability

The Case Management connector (`app/connectors/case_management.py`):

* commits in its own session; optimistic `version`;
* create is idempotent on the case idempotency key; updates carry an `update_key` recorded in the
  `case_update_receipts` table in the same transaction (one row per key, never pruned), so a replayed
  update is a no-op however late it arrives (`action_receipt.applied_update_keys` keeps only the 50 most
  recent keys, for display);
* each risk-analysis version stores `evidence_snapshot`, a frozen copy of the evidence records it was based
  on, so a later refresh of the evidence never changes what an earlier analysis shows;
* retries use exponential backoff with full jitter (base `RETRY_BACKOFF_SECONDS`, default 0.5 s, capped at
  10 s); the case-write node is not retried again at the workflow level, so attempts never multiply;
* `write_with_reconciliation`: on an ambiguous failure (e.g. timeout after the write landed) it **reads
  authoritative state before retrying**, bounded by `MAX_WRITE_RETRIES`;
* fault modes for demonstration: `DOWN`, `TIMEOUT_AFTER_WRITE`, `VERIFY_MISMATCH`.

## Data model

`users`, `merchants`, `devices`, `transactions`, `risk_alerts`, `investigation_cases`, `evidence`,
`risk_analyses`, `agent_executions`, `approvals` (policy decisions), `audit_logs`, `connector_status`,
`dead_letters`, `system_controls`, `identity_links`, `sso_sign_ins`, `integration_clients`,
`transaction_events`, `risk_policy_versions`. UUID primary keys, UTC timestamps, `Numeric` amounts, tokenised
accounts. Migrations live in `backend/migrations`.
