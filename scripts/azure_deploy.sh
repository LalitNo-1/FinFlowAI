#!/usr/bin/env bash
# FinFlow AI — guarded Azure deployment helper.
#
# Default is a dry run: checks plus `az deployment group what-if`. Nothing is created, changed or deleted
# unless you pass --confirm. This script never deletes or restarts Azure resources.
#
#   scripts/azure_deploy.sh --rg rg-finflow-dev --env dev                                  # preview
#   scripts/azure_deploy.sh --rg rg-finflow-dev --env dev --confirm                        # 1. infrastructure + registry
#   scripts/azure_deploy.sh --rg rg-finflow-dev --env dev --tag v1 --push --confirm        # 2. build & push images
#   scripts/azure_deploy.sh --rg rg-finflow-dev --env dev --tag v1 --apps --confirm        # 3. container apps + health check
#
# --local-build  build images with Docker on this machine instead of in Azure (free-credit subscriptions cannot use ACR Tasks)
# Settings are read from FINFLOW_* environment variables; see infrastructure/azure/README.md.
set -euo pipefail

RG="" ENV="dev" CONFIRM=0 PUSH=0 APPS=0 LOCAL=0 LOCATION="${AZURE_LOCATION:-eastus}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TAG="${FINFLOW_IMAGE_TAG:-$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || date +%Y%m%d%H%M)}"
fail() { echo "error: $*" >&2; exit 2; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --rg) RG="$2"; shift 2 ;;
    --env) ENV="$2"; shift 2 ;;
    --location) LOCATION="$2"; shift 2 ;;
    --tag) TAG="$2"; shift 2 ;;
    --push) PUSH=1; shift ;;
    --local-build) LOCAL=1; shift ;;
    --apps) APPS=1; shift ;;
    --confirm) CONFIRM=1; shift ;;
    -h|--help) sed -n 2,15p "$0"; exit 0 ;;
    *) fail "unknown argument: $1" ;;
  esac
done
[[ -n "$RG" ]] || fail "--rg is required"
command -v az >/dev/null || fail "Azure CLI (az) is required"
PARAMS="$ROOT/infrastructure/azure/$ENV.bicepparam"
TEMPLATE="$ROOT/infrastructure/bicep/main.bicep"
[[ -f "$PARAMS" ]] || fail "no parameter file $PARAMS"

