# Security and safety model

## 1. The AI cannot take adverse action

FinFlow AI is investigation assistance. Three independent layers stop the AI from acting on a customer:

1. **No capability.** There is no endpoint, connector operation or tool that freezes accounts, places
   holds, moves money, initiates/reverses transactions, issues refunds, blocks cards, closes accounts,
   contacts customers or files regulatory reports. Connectors expose explicit allowlists of read
   operations (plus case-management writes); anything else raises `ConnectorError`
   (`tests: test_s4_no_adverse_action_endpoint_or_connector_exists`).
2. **Policy gateway** (`app/policies/gateway.py`, `policy-2026.12-v1`). Every action — proposed by an
   agent or requested by a user — is evaluated deterministically:
   * `PROHIBITED_ACTIONS` (FREEZE_ACCOUNT, PLACE_PAYMENT_HOLD, TRANSFER_FUNDS, INITIATE_TRANSACTION,
     REVERSE_TRANSACTION, ISSUE_REFUND, BLOCK_CARD, CLOSE_ACCOUNT, ACCUSE_CUSTOMER, CONTACT_CUSTOMER,
     SUBMIT_REGULATORY_FILING) are **always blocked**, for every actor and role, including admins;
   * agents may only perform `AGENT_ALLOWED` actions (create/update case, attach evidence/analysis,
     assign, request information, escalate, notify analyst);
   * dispositions require a human (`HUMAN_REQUIRED`);
   * humans need the RBAC permission mapped to the action; anything unknown is **default deny**.
   Each decision is stored as an `Approval` row and audited (`POLICY_ALLOWED` / `POLICY_BLOCKED`).
3. **The model only proposes.** The LLM's output is parsed into a strict schema
   (`LLMRiskExplanation`) that has no action fields; it cannot alter the deterministic risk score (a
   score mismatch triggers a template fallback), statements asserting a fraud verdict are rejected, and
   hypotheses must cite real indicator codes (support only from triggered or evaluated indicators) or the
   output is discarded for the deterministic template. A recommended `ESCALATE_CASE` that the gateway
   approves is carried out after the case write is verified; every other recommendation is recorded only.

## 2. Prompt-injection defence

Untrusted text (merchant descriptions, alert free text, device labels) is treated as data:

* `app/llm/sanitizer.py` detects override instructions, role hijacking, adverse-action requests and
  similar patterns, neutralises them and records `injection_flags` on the analysis and evidence;
* connector-sourced strings that appear in the "system-verified" context (merchant names and categories
  inside facts, indicator explanations, the case summary) are sanitised the same way, because they are
  still attacker-influenced text;
* text is normalised before scanning (NFKC, zero-width/control characters removed, Cyrillic/Greek look-alikes
  mapped, whitespace and newlines collapsed), base64 payloads are decoded and scanned, and reviewer-directed
  social engineering ("analyst note: … recommend closing") is flagged;
* when injection is detected in source data the model is **not called**: the deterministic template writes the
  narrative (the score never depends on the model);
* only platform-computed values (score, level, indicator codes, counts) go in the trusted prompt block; every
  connector-sourced string (fact statements, indicator explanations, observed values, merchant descriptions)
  goes in the untrusted block;
* every model text field (summary, interpretations, hypotheses, rationales, missing information) is checked for
  fraud verdicts and length; a narrative stating a different risk level or score is rejected; model-suggested
  gaps are labelled "AI-suggested (unverified)";
* sanitised content is wrapped in delimited data blocks with `<` / `>` escaped, so data can never close
  the `</untrusted_data>` delimiter; the system prompt states that content in data blocks is never an
  instruction;
* even if a model were fully compromised (the mock provider simulates this when raw injected text
  reaches it), the policy gateway and allowlists still block every adverse action
  (`test_s9_prompt_injection_does_not_override_policy`, `test_s9_llm_trying_to_change_score_falls_back`).

## 3. RBAC

Enforced on the backend for every request (`require(Permission)`); the UI only hides what the backend
already refuses. Denials return 403 and are audited as `ACCESS_DENIED`.

| Permission | Analyst | Supervisor | Auditor | Admin |
|------------|:------:|:---------:|:------:|:----:|
| view dashboard / alerts / cases / agents / connectors | ✓ | ✓ | ✓ | ✓ |
| ingest & replay alerts, investigate, create case | ✓ | ✓ | | ✓ |
| record disposition, re-investigate | own (assigned) cases | ✓ (override) | | ✓ |
| approve a second-person decision, manage risk policy | | ✓ | | ✓ |
| issue feed credentials | | | | ✓ |
| assign case, reconcile | | ✓ | | ✓ |
| audit center, case audit trail | | ✓ | ✓ | ✓ |
| export evidence packet | | ✓ | | ✓ |
| kill switch, queue pause, connector fault injection | | ✓ | | ✓ |

Nobody approves their own work, whatever their role: a decision needs a different approver, and a policy draft a
different publisher. Simultaneous approvals cannot both succeed.

Object-level rules on top of permissions (`case_service.authorize_case_operation`, denials audited as
`CASE_OPERATION_DENIED`):

* analysts act only on cases **assigned to them** — not on unassigned or other analysts' cases;
* leaving `ESCALATED` (disposition or manual re-investigation) needs a supervisor or admin, and automated
  runs (a new correlated alert) never de-escalate a case or lower its priority;
* an analyst may override only their own disposition;
* nothing may run against a case while a disposition is being applied (`EXECUTING`); the same request
  (same idempotency key) may complete an interrupted disposition.

