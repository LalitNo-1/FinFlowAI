// Dev environment parameters. Secrets are read from environment variables at deploy time —
// never commit them. See infrastructure/azure/README.md.
using '../bicep/main.bicep'

param workloadName = 'finflow'
param environmentName = 'dev'
param deployApps = bool(readEnvironmentVariable('FINFLOW_DEPLOY_APPS', 'false'))
param backendImage = 'finflow-backend:${readEnvironmentVariable('FINFLOW_IMAGE_TAG', 'latest')}'
param frontendImage = 'finflow-frontend:${readEnvironmentVariable('FINFLOW_IMAGE_TAG', 'latest')}'
param postgresAdminPassword = readEnvironmentVariable('FINFLOW_PG_PASSWORD')
param jwtSecret = readEnvironmentVariable('FINFLOW_JWT_SECRET')
param llmProvider = 'mock'
param seedDemoData = true // synthetic demo data only
param serviceBusSku = 'Basic'
param postgresSkuName = 'Standard_B1ms'
param postgresSkuTier = 'Burstable'
