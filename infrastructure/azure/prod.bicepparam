// Production parameters: no demo seed, Azure OpenAI (existing resource), zone-redundant Postgres,
// Standard Service Bus (duplicate detection), Key Vault purge protection, private networking, 35-day backups, alerts.
using '../bicep/main.bicep'

param workloadName = 'finflow'
param environmentName = 'prod'
param deployApps = bool(readEnvironmentVariable('FINFLOW_DEPLOY_APPS', 'false'))
param backendImage = 'finflow-backend:${readEnvironmentVariable('FINFLOW_IMAGE_TAG')}'
param frontendImage = 'finflow-frontend:${readEnvironmentVariable('FINFLOW_IMAGE_TAG')}'
param postgresAdminPassword = readEnvironmentVariable('FINFLOW_PG_PASSWORD')
param jwtSecret = readEnvironmentVariable('FINFLOW_JWT_SECRET')
// Production requires Microsoft sign-in to be set up (the first administrator uses it): deployment stops here if these are not set.
param entraTenantId = readEnvironmentVariable('FINFLOW_ENTRA_TENANT_ID')
param entraClientId = readEnvironmentVariable('FINFLOW_ENTRA_CLIENT_ID')
param entraClientSecret = readEnvironmentVariable('FINFLOW_ENTRA_CLIENT_SECRET')
// true: any email can also sign up with a password (approved by an administrator). false: Microsoft sign-in only.
param passwordSignIn = bool(readEnvironmentVariable('FINFLOW_PASSWORD_SIGN_IN', 'true'))
param firstAdminEmail = readEnvironmentVariable('FINFLOW_ADMIN_EMAIL', '')
param firstAdminName = readEnvironmentVariable('FINFLOW_ADMIN_NAME', '')
param firstAdminObjectId = readEnvironmentVariable('FINFLOW_ADMIN_OBJECT_ID', '')
param llmProvider = readEnvironmentVariable('FINFLOW_LLM_PROVIDER', 'azure_openai')
param azureOpenAiEndpoint = readEnvironmentVariable('AZURE_OPENAI_ENDPOINT', '')
param azureOpenAiDeployment = readEnvironmentVariable('AZURE_OPENAI_DEPLOYMENT', '')
param azureOpenAiResourceId = readEnvironmentVariable('AZURE_OPENAI_RESOURCE_ID', '')
param seedDemoData = false
param privateNetworking = true
param highAvailability = bool(readEnvironmentVariable('FINFLOW_HIGH_AVAILABILITY', 'true'))
param backupRetentionDays = 35
param geoRedundantBackup = bool(readEnvironmentVariable('FINFLOW_GEO_BACKUP', 'false'))
param databaseHostOverride = readEnvironmentVariable('FINFLOW_DATABASE_HOST', '')
param alertEmail = readEnvironmentVariable('FINFLOW_ALERT_EMAIL')
param serviceBusSku = readEnvironmentVariable('FINFLOW_SERVICEBUS_SKU', 'Standard')
param postgresSkuName = 'Standard_D2ds_v5'
param postgresSkuTier = 'GeneralPurpose'
