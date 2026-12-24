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
| Container Apps environment + 2 apps | `ca-<env>-api` (internal) and `ca-<env>-web` (public) | Consumption, min 1 replica each |

Azure OpenAI is **not** created. To use it, point `AZURE_OPENAI_ENDPOINT` / `AZURE_OPENAI_DEPLOYMENT` at
an existing deployment and grant the managed identity **Cognitive Services OpenAI User** on that
resource. Otherwise leave `llmProvider = 'mock'`.

Review current pricing for your region before deploying; minimum replicas and the Postgres server
accrue cost even when idle.

## Security design

* The backend identity has AcrPull, Key Vault Secrets User, Service Bus Data Sender + Receiver and
  Storage Blob Data Contributor — scoped to the individual resources. The public frontend runs under a
  separate identity with AcrPull only, so a compromised web container gains no data-plane access.
* The frontend image is nginx-unprivileged (port 8080) with CSP/HSTS headers; OpenAPI docs are disabled
  outside `ENVIRONMENT=local`, and the backend refuses to start with a default/short `JWT_SECRET`.
* Service Bus and Storage have key-based auth disabled; ACR admin user disabled.
* Secrets are Container Apps Key Vault references — not stored in the template outputs or app config.
* Backend ingress is internal; only the frontend is public and proxies `/api` to the backend.
* PostgreSQL requires TLS (`?ssl=require`). The template allows Azure-service traffic to the server
  (any Azure tenant's services can reach the endpoint; authentication is still required). For production,
  deploy the Container Apps environment into a VNet and use private endpoints for PostgreSQL, Key Vault,
  Service Bus and Storage with public network access disabled — not automated in this MVP template.
* `prod` parameters: no demo seed, Standard Service Bus (duplicate detection), General Purpose Postgres
  with zone-redundant HA, Key Vault purge protection.

## Steps

Prerequisites: Azure CLI ≥ 2.60 (`az bicep install`), an identity with Contributor + User Access
Administrator (for role assignments) on the target resource group.

```bash
az login
```

```bash
export FINFLOW_PG_PASSWORD='<strong password>' FINFLOW_JWT_SECRET="$(openssl rand -hex 32)"
```

For `prod`, register the console in Entra ID (web app, redirect URI `https://<console host>/api/v1/auth/sso/callback`) and
also export `FINFLOW_ENTRA_TENANT_ID`, `FINFLOW_ENTRA_CLIENT_ID` and `FINFLOW_ENTRA_CLIENT_SECRET`; the script stops
without them. The host is known after the first deployment, so add the redirect URI then. Afterwards create the first
admin with `python -m app.manage_users add` in the backend container.

1. **Preview** (no changes):

```bash
scripts/azure_deploy.sh --rg rg-finflow-dev --env dev
```

2. **Shared infrastructure + registry**:

```bash
scripts/azure_deploy.sh --rg rg-finflow-dev --env dev --confirm
```

3. **Build and push images** with ACR Tasks (builds run in Azure; the backend image includes the Azure SDKs):

```bash
scripts/azure_deploy.sh --rg rg-finflow-dev --env dev --tag v1 --push --confirm
```

4. **Container apps**:

```bash
scripts/azure_deploy.sh --rg rg-finflow-dev --env dev --tag v1 --apps --confirm
```

The output includes `frontendUrl`. If you set `seedDemoData = true` (dev only; off by default) the synthetic dataset and demo
accounts are created on first start.

## Configuration mapping

| Local (compose) | Azure (Container App env) |
|-----------------|---------------------------|
| `QUEUE_BACKEND=local` | `azure_servicebus`, `SERVICEBUS_NAMESPACE=<ns>.servicebus.windows.net` |
| `BLOB_BACKEND=local` | `azure_blob`, `BLOB_ACCOUNT_URL=https://<acct>.blob.core.windows.net/` |
| `JWT_SECRET`, `DATABASE_URL` env | Key Vault references (`secretRef`) |
| — | `FINFLOW_PROFILE=azure`, `AZURE_CLIENT_ID` (managed identity), `KEYVAULT_URL`, `APPLICATIONINSIGHTS_CONNECTION_STRING` |
| `LLM_PROVIDER=mock` | `mock` or `azure_openai` |

## GitHub Actions

`.github/workflows/deploy-azure.yml` is `workflow_dispatch` only and runs in a GitHub **environment**
(`dev` / `prod`) — configure required reviewers on those environments. It authenticates with OIDC
(federated credential, no client secret). Required settings per environment:

* variables: `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `AZURE_RESOURCE_GROUP`,
  `FINFLOW_ENTRA_TENANT_ID`, `FINFLOW_ENTRA_CLIENT_ID` (prod), optional `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`
* secrets: `FINFLOW_PG_PASSWORD`, `FINFLOW_JWT_SECRET`, `FINFLOW_ENTRA_CLIENT_SECRET` (prod)

## Operating

* Logs: `az containerapp logs show -g <rg> -n ca-finflow-dev-api --follow`
* Kill switch / queue pause: Connectors page (supervisor/admin) — no redeploy needed.
* Dead letters: Service Bus `finflow-alerts/$deadletterqueue` (transport failures) and the in-app
  dead-letter list (schema failures, replayable from the API).
* Teardown is intentionally not scripted. Delete the resource group yourself when you are sure.