if [[ $PUSH -eq 0 ]]; then
  # An unset GitHub variable arrives as an empty string, so test for content, not just presence.
  need=(FINFLOW_PG_PASSWORD FINFLOW_JWT_SECRET)
  if [[ "$ENV" == prod ]]; then
    need+=(FINFLOW_ENTRA_TENANT_ID FINFLOW_ENTRA_CLIENT_ID FINFLOW_ENTRA_CLIENT_SECRET
           FINFLOW_ADMIN_EMAIL FINFLOW_ADMIN_OBJECT_ID FINFLOW_ALERT_EMAIL)
    if [[ "${FINFLOW_LLM_PROVIDER:-azure_openai}" == azure_openai ]]; then
      need+=(AZURE_OPENAI_ENDPOINT AZURE_OPENAI_DEPLOYMENT AZURE_OPENAI_RESOURCE_ID)
    fi
  fi
  missing=(); for v in "${need[@]}"; do [[ -n "${!v:-}" ]] || missing+=("$v"); done
  [[ ${#missing[@]} -eq 0 ]] || fail "set these first: ${missing[*]}"
  [[ ${#FINFLOW_JWT_SECRET} -ge 32 ]] || fail "FINFLOW_JWT_SECRET needs at least 32 characters (openssl rand -hex 32)"
  kinds=0
  for class in '[a-z]' '[A-Z]' '[0-9]' '[^a-zA-Z0-9]'; do [[ "$FINFLOW_PG_PASSWORD" =~ $class ]] && kinds=$((kinds + 1)); done
  [[ ${#FINFLOW_PG_PASSWORD} -ge 12 && ${#FINFLOW_PG_PASSWORD} -le 128 && $kinds -ge 3 ]] ||
    fail "FINFLOW_PG_PASSWORD needs 12-128 characters from three of: lower case, upper case, digits, symbols"
  # Empty strings would override the defaults in the parameter file.
  for v in FINFLOW_LLM_PROVIDER FINFLOW_HIGH_AVAILABILITY FINFLOW_GEO_BACKUP FINFLOW_SERVICEBUS_SKU FINFLOW_PASSWORD_SIGN_IN; do
    [[ -n "${!v:-}" ]] || unset "$v"
  done
fi
export FINFLOW_IMAGE_TAG="$TAG"
FINFLOW_DEPLOY_APPS=$([[ $APPS -eq 1 ]] && echo true || echo false); export FINFLOW_DEPLOY_APPS

echo "Subscription: $(az account show --query '{name:name,id:id}' -o tsv)"
echo "Resource group: $RG  environment: $ENV  image tag: $TAG  deployApps: $FINFLOW_DEPLOY_APPS"
output() { az deployment group show -g "$RG" -n finflow-main --query "properties.outputs.$1.value" -o tsv; }

if [[ $PUSH -eq 1 ]]; then
  ACR=$(output registryName) || true
  [[ -n "${ACR:-}" ]] || fail "registry not found — deploy infrastructure first"
  if [[ $CONFIRM -ne 1 ]]; then
    echo "[dry run] would build & push finflow-backend:$TAG and finflow-frontend:$TAG to $ACR (add --confirm)"; exit 0
  fi
  if [[ $LOCAL -eq 1 ]]; then
    command -v docker >/dev/null || fail "--local-build needs Docker"
    SERVER=$(output registryLoginServer)
    az acr login -n "$ACR"
    # Container Apps runs amd64; without this an Apple Silicon Mac would push images that cannot start.
    docker buildx build --platform linux/amd64 --provenance=false --push -t "$SERVER/finflow-backend:$TAG" --build-arg INSTALL_AZURE=true "$ROOT/backend"
    docker buildx build --platform linux/amd64 --provenance=false --push -t "$SERVER/finflow-frontend:$TAG" "$ROOT/frontend"
  else
    # ACR Tasks builds in Azure: no local Docker needed.
    hint="Building in Azure failed. Free-credit subscriptions cannot use ACR Tasks: retry with --local-build."
    az acr build -r "$ACR" -t "finflow-backend:$TAG" --build-arg INSTALL_AZURE=true "$ROOT/backend" || fail "$hint"
    az acr build -r "$ACR" -t "finflow-frontend:$TAG" "$ROOT/frontend" || fail "$hint"
  fi
  exit 0
fi

# A new subscription has most services switched off; switching them on is free.
PROVIDERS=(Microsoft.App Microsoft.ContainerRegistry Microsoft.DBforPostgreSQL Microsoft.Insights Microsoft.KeyVault
           Microsoft.ManagedIdentity Microsoft.Network Microsoft.OperationalInsights Microsoft.ServiceBus Microsoft.Storage)
off=()
for p in "${PROVIDERS[@]}"; do
  [[ "$(az provider show -n "$p" --query registrationState -o tsv 2>/dev/null)" == Registered ]] || off+=("$p")
done

if [[ $CONFIRM -ne 1 ]]; then
  [[ ${#off[@]} -eq 0 ]] || echo "[dry run] --confirm would switch on these services for the subscription: ${off[*]}"
  if az group show -n "$RG" >/dev/null 2>&1; then
    az deployment group what-if -g "$RG" -n finflow-main -f "$TEMPLATE" -p "$PARAMS"
  else
    echo "[dry run] resource group $RG does not exist; --confirm would create it in $LOCATION"
  fi
  echo; echo "Dry run only. Re-run with --confirm to apply. Review costs before applying (see infrastructure/azure/README.md)."
  exit 0
fi

for p in "${off[@]+"${off[@]}"}"; do
  echo "Switching on $p"
  az provider register -n "$p" --wait || fail "could not switch on $p — ask a subscription owner to register it"
done
az group show -n "$RG" >/dev/null 2>&1 || az group create -n "$RG" -l "$LOCATION" --tags workload=finflow-ai environment="$ENV" >/dev/null

if [[ $APPS -eq 1 ]]; then
  ACR=$(output registryName) || true
  [[ -n "${ACR:-}" ]] || fail "registry not found — deploy infrastructure first"
  for image in finflow-backend finflow-frontend; do
    az acr repository show -n "$ACR" --image "$image:$TAG" >/dev/null 2>&1 || fail "$image:$TAG is not in the registry — run --push with the same --tag first"
  done
fi

az deployment group create -g "$RG" -n finflow-main -f "$TEMPLATE" -p "$PARAMS" \
  --query 'properties.outputs' -o jsonc

if [[ $APPS -eq 1 ]]; then
  URL=$(output frontendUrl)
  echo "Waiting for $URL to answer (up to 5 minutes)"
  for _ in $(seq 1 "${FINFLOW_HEALTH_ATTEMPTS:-30}"); do
    if curl -fsS --max-time 10 "$URL/api/v1/health/ready" >/dev/null 2>&1; then
      echo "Healthy: the console, backend and database are working."
      [[ "$ENV" != prod ]] || echo "Entra ID redirect URI to register: $(output entraRedirectUri)"
      exit 0
    fi
    sleep "${FINFLOW_HEALTH_WAIT:-10}"
  done
  echo "error: not healthy yet. See why: az containerapp logs show -g $RG -n $(output backendAppName) --tail 100" >&2
  exit 1
fi