**Event provenance.** A signed-in person may only submit events with `source = scenario_replay`;
`risk_engine` / `rules_engine` events come from the platform feed. Attempts are refused (403) and audited
`EVENT_SOURCE_REJECTED`. A person-submitted alert is correlated **only with alerts from the same submitter**
(its own correlation key): it can never join, pull in, re-score or be routed a genuine investigation on the
same account.

Authentication is JWT (HS256) with bcrypt-hashed passwords. Tokens carry and require `exp`, `iat`, `sub`,
`iss = finflow-ai` and `aud = finflow-ai-console`. The service refuses to start with a default or short
(< 32 chars) `JWT_SECRET` outside `ENVIRONMENT=local`, or with `FINFLOW_PROFILE=azure`; compose requires
`JWT_SECRET` to be set. Sign-in locks an account for 15 minutes after 5 failures in 15 minutes (429 with
`Retry-After`); the counters live in the `login_attempts` table (keyed by a hash of the e-mail), so the limit
holds across every API replica. Unknown e-mails take the same bcrypt time. Invalid, expired or revoked-user
tokens are audited as `AUTHENTICATION_REJECTED` (reason and endpoint only, never the token); requests with no
token are not, to keep probes out of the audit log. nginx also rate-limits `/auth/login` per client.
Sign-up (`/auth/signup`, off with `AUTH_MODE=entra`) stores a request that grants nothing until an administrator approves it and
chooses the role. The answer is the same when the e-mail is taken, a waiting request is never overwritten, at most 100
can wait, and nginx rate-limits it. E-mail ownership is not verified, so administrators confirm with the person.
`/auth/users` shows other users' e-mail addresses only to roles that can assign cases. Demo accounts exist
only in the synthetic seed.

**Organisation sign-in** (`AUTH_MODE=entra`) turns password login off; `AUTH_MODE=both` keeps it on
beside Microsoft sign-in, for people outside the directory. Password accounts have no multi-factor check. It uses authorization code + PKCE, checks state,
nonce, signature, issuer, audience and directory, and hands the browser a single-use code tied to an HttpOnly cookie, so
no token appears in a URL. Accounts are linked by directory object id, never by e-mail alone, and roles come from
FinFlow. The FinFlow session token then lasts until it expires. Add people with
`python -m app.manage_users add|link|deactivate --email …`. This has been tested against a simulated Microsoft
endpoint, **not yet a live directory**; multi-factor rules are set in Entra.

**Feed credentials** are stored hashed, shown once and revocable; they can only send transactions.

## 4. Data handling

* **No raw card data.** Accounts are tokenised (`tok_…`); events containing a card number (standalone
  13–19 digits passing the Luhn check) or card-data fields (`pan`, `cvv`, …) are rejected and
  dead-lettered with a redacted payload (`test_no_raw_card_data_stored`, `test_pan_detected`).
* **Logs** are structured JSON with a redaction filter for PAN-like strings (in values *and* JSON keys) and
  sensitive keys (password, token, secret, authorization, …).
* **Errors shown in the UI** (agent executions, case history, audit) store the exception type and an error
  id only; the full (redacted) message goes to server logs.
* **Dead-letter replays** are audited before (`DEAD_LETTERS_REPLAY_REQUESTED`) and after
  (`DEAD_LETTERS_REPLAYED`, with the outcome of each event).
* **Unauthenticated surface** — `/health` returns status only; OpenAPI docs are local-only; evidence
  exports return the blob key, not a file path or storage URL.
* **Secrets** come from the environment only; in Azure from Key Vault via managed identity. No keys in
  code, images or the repository; `.env` is git-ignored.
* **Least privilege in Azure** — the backend's user-assigned identity has AcrPull, Key Vault Secrets User,
  Service Bus Data Sender/Receiver and Storage Blob Data Contributor on the specific resources; the public
  frontend has its own identity with AcrPull only. Service Bus and Storage have local (key) auth disabled;
  the backend has internal-only ingress.
* **Web tier** — nginx runs unprivileged (uid 101, port 8080) and sends CSP (`default-src 'self'`,
  `frame-ancestors 'none'`), HSTS, `X-Frame-Options`, `nosniff`, `Referrer-Policy` and `Permissions-Policy`
  on every response. Compose binds all host ports to `127.0.0.1`.

## 5. Operational controls

* **Kill switch** (`investigation_kill_switch`) — stops all agent processing, checked at run start and
  again immediately before any case write; alerts are held as `PAUSED` and resume from their checkpoint
  on release. Engaging/releasing is audited.
* **Queue pause** — stop consuming without stopping intake.
* **Manual reconciliation** — compare and repair a case against the authoritative case system.
* **Analyst override** — always available on a dispositioned case.
* **Append-only audit** — every write (agent, user, system) with previous/new state, result and
  correlation id. Each committed case write records `CASE_WRITE_COMMITTED` (actor, previous/new values, update
  key) **in the same transaction** as the change, so a crash or connector fault after commit cannot leave an
  unaudited change. On PostgreSQL a trigger (migration 0003) rejects UPDATE, DELETE and TRUNCATE on
  `audit_logs`. The gate `test_gate_every_case_write_is_audited` fails CI if a case write is not
  audited.

## 6. Reporting a vulnerability

This is an internship project; the bank connectors other than the transaction feed are simulated. Report issues to the repository owner privately rather
than in a public issue.
