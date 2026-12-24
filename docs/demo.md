# Demo script

Everything below is done in the web console at http://localhost:8080 — no terminal or chat prompt.
Time: ~10 minutes. All data is synthetic.

## 0. Start

The demo needs an empty database and demo mode: set `SEED_ON_START=true` in `.env` first.

```bash
docker compose up -d --build
```

Open http://localhost:8080 and click **Analyst · Avery Analyst** on the login page, then **Sign in**.

## 1. Overview

The **Operations overview** shows KPI tiles (alerts received, open investigations, awaiting review,
verified, escalated, average investigation time, duplicates detected, evidence completeness), the
14-day alert intake (unique vs duplicate), risk distribution, case status and connector health.
Note the current numbers — they change during the demo.

## 2. Replay the $890 scenario

**Alerts → Replay scenario → "$890 electronics purchase — velocity + new device"**.

This creates a fresh synthetic customer with a normal 90-day history, then three card-not-present
payments at an electronics merchant within four minutes ($890.00, $245.50, $129.99) from a laptop first
seen minutes earlier — plus one duplicate alert from the risk engine. Four events are submitted through
the standard intake pipeline.

The table filters to the new account. Within a second or two:

* three alerts become **Correlated → Cased**;
* the repeated $890 alert becomes **Duplicate** (no second investigation).

## 3. Open the investigation

**Investigations** → the newest case (≈ $1,265.49, HIGH 80). The detail page shows:

* **Lifecycle** — Received → Validated → Planned → **Awaiting review** (the AI stops here).
* **Case overview** — correlation id, assigned analyst, agent investigation time, policy version,
  idempotency key, evidence completeness.
* **Risk analysis** — 80/100 from deterministic rules; expand each indicator for threshold, observed
  value and the evidence it cites (velocity +25, new device +20, amount anomaly +20, high-risk MCC +10,
  correlated alerts +5; location mismatch shows "no data" rather than guessing).
* **AI investigation summary** — labelled *AI interpretation*; explains the score, cannot change it,
  and explicitly does not conclude fraud.
* **Competing hypotheses** — account takeover vs legitimate customer behaviour, with supporting and
  contradicting indicators.
* **Missing information** — none for this scenario.
* **Transactions, correlated alerts, merchant / device / history cards** — each with its source system chip.
* **Evidence timeline** — every record cites `source_system · record id`.
* Tabs: **Agent execution** (all five agents + supervisor, durations, retries), **Audit trail**,
  **Policy decisions** (allowed and blocked actions with reasons).
* Sidebar: **Read-back verification** — case exists, status, alerts, evidence, analysis, score and
  assignee all confirmed against the authoritative case system.

## 4. Decide

In **Analyst decision**, choose **Confirmed suspicious**, add a note, **Record disposition**.
The decision now shows **Waiting for approval** and the case has not changed. Sign in as the supervisor, open the case
(filter the queue by **Needs second approval**) and **Approve**.
The status moves to **Verified**; the decision shows who decided, who approved and when; the button becomes **Override
disposition** (analyst override is always available).

## 5. Agent monitoring and audit

* **Agents** — per-agent cards and the execution log; click a row for inputs/outputs and the
  whole workflow run.
* **Audit** (sign in as supervisor/auditor/admin) — `DISPOSITION_RECORDED` by Avery Analyst,
  `CASE_UPDATE_VERIFIED` by the Safety & Verification Agent, `POLICY_BLOCKED` entries, `ALERT_RECEIVED`…
  each with previous/new state and correlation id. Analysts get "no access" here (RBAC is enforced
  server-side too).
* **Overview** — alerts +4, duplicates +1, verified +1.

## Resilience scenarios (optional)

Sign in as **admin@finflow.demo** (same password).

| Try | How | Expected |
|-----|-----|----------|
| Duplicate storm | Replay **Duplicate alert storm** | one case; repeated event ignored at intake; duplicates flagged |
| Missing evidence | Replay **Missing evidence** | case marked *evidence incomplete* (60%), gaps listed, nothing fabricated |
| Prompt injection | Replay **Prompt injection in merchant data** | merchant text instructing the AI to freeze the account is neutralised; flagged in the analysis; no action taken |
| Low risk | Replay **Low-risk single alert** | LOW case |
| Connector down | Connectors → Merchant API → *Down*, then replay | evidence incomplete; merchant marked unavailable; still a case for review |
| Ambiguous write | Case Management API → *Timeout after write*, then record a disposition | write reconciled against authoritative state, no duplicate update |
| Lost write | Case Management API → *Lost write (verify mismatch)*, then replay a scenario | the agent's read-back verification fails → case **Escalated** with `CASE_VERIFICATION_FAILED` for a human |
| Kill switch | Engage kill switch, replay | alerts held as *Paused*; release → processed |
| Prohibited action | `POST /cases/{id}/actions {"action_type":"FREEZE_ACCOUNT"}` (API docs) | 403 `policy_violation`, audited `POLICY_BLOCKED` |

Reset fault modes to *No fault* afterwards.
