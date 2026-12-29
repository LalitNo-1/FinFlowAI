# API reference

Base path: `/api/v1`. Interactive OpenAPI docs: `http://localhost:8010/api/docs`
(schema at `/api/openapi.json`) — served only when `ENVIRONMENT=local`, and never through the frontend proxy.

All endpoints except `GET /health`, `POST /auth/login`, `POST /auth/signup`, `GET /auth/config` and `/auth/sso/*` require `Authorization: Bearer <jwt>`.
Permissions are enforced on the backend (see [security.md](security.md#rbac)); a denied request returns
`403 permission_denied` and is written to the audit log as `ACCESS_DENIED`.

## Conventions

* **Pagination** — `page` (≥1), `page_size` (1–200, default 25). Responses: `{items, total, page, page_size}`.
* **Sorting** — `sort=<field>` ascending, `sort=-<field>` descending (allowed fields listed per endpoint).
  `severity` / `priority` sort by rank (LOW < MEDIUM < HIGH < CRITICAL); case `status` sorts by lifecycle order.
* **Correlation** — send `X-Correlation-ID` to tie logs together; it is echoed back on the response.
* **Idempotency** — `POST /cases/{id}/disposition` accepts `Idempotency-Key`; a retry with the same key
  returns the original result with `idempotent_replay: true`, and a retry after a crash mid-write completes
  the interrupted disposition. Without a key, re-sending the decision already in effect is a no-op.
* **Errors** — always `{"error": {"code", "message", "details"}}`:

| HTTP | code | meaning |
|------|------|---------|
| 401 | `unauthorized` | missing/invalid/expired token |
| 403 | `permission_denied` | role lacks the permission; analyst not the case's assignee (or case unassigned); escalated case needs a supervisor; overriding another user's decision; event `source` other than `scenario_replay` submitted by a person |
| 403 | `policy_violation` | action blocked by the policy gateway (e.g. `FREEZE_ACCOUNT`) |
| 404 | `not_found` | |
| 409 | `conflict` | version conflict / invalid state transition / disposition in flight / `alert_ref` reused by a different event |
| 422 | `validation_failed` | request or event failed validation (`details.errors`) |
| 429 | `too_many_requests` | sign-in locked after 5 failures in 15 min (per account; `Retry-After` header) |
| 502 | `connector_error` / `connector_timeout` | downstream connector failure |
| 503 | `processing_paused` | kill switch engaged |

## Auth

| Method | Path | Description |
|--------|------|-------------|
| GET | `/auth/config` | `{mode: "local", "entra" or "both", first_account}`, so the console shows the right sign-in |
| GET | `/auth/sso/start` | redirect to Microsoft (authorization code + PKCE) |
| GET | `/auth/sso/callback` | Microsoft returns here; redirects to `/login#sso=<single-use code>` or `#sso_error=failed` / `not_linked` |
| POST | `/auth/sso/exchange` | `{code}` → same response as login; valid once, only in the browser that started the sign-in |
| POST | `/auth/login` | refused when `AUTH_MODE=entra`. `{email, password}` → `{access_token, token_type, expires_in, user}` |
| POST | `/auth/signup` | public, off when `AUTH_MODE=entra`. `{email, full_name, password}` → `{status: "pending"}`; `"active"` only for the first account on a local installation |
| GET | `/auth/signups` | manage_users (admin): sign-ups waiting for approval |
| POST | `/auth/signups/{id}/approve` | manage_users: `{role}` → creates the account |
| POST | `/auth/signups/{id}/decline` | manage_users: deletes the request |
| GET | `/auth/me` | current user + permission list |
| GET | `/auth/users` | active users (for assignment) |

## Dashboard

| GET | `/dashboard/overview` | KPI tiles: alerts, open/awaiting/verified/escalated cases, avg investigation time, duplicates, evidence completeness, blocked actions |
|-----|------|------|
| GET | `/dashboard/metrics` | 14-day alert trend (unique vs duplicate), risk distribution, case status, agent performance |

## Alerts

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| GET | `/alerts` | view_alerts | filters `q, severity, investigation_status, correlation_status, case_id, date_from, date_to`; sort `occurred_at, received_at, severity, amount, alert_ref` |
| GET | `/alerts/{id}` | view_alerts | alert + transaction + case link |
| GET | `/alerts/scenarios` | view_alerts | synthetic replay scenarios |
| GET | `/alerts/dead-letters` | view_alerts | rejected events: `reason`, `errors`, `source`, `event_type`, `replayed` (payloads are stored redacted and not returned) |
| POST | `/alerts` | ingest_alerts | ingest one event envelope (202). Invalid → 422 + dead letter |
| POST | `/alerts/replay` | replay_alerts | `{scenario}` or `{alert_ids}` (re-investigate) or `{dead_letter_ids}` (re-ingest; a replay that fails again updates the same dead letter) |

### Event envelope

```json
{
  "event_id": "1b4e28ba-2fa1-11d2-883f-0016d3cca427",
  "source": "risk_engine",
  "event_type": "risk_alert.created",
  "entity_id": "TXN-A444FE05AC",
  "occurred_at": "2026-12-08T14:31:00Z",
  "schema_version": "1.1",
  "correlation_id": "6f1c…",
  "payload": {
    "alert_ref": "ALT-…",
    "account_token": "tok_35e2d476dea2c13e",
    "rule_code": "HIGH_VALUE_ELECTRONICS",
    "rule_description": "High-value electronics purchase",
    "severity": "HIGH",
    "amount": "890.00",
    "currency": "USD",
    "risk_signals": ["HIGH_VALUE_ELECTRONICS"]
  }
}
```

`source` ∈ `risk_engine | rules_engine | scenario_replay`; `schema_version` ∈ `1.0 | 1.1` (1.0 is
upcast). Any string value containing a raw card number — a standalone 13–19 digit number (optionally space/dash separated) that passes the Luhn checksum — is rejected and dead-lettered. Digit runs inside alphanumeric identifiers (e.g. hex tokens) are not treated as card numbers.

## Cases

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| GET | `/cases` | view_cases | filters `status` (comma list), `risk_level, priority, assigned_to (id/me/unassigned), evidence (complete/incomplete), pending_approval, date_from, date_to, q, include_historical`; sort `created_at, risk_score, total_amount, priority, status, updated_at, evidence_completeness` |
| POST | `/cases` | create_case | `{alert_ids}` — open a case manually (idempotent on the alert set) |
| GET | `/cases/{id}` | view_cases | full investigation: alerts, evidence, analysis (+history), transactions, merchants, devices, history, approvals, executions |
| POST | `/cases/{id}/investigate` | investigate | re-run the agent workflow for the case (202); analysts only on their assigned cases, escalated cases supervisor-only |
| POST | `/cases/{id}/assign` | assign_case | `{analyst_id}` |
| POST | `/cases/{id}/disposition` | disposition_case | `{disposition, note}`; policy-checked, written, verified by read-back |
| POST | `/cases/{id}/disposition/approvals/{approval_id}` | approve_disposition (the proposer may only withdraw) | `{decision: approve or reject, note}` |
| POST | `/cases/{id}/actions` | (policy) | `{action_type, reason}` through the policy gateway; prohibited actions → 403 `policy_violation` |
| POST | `/cases/{id}/reconcile` | reconcile | compare local view with authoritative case state and repair |
| GET | `/cases/{id}/evidence` | view_cases | evidence records (source-linked) |
| GET | `/cases/{id}/audit` | view_audit | audit entries for the case and its alerts |
| POST | `/cases/{id}/export` | export_evidence | write a new evidence packet (case, every analysis version with its evidence snapshot, audit) to blob storage; each export gets its own key `cases/<ref>/evidence-packet-<UTC time>-<id>.json` and earlier packets are never overwritten; returns `{case_ref, location, store, export_id}` |

Dispositions listed in `DUAL_CONTROL_DISPOSITIONS` (default `CONFIRMED_SUSPICIOUS`) return `pending_approval: true` and
an `approval_id`; the case is unchanged until a second person approves. A request lapses after
`APPROVAL_EXPIRY_HOURS` (24) or when the case changes.

Disposition values: `CONFIRMED_SUSPICIOUS`, `FALSE_POSITIVE`, `NEEDS_FURTHER_INVESTIGATION`, `ESCALATED`.

## Transaction feed

Bank systems authenticate with a feed credential (`Authorization: Bearer ffi_…`), not a user token.

| Method | Path | Access | Description |
|--------|------|--------|-------------|
| POST | `/feed/transactions` | feed credential | `{events: [...], backfill}`, up to 100 records. Each is accepted, a duplicate, or rejected with reasons; one bad record does not reject the others. `backfill: true` stores history without raising alerts |
| POST | `/feed/transactions/{transaction_ref}/unauthorized-report` | feed credential | the customer disputes a payment already sent |
| GET / POST | `/feed/clients` | manage_integrations (admin) | list / issue a credential; the token is shown once |
| POST | `/feed/clients/{id}/revoke` | manage_integrations | stop a credential immediately |

```json
{"event_id": "uuid", "transaction_ref": "TXN-…", "account_token": "tok_…", "occurred_at": "2026-12-23T10:00:00Z",
 "amount": "450.00", "currency": "USD", "merchant_ref": "MRC-…",
 "merchant": {"name": "…", "category": "Electronics", "mcc": "5732", "country": "US"},
 "device_ref": "DEV-…", "ip_country": "US", "authentication_result": "PASSED"}
```

**Load about 90 days of history with `backfill: true` before going live**; without it, unusual amounts and new devices
cannot be recognised. When the investigation backlog reaches `FEED_MAX_BACKLOG` the feed answers 429 so the sender retries.

## Risk policy

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| GET | `/policies`, `/policies/active` | view_policy | all versions / the one in use |
| POST / PUT | `/policies`, `/policies/{id}` | manage_policy | create a draft / edit your own draft |
| POST | `/policies/{id}/publish` | manage_policy, not the author | put it in use; the previous version is retired |
| POST | `/policies/{id}/discard` | manage_policy | drop a draft |

## Agents

| GET | `/agents/summary` | per-agent run counts, avg duration, failures, retries, last status |
|-----|------|------|
| GET | `/agents/executions` | filters `agent_name, status, case_id, correlation_id, workflow_run_id` |
| GET | `/agents/executions/{id}` | execution + all steps of its workflow run |

## Audit

| GET | `/audit` | view_audit — filters `q, actor_type, action, result, correlation_id, date_from, date_to` |
|-----|------|------|
| GET | `/audit/actions` | distinct action names |

## System

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| GET | `/health` | public | `{status, database, db_latency_ms, time}` only (no version or backend fingerprinting) |
| GET | `/system/info` | view_connectors | environment, LLM provider, queue backend, checkpointer, policy version |
| GET | `/connectors/status` | view_connectors | health, latency, success/failure counts, fault mode; read-only (live probe results are returned, not stored) |
| POST | `/connectors/{name}/fault` | manage_system | `{failure_mode: NONE|DOWN|TIMEOUT_AFTER_WRITE|VERIFY_MISMATCH}` (demo/resilience) |
| GET | `/system/controls` | view_connectors | kill switch, queue pause, queue depth |
| PUT | `/system/controls/{key}` | manage_system | `investigation_kill_switch` or `queue_paused`: `{enabled, reason}` |
