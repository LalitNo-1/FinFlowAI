# Deploying FinFlow AI to Azure

Nothing in this repository provisions Azure resources automatically. Deployment is a deliberate,
three-step, manually confirmed process. `scripts/azure_deploy.sh` defaults to a **what-if dry run** and
only creates or changes resources with `--confirm`; it never deletes or restarts resources.

## What gets created

`infrastructure/bicep/main.bicep` (resource-group scope):

| Resource | Purpose | Dev default (indicative cost driver) |
|----------|---------|---------------------|
| Log Analytics + Application Insights | logs, traces, metrics | pay per GB ingested |
| User-assigned managed identities | backend (data-plane roles) and frontend (AcrPull only) | free |
| Key Vault (RBAC) | `finflow-jwt-secret`, `finflow-database-url`, `finflow-entra-client-secret` | per operation |
| PostgreSQL Flexible Server 16 | app data + LangGraph checkpoints | `Standard_B1ms` Burstable, 32 GB |
| Service Bus namespace + `finflow-alerts` queue | alert queue, 5 deliveries then dead-letter | Basic |
| Storage account + `finflow-evidence` container | evidence packet exports | Standard LRS |
| Container Registry | images (pulled via managed identity) | Basic |
| Virtual network, private endpoints, private DNS (`prod`) | database, secrets and storage off the internet | per endpoint per hour |
| Alert rules + e-mail action group (when `FINFLOW_ALERT_EMAIL` is set) | see *Alerts* | per rule per month |
| Container Apps environment + 2 apps | `ca-<env>-api` (internal) and `ca-<env>-web` (public) | Consumption; min 1 replica each (`prod`: 2) |

Azure OpenAI is **not** created. To use it, point `AZURE_OPENAI_ENDPOINT` / `AZURE_OPENAI_DEPLOYMENT` at
an existing deployment and `AZURE_OPENAI_RESOURCE_ID` at that account: the template then grants the backend **Cognitive
Services OpenAI User** on it. Otherwise set `FINFLOW_LLM_PROVIDER=mock`: explanations then come from fixed templates.

Review current pricing for your region before deploying; minimum replicas and the Postgres server
accrue cost even when idle.

## Security design

* The backend identity has AcrPull, Key Vault Secrets User, Service Bus Data Sender + Receiver and
  Storage Blob Data Contributor — scoped to the individual resources. The public frontend runs under a
  separate identity with AcrPull only, so a compromised web container gains no data-plane access.
* The frontend image is nginx-unprivileged (port 8080) with CSP/HSTS headers; OpenAPI docs are disabled
  outside `ENVIRONMENT=local`, and the backend refuses to start with a default/short `JWT_SECRET`.
* Service Bus and Storage have key-based auth disabled; ACR admin user disabled.
* The backend reads its secrets from Key Vault at start with its managed identity; they are not in template outputs or
  app settings.
* Backend ingress is internal; only the frontend is public and proxies `/api` to the backend.
* PostgreSQL requires TLS (`?ssl=require`).
* `prod` turns on **private networking**: PostgreSQL, Key Vault and Storage refuse public traffic and are reached through
  private endpoints. In `dev` the database accepts traffic from any Azure service (a password is still required), so use
  synthetic data there.
* Still public in `prod`, by design: the console; the registry (Entra ID sign-in, holds only code); and **Service Bus**,
  because Azure offers private endpoints only in its Premium tier. The queue accepts Entra ID sign-in only and its
  messages carry record IDs, never customer data. If your bank requires it private too, set
  `FINFLOW_SERVICEBUS_SKU=Premium` before the first deployment (a much higher fixed monthly cost).
* `prod` also refuses demo data, and has 35-day database backups, a zone-redundant standby, 90-day recovery of exported
  evidence and Key Vault purge protection.
* **Choose before the first deployment**; Azure cannot change these later without recreating the resource: private
  networking, geo-redundant backup, moving Service Bus to Premium.

## Steps

Prerequisites: Azure CLI ≥ 2.60 (`az bicep install`) and an identity with Contributor + User Access Administrator (for
role assignments). The first run also switches on the needed Azure services, which takes a subscription-level role.

```bash
az login
```

Store the two generated secrets in a password manager and **reuse the same values on every deployment**: a new database
password changes the server's, and a new JWT secret signs everyone out.

```bash
export FINFLOW_PG_PASSWORD='<12+ characters>' FINFLOW_JWT_SECRET="$(openssl rand -hex 32)"
```

Optional for `dev`, required for `prod`:

```bash
export FINFLOW_ALERT_EMAIL='<who receives alerts>'
```

`prod` needs more. Register the console in Entra ID (web app, one client secret), then set:

| Variable | Value |
|----------|-------|
| `FINFLOW_ENTRA_TENANT_ID`, `FINFLOW_ENTRA_CLIENT_ID`, `FINFLOW_ENTRA_CLIENT_SECRET` | the registration |
| `FINFLOW_ADMIN_EMAIL`, `FINFLOW_ADMIN_NAME`, `FINFLOW_ADMIN_OBJECT_ID` | the first administrator; created on first start, ignored once any user exists |
| `FINFLOW_PASSWORD_SIGN_IN` (default `true`) | any email can sign up with a password and waits for an administrator's approval; `false` allows Microsoft sign-in only |
| `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_RESOURCE_ID` | or `FINFLOW_LLM_PROVIDER=mock` |
| `FINFLOW_HIGH_AVAILABILITY` (default `true`) | `false` if your region or subscription has no zone-redundant PostgreSQL |
| `FINFLOW_GEO_BACKUP` (default `false`) | `true` to copy backups to the paired region |

