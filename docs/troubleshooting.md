# Troubleshooting

### `docker compose up` fails with "port is already allocated"
Another process uses 8080, 8010 or 5433. Set different host ports in `.env`:
`FRONTEND_HOST_PORT=8081`, `BACKEND_HOST_PORT=8011`, `DB_HOST_PORT=5434`, then `docker compose up -d`.
If you change `BACKEND_HOST_PORT` and run the Vite dev server, set `VITE_PROXY_TARGET=http://localhost:8011`.

### Frontend shows "Bad Gateway" / login fails with a network error
The backend is not healthy yet (migrations + seed run on first start). Check:

```bash
docker compose ps
```

```bash
docker compose logs --tail=100 backend
```

### `docker compose up` fails with "set JWT_SECRET in .env"
Compose has no built-in signing key. Create `.env` (`cp .env.example .env`) and ideally replace
`JWT_SECRET` with `openssl rand -hex 32`.

### Backend container keeps restarting
* `JWT_SECRET` must be at least 16 characters locally; outside `ENVIRONMENT=local` (or with
  `FINFLOW_PROFILE=azure`) it must be ≥ 32 characters and not a known default.
* `CORS_ORIGINS` is a comma-separated list (`http://a,http://b`), not JSON.
* Database not reachable: confirm the `db` service is healthy; `DATABASE_URL` inside compose uses host `db`, port `5432`.

### No case appears after replaying a scenario
* **Kill switch** or **queue pause** engaged — banner at the top of the console; release it on
  Connector Health (alerts held as *Paused* are re-queued).
* A connector fault is still injected — reset all to *No fault* on Connector Health.
* Check **Agent Monitoring** for a failed step; failed runs create an *Escalated* exception case.

### "Your role does not have access to this page"
Expected: e.g. analysts cannot open the Audit Center. Sign out and use supervisor/auditor/admin.

### Disposition or re-investigation returns 403
* Analysts act only on cases **assigned to them** (not unassigned ones). Replayed scenarios are assigned to
  the analyst who submitted them; otherwise ask a supervisor to assign the case.
* `ESCALATED` cases are decided or re-investigated by a supervisor.
* Overriding a decision someone else recorded needs a supervisor.

### Sign-in returns 429 "Too many failed sign-in attempts"
The account is locked for 15 minutes after 5 failed attempts (the response's `Retry-After` header says how
long). Restarting the backend clears the lock locally.

### Submitting an event returns 403 about its `source`
People may only submit `scenario_replay` events; `risk_engine` / `rules_engine` are reserved for the
platform feed.

### Start from a clean database
This deletes all local FinFlow data (synthetic only) and re-seeds on next start:

```bash
docker compose down -v
```

```bash
docker compose up -d --build
```

### Tests fail with "database finflow_test does not exist"
Create it once in the compose database:

```bash
docker compose exec db psql -U finflow -c "CREATE DATABASE finflow_test"
```

### Azure: container app fails to start
* Secrets referenced from Key Vault need the managed identity's *Key Vault Secrets User* role — the
  template assigns it, but role propagation can take a few minutes; redeploy the apps step.
* Image pull errors: images must exist in the registry with the deployed tag (`--push` step first).
* PostgreSQL connection errors: the connection string must end with `?ssl=require`.
* Logs: Log Analytics → `ContainerAppConsoleLogs_CL`, or `az containerapp logs show -g <rg> -n <app>`.
