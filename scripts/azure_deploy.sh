#!/usr/bin/env bash
# FinFlow AI — guarded Azure deployment helper.
#
# Default is a dry run: `az deployment group what-if` only. Nothing is created, changed or deleted
# unless you pass --confirm. This script never deletes or restarts Azure resources.
#
#   export FINFLOW_PG_PASSWORD='...'  FINFLOW_JWT_SECRET="$(openssl rand -hex 32)"
#   scripts/azure_deploy.sh --rg rg-finflow-dev --env dev                       # what-if (infra)
#   scripts/azure_deploy.sh --rg rg-finflow-dev --env dev --confirm             # 1. infra + registry
#   scripts/azure_deploy.sh --rg rg-finflow-dev --env dev --push --confirm      # 2. build & push images
#   scripts/azure_deploy.sh --rg rg-finflow-dev --env dev --apps --confirm      # 3. container apps
set -euo pipefail

RG="" ENV="dev" CONFIRM=0 PUSH=0 APPS=0 LOCATION="${AZURE_LOCATION:-eastus}"
TAG="${FINFLOW_IMAGE_TAG:-$(git rev-parse --short HEAD 2>/dev/null || date +%Y%m%d%H%M)}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --rg) RG="$2"; shift 2 ;;
    --env) ENV="$2"; shift 2 ;;
    --location) LOCATION="$2"; shift 2 ;;
    --tag) TAG="$2"; shift 2 ;;
    --push) PUSH=1; shift ;;
    --apps) APPS=1; shift ;;
    --confirm) CONFIRM=1; shift ;;
    -h|--help) sed -n 2,13p "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[[ -n "$RG" ]] || { echo "--rg is required" >&2; exit 2; }
command -v az >/dev/null || { echo "Azure CLI (az) is required" >&2; exit 2; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PARAMS="$ROOT/infrastructure/azure/$ENV.bicepparam"
TEMPLATE="$ROOT/infrastructure/bicep/main.bicep"
[[ -f "$PARAMS" ]] || { echo "no parameter file $PARAMS" >&2; exit 2; }
if [[ "$ENV" == prod ]]; then
  # An unset GitHub variable arrives as an empty string, which would silently deploy local password sign-in.
  for v in FINFLOW_ENTRA_TENANT_ID FINFLOW_ENTRA_CLIENT_ID FINFLOW_ENTRA_CLIENT_SECRET; do
    [[ -n "${!v:-}" ]] || { echo "$v is required for prod (organisation sign-in)" >&2; exit 2; }
  done
fi
export FINFLOW_IMAGE_TAG="$TAG"
export FINFLOW_DEPLOY_APPS=$([[ $APPS -eq 1 ]] && echo true || echo false)

echo "Subscription: $(az account show --query '{name:name,id:id}' -o tsv)"
echo "Resource group: $RG  environment: $ENV  image tag: $TAG  deployApps: $FINFLOW_DEPLOY_APPS"

if [[ $PUSH -eq 1 ]]; then
  ACR=$(az deployment group show -g "$RG" -n finflow-main --query properties.outputs.registryName.value -o tsv)
  [[ -n "$ACR" ]] || { echo "registry not found — deploy infrastructure first" >&2; exit 1; }
  if [[ $CONFIRM -ne 1 ]]; then
    echo "[dry run] would build & push finflow-backend:$TAG and finflow-frontend:$TAG to $ACR (add --confirm)"; exit 0
  fi
  # ACR Tasks builds in Azure: no local Docker login or registry admin credentials required.
  az acr build -r "$ACR" -t "finflow-backend:$TAG" --build-arg INSTALL_AZURE=true "$ROOT/backend"
  az acr build -r "$ACR" -t "finflow-frontend:$TAG" "$ROOT/frontend"
  exit 0
fi

if [[ $CONFIRM -ne 1 ]]; then
  az group show -n "$RG" >/dev/null 2>&1 || echo "[dry run] resource group $RG does not exist; --confirm would create it in $LOCATION"
  if az group show -n "$RG" >/dev/null 2>&1; then
    az deployment group what-if -g "$RG" -n finflow-main -f "$TEMPLATE" -p "$PARAMS"
  fi
  echo; echo "Dry run only. Re-run with --confirm to apply. Review costs before applying (see infrastructure/azure/README.md)."
  exit 0
fi

az group show -n "$RG" >/dev/null 2>&1 || az group create -n "$RG" -l "$LOCATION" --tags workload=finflow-ai environment="$ENV" >/dev/null
az deployment group create -g "$RG" -n finflow-main -f "$TEMPLATE" -p "$PARAMS" \
  --query 'properties.outputs' -o jsonc
