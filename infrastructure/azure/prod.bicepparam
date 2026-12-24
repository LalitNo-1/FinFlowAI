// Production parameters: no demo seed, Azure OpenAI (existing resource), zone-redundant Postgres,
// Standard Service Bus (duplicate detection), Key Vault purge protection.
using '../bicep/main.bicep'

param workloadName = 'finflow'
param environmentName = 'prod'
param deployApps = bool(readEnvironmentVariable('FINFLOW_DEPLOY_APPS', 'false'))
param backendImage = 'finflow-backend:${readEnvironmentVariable('FINFLOW_IMAGE_TAG')}'
param frontendImage = 'finflow-frontend:${readEnvironmentVariable('FINFLOW_IMAGE_TAG')}'
param postgresAdminPassword = readEnvironmentVariable('FINFLOW_PG_PASSWORD')
param jwtSecret = readEnvironmentVariable('FINFLOW_JWT_SECRET')
// Production requires organisation sign-in: deployment stops here if these are not set.
param entraTenantId = readEnvironmentVariable('FINFLOW_ENTRA_TENANT_ID')
param entraClientId = readEnvironmentVariable('FINFLOW_ENTRA_CLIENT_ID')
param entraClientSecret = readEnvironmentVariable('FINFLOW_ENTRA_CLIENT_SECRET')
param llmProvider = 'azure_openai'
param azureOpenAiEndpoint = readEnvironmentVariable('AZURE_OPENAI_ENDPOINT', '')
param azureOpenAiDeployment = readEnvironmentVariable('AZURE_OPENAI_DEPLOYMENT', '')
param seedDemoData = false
param serviceBusSku = 'Standard'
param postgresSkuName = 'Standard_D2ds_v5'
param postgresSkuTier = 'GeneralPurpose'