The script stops with a list if something is missing.

1. **Preview** (no changes):

```bash
scripts/azure_deploy.sh --rg rg-finflow-dev --env dev
```

2. **Shared infrastructure + registry**:

```bash
scripts/azure_deploy.sh --rg rg-finflow-dev --env dev --confirm
```

3. **Build and push images**. Builds run in Azure; on a free-credit subscription, where Azure does not allow that, add
   `--local-build` to use Docker on your machine:

```bash
scripts/azure_deploy.sh --rg rg-finflow-dev --env dev --tag v1 --push --confirm
```

4. **Container apps**. Waits until the console, backend and database answer:

```bash
scripts/azure_deploy.sh --rg rg-finflow-dev --env dev --tag v1 --apps --confirm
```

The output includes `frontendUrl`.

5. **First administrator**
   * `prod`: add the printed redirect URI to the Entra registration, then sign in as the administrator you named.
   * `dev` (password sign-in): open a shell in the backend, then create the account; it asks for a password. Sign-up on a
     deployed console never makes anyone administrator.

```bash
az containerapp exec -g rg-finflow-dev -n ca-finflow-dev-api --command sh
```

```bash
python -m app.manage_users add --email you@example.com --name "Your Name" --role ADMIN --password
```

6. **Connect the bank's payments**: *Connectors → Transaction feed*, issue a credential, and have the bank's system send to
   `<frontendUrl>/api/v1/feed/transactions` (format in [docs/api.md](../../docs/api.md)). Load at least a few weeks of history
   first with `"backfill": true`, so "unusual amount" and "new device" have something to compare with.

## Configuration mapping

| Local (compose) | Azure (Container App env) |
|-----------------|---------------------------|
| `QUEUE_BACKEND=local` | `azure_servicebus`, `SERVICEBUS_NAMESPACE=<ns>.servicebus.windows.net` |
| `BLOB_BACKEND=local` | `azure_blob`, `BLOB_ACCOUNT_URL=https://<acct>.blob.core.windows.net/` |
| `JWT_SECRET`, `DATABASE_URL` env | read from Key Vault at start |
| pool defaults | `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `CHECKPOINTER_POOL_SIZE`, sized to the database tier |
| — | `FINFLOW_PROFILE=azure`, `AZURE_CLIENT_ID` (managed identity), `KEYVAULT_URL`, `APPLICATIONINSIGHTS_CONNECTION_STRING` |
| `LLM_PROVIDER=mock` | `mock` or `azure_openai` |

## GitHub Actions

`.github/workflows/deploy-azure.yml` is `workflow_dispatch` only and runs in a GitHub **environment**
(`dev` / `prod`) — configure required reviewers on those environments. It authenticates with OIDC
(federated credential, no client secret). Required settings per environment:

* variables: `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `AZURE_RESOURCE_GROUP`,
  and every non-secret variable from the table above
* secrets: `FINFLOW_PG_PASSWORD`, `FINFLOW_JWT_SECRET`, `FINFLOW_ENTRA_CLIENT_SECRET` (prod)

## Alerts

E-mailed to `FINFLOW_ALERT_EMAIL`: database not responding, high CPU or storage; alerts set aside after five failed attempts;
more than 500 alerts waiting; backend restarting or not running; console not running; server errors; errors in the backend
log. Azure sends a confirmation to the address first. Add a cost budget in the Azure portal (*Cost Management → Budgets*).

## Operating

* Logs: `az containerapp logs show -g <rg> -n ca-finflow-<env>-api --follow`
* Kill switch / queue pause: Connectors page (supervisor/admin) — no redeploy needed.
* Dead letters: Service Bus `finflow-alerts/$deadletterqueue` (transport failures) and the in-app dead-letter list
  (schema failures, replayable from the Alerts page). Investigations left unfinished are re-queued automatically.
* **New version**: steps 3 and 4 with a new `--tag`. Migrations run at start; the old version serves until the new one is ready.
* **Go back**: step 4 with the previous tag. A migration is not undone by this; restore the database if the data is wrong.
* **Forgotten password**: open a shell in the backend (step 5) and run
  `python -m app.manage_users set-password --email <email>`. FinFlow sends no e-mail, so there is no reset link.
* **Restore the database** to a point in time. This creates a *new* server and leaves the old one untouched:
  `az postgres flexible-server restore -g <rg> -n <new-name> --source-server <server> --restore-time <UTC time>`.
  In `prod`, add a private endpoint for it in the `endpoints` subnet, using the existing private DNS zone. Then set
  `FINFLOW_DATABASE_HOST=<new-name>.postgres.database.azure.com` (keep it set from now on), rerun step 4 with the current tag
  and restart the backend as below. Rehearse this once before go-live.
* **Change a secret**: export the new value, rerun step 4 with the current tag, then restart the backend, which reads secrets
  only at start: `az containerapp revision restart -g <rg> -n ca-finflow-<env>-api --revision <active revision>`.
* Teardown is intentionally not scripted. Delete the resource group yourself when you are sure.
