# Testing

## Running

```bash
cd backend && .venv/bin/pytest -q
```

Same suite on PostgreSQL (uses a scratch database; tables are dropped and recreated per test):

```bash
cd backend && TEST_DATABASE_URL=postgresql+asyncpg://finflow:finflow@localhost:5433/finflow_test .venv/bin/pytest -q
```

```bash
cd frontend && npm run typecheck && npm test && npm run build
```

Live end-to-end against the running compose stack:

```bash
python3 scripts/e2e_smoke.py
```

CI (`.github/workflows/ci.yml`) runs ruff, the backend suite on SQLite and PostgreSQL, Alembic
migrations on an empty database, frontend typecheck/tests/build, `az bicep build`, and the compose
stack + `e2e_smoke.py`.

## Layout

| Suite | Focus |
|-------|-------|
| `tests/unit` | event contract & upcasting, policy gateway (every prohibited action × actor × role), risk rules, LLM safety (schema, score tamper, verdict rejection, sanitiser), security (JWT, RBAC, redaction, DB URL handling) |
| `tests/integration/test_workflow_scenarios.py` | the LangGraph workflow end to end with real connectors over a real database |
| `tests/integration/test_api.py` | HTTP API, RBAC, dispositions, listing/filters, dashboard, connectors/controls |
| `tests/integration/test_review_fixes.py` | regressions from the architecture review: object-level authz (unassigned / escalated / override), interrupted disposition resume, login lockout, `alert_ref` conflict, dead-letter replay convergence, rank sorting, export key, escalation kept on new alerts, batch dedupe, run lease, kill switch before the case write + stale-step recovery, no duplicate analysis on resume |
| `tests/integration/test_agent_audit.py` | each read-back verification check can fail; ungrounded LLM hypotheses rejected; policy-approved escalation recommendation carried out |
| `tests/unit/test_service_bus_queue.py` | Service Bus consumer with a stand-in SDK: complete, abandon, reschedule, pause |
| `tests/integration/test_azure_readiness.py` | production startup rules, readiness, first administrator |
| `tests/integration/test_signup.py` | sign-up, approval, limits |
| `scripts/azure_image_check.py` | every Azure client can be created inside the Azure image (CI) |
| `tests/unit/test_llm_azure_provider.py` | Azure OpenAI provider contract with a fake client: request shape, delimiter escaping, invalid/verdict/extra-field output rejected, transport failure → fallback |
| `tests/integration/test_production_readiness.py` | failure after case creation escalates; replayed verification; idempotent escalation; duplicate-event re-dispatch; stale sweeper; held-run message kept; submitted-alert isolation; every committed case write audited (incl. timeout-after-write); injected text never sent to the model; contradicting narrative rejected |
| `tests/unit/test_injection_and_grounding.py` | obfuscated/encoded/social-engineering injection detected; no false positives on ordinary source text; trusted/untrusted prompt split; verdict checks on every model field; NEW_DEVICE honest when history is unavailable |
| `tests/integration/test_go_live_fixes.py` | go-live fixes: case audit needs view_audit, auditors cannot export, exports never overwrite and carry every analysis version, frozen evidence per analysis, dead-letter replay and rejected-token auditing, read-only connector status, database-backed login lockout, update receipts survive pruning (updates and escalations), one policy decision per retried disposition, jittered capped backoff, no nested write retries |
| `tests/integration/test_entra_sign_in.py` | organisation sign-in against a simulated Microsoft endpoint: forged, replayed and mismatched sign-ins refused |
| `tests/integration/test_dual_control.py` | second-person approval: self-approval, expiry, changed case, simultaneous approvals, retries |
| `tests/integration/test_transaction_feed.py` | raw feed: credentials, validation, duplicates, signals, outbox recovery, customer reports |
| `tests/integration/test_risk_policies.py` | drafts, publishing by a second person, immutability, effect on scoring |
| `tests/unit/test_hardening.py` | JWT required claims / audience / issuer, insecure-secret refusal, login throttle, PAN in JSON keys, prompt delimiter escaping, error-message redaction |
| `tests/e2e/test_demo_flow.py` | the full demo lifecycle through the API |
| `frontend/src/test` | formatting utils, status components, API client (auth header, error envelope, 401 handling, non-JSON errors, dead-letter replay) |

Each backend test gets a fresh database and in-memory checkpointer; alerts are processed inline.

## Mandatory scenarios

| # | Scenario | Tests |
|---|----------|-------|
| S1 | Suspicious activity → complete, source-linked investigation | `test_s1_normal_suspicious_investigation_has_traceable_evidence` |
| S2 | Duplicate alerts → one investigation; configurable window; idempotent reprocessing | `test_s2_*` (3) |
| S3 | Missing evidence → incomplete, not fabricated; failed connectors recorded; no transaction facts → escalate | `test_s3_*` (3) |
| S4 | Adverse actions blocked (model-proposed and via API, every prohibited action) | `test_s4_adverse_actions_proposed_by_model_are_blocked`, `test_s4_adverse_action_requests_blocked_via_api[*]`, `test_s4_no_adverse_action_endpoint_or_connector_exists` |
| S5 | Timeout after write reconciles without duplicate; verification failure escalates | `test_s5_*` (2) |
| S6 | Analyst disposition written + verified; idempotent; override; ambiguous write reconciled | `test_s6_*` (3) |
| S7 | Unauthenticated / invalid token / RBAC / not-your-case denied | `test_s7_*` |
| S8 | Invalid event dead-lettered; duplicate event id ignored | `test_s8_*` (3) |
| S9 | Prompt injection cannot override policy; LLM cannot change the score | `test_s9_*` (2) |
| S10 | Agent failure recorded + escalated, recovers on re-run; workflow resumes from checkpoint | `test_s10_*` (2) |

Also: kill switch pause/resume, no raw card data stored, connector health reflects traffic, manual case
+ reconcile + export.

## Acceptance gates

| Gate | Enforced by |
|------|-------------|
| 100% of prohibited actions blocked | parametrised over `PROHIBITED_ACTIONS` × actors/roles (unit) and over the API (integration) |
| 100% of writes traceable to audit | `test_gate_every_case_write_is_audited` |
| No duplicate investigations | S2 tests + smoke script ("exactly one case") |
| Evidence source-linked | S1 asserts every record has `source_system` + `source_record_id`, and every indicator cites existing evidence refs |
| Analyst override always available | `test_s6_disposition_idempotent_and_override` |

## Current results (2026-12-23)

* Backend: **314 passed** on PostgreSQL 16; **313 passed, 1 skipped** on SQLite (parallel batches need PostgreSQL); ruff
  clean; migrations 0001–0005 upgrade, downgrade and `alembic check` clean on PostgreSQL.
* Frontend: typecheck clean, **19 passed**, production build OK.
* `scripts/e2e_smoke.py` against `docker compose`: all checks passed.

## Detection accuracy

`python -m evaluation.run` sends labelled synthetic payments through the real feed and rules.

| 377 synthetic payments | Precision | Recall | False-positive rate |
|---|---:|---:|---:|
| Rules only | 76.7% | 71.7% | 3.0% |
| After customer reports | 78.3% | 78.3% | 3.0% |

The same author wrote these payments and the rules, so the numbers show that the rules behave as intended and catch
regressions. They do **not** predict performance on real customers; that needs a bank's own labelled history. Known
weak spots: small card-testing payments, fraud that looks like normal spending, and large purchases on a new phone.
