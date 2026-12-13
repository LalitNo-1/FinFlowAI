# FinFlow AI

AI-assisted fraud **investigation** and case-management platform. When the risk engine raises alerts,
five specialised agents correlate them, gather source-linked evidence, explain a deterministic risk
score, prepare a case and verify every write — so an analyst can review a complete, evidence-backed
investigation and make the decision.

> **Investigation assistance only.** The AI never freezes accounts, places payment holds, moves money,
> initiates or reverses transactions, contacts or accuses customers, files regulatory reports, or makes
> irreversible financial decisions. A deterministic policy gateway authorises every action; the model
> only proposes and explains. Humans decide.

All data in this repository is **synthetic**. Account numbers are tokenised; no PAN/CVV is ever stored.

---

## Quick start (Docker Compose)

Requirements: Docker Desktop (or Docker Engine + Compose v2). No cloud account, API key or paid service.

```bash
cp .env.example .env
```

```bash
docker compose up -d --build
```

| Service  | URL |
|----------|-----|
| Web console | http://localhost:8080 |
| API + OpenAPI docs (local only) | http://localhost:8010/api/docs |
| PostgreSQL | `localhost:5433` (finflow / finflow) |

On first start the backend applies migrations, seeds the synthetic dataset and investigates the seeded
alerts. Sign in with a demo account (password `FinFlow!Demo1`, shown on the login page):

| Role | Email | Can |
|------|-------|-----|
| Analyst | analyst@finflow.demo | investigate, replay scenarios, decide cases assigned to them |
| Supervisor | supervisor@finflow.demo | + assign, override, decide escalated cases, reconcile, kill switch / queue pause, audit |
| Auditor | auditor@finflow.demo | read-only + Audit Center |
| Admin | admin@finflow.demo | everything, incl. connector fault injection |

Then follow the [demo script](docs/demo.md) — the whole flow is UI-driven, starting with
**Alerts → Replay scenario → "$890 electronics purchase"**.

Verify the running stack end to end:

```bash
python3 scripts/e2e_smoke.py
```

Compose requires `JWT_SECRET` (the copied `.env` has a local placeholder; `openssl rand -hex 32` is
better). Ports are bound to `127.0.0.1` only. Ports already in use? Set `FRONTEND_HOST_PORT`,
`BACKEND_HOST_PORT` or `DB_HOST_PORT` in `.env`.

## What it does

```
Risk engine ─► event envelope ─► intake (validate · dedupe · dead-letter) ─► queue (local / Service Bus)
                                                                               │
          ┌──────────────────────── LangGraph supervisor (Postgres checkpoints) ┘
          ▼
  Alert Correlator ─► Evidence Agent ─► Risk Analyst ─► Safety (policy) ─► Case Orchestrator ─► Safety (verify)
   group + dedupe     source-linked     rules score +     allow / block      idempotent write    read-back
                      facts only        LLM explanation                     + assignment        verification
          ▼
  Case awaiting analyst review ─► analyst disposition (policy-checked, verified) ─► audit trail
```

* **Deterministic where it matters** — correlation, risk scoring (`rules-2026.12-v1`) and policy
  (`policy-2026.12-v1`) are rules, not model output. The LLM writes the explanation and competing
  hypotheses under a strict JSON schema and cannot change the score.
* **Evidence-backed** — every evidence record cites its source system and record id; unavailable data
  is marked unknown, never fabricated.
* **Exactly-once outcomes** — idempotency keys on cases and dispositions, reconcile-before-retry on
  ambiguous writes, read-back verification of every case write.
* **Resumable** — the workflow checkpoints after every node; a crashed run resumes from the last
  completed node without repeating writes.
* **Traceable** — every write, policy decision, verification and access denial lands in an
  append-only audit log with a correlation id.

## Repository layout

```
backend/            FastAPI · SQLAlchemy 2 (async) · Alembic · LangGraph · pytest
  app/agents/       the five agents + deterministic risk rules
  app/orchestration LangGraph state, graph, checkpointer, runner
  app/policies/     policy gateway (allowlists, prohibited actions)
  app/connectors/   typed, allowlisted source/case-management connectors (mock locally)
  app/llm/          mock + Azure OpenAI providers, sanitiser
  app/adapters/     local queue/blob ↔ Azure Service Bus/Blob, Key Vault, App Insights
  app/services/     intake, dispatch, case operations, audit, metrics, controls
  app/seed/         synthetic dataset and replay scenarios
  tests/            unit · integration · e2e (248 tests)
frontend/           React 18 · TypeScript · Vite · Tailwind · TanStack Query · Recharts
infrastructure/
  bicep/            main.bicep + modules (Container Apps, Postgres, Service Bus, Storage, Key Vault, ACR, monitoring)
  azure/            parameter files + deployment guide
scripts/            e2e_smoke.py, azure_deploy.sh (guarded)
docs/               architecture, API, demo, security, testing, troubleshooting
.github/workflows/  CI (lint, tests on SQLite + Postgres, frontend, Bicep, compose smoke) and manual deploy
```

## Development

Backend (Python 3.11+):

```bash
cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
```

```bash
cd backend && .venv/bin/pytest -q
```

```bash
cd backend && DATABASE_URL=postgresql+asyncpg://finflow:finflow@localhost:5433/finflow .venv/bin/uvicorn app.main:app --reload --port 8010
```

Frontend (Node 20+), with the Vite dev server proxying `/api` to `localhost:8010`:

```bash
cd frontend && npm install && npm run dev
```

See [docs/testing.md](docs/testing.md) for the test matrix and acceptance gates.

## Documentation

| Doc | Contents |
|-----|----------|
| [docs/architecture.md](docs/architecture.md) | components, workflow graph, data model, reliability design |
| [docs/api.md](docs/api.md) | REST API reference, event contract, error format |
| [docs/demo.md](docs/demo.md) | step-by-step UI demo and resilience scenarios |
| [docs/security.md](docs/security.md) | safety model, RBAC, prompt-injection defence, data handling |
| [docs/testing.md](docs/testing.md) | test scenarios S1–S10, acceptance gates, how to run |
| [docs/troubleshooting.md](docs/troubleshooting.md) | common problems and fixes |
| [infrastructure/azure/README.md](infrastructure/azure/README.md) | Azure deployment (guarded, manual) |
