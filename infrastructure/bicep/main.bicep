// FinFlow AI — Azure deployment (resource-group scope).
//
// Provisions: Log Analytics + Application Insights, user-assigned managed identity, Key Vault (RBAC),
// Azure Database for PostgreSQL Flexible Server, Service Bus (alert queue + DLQ), Storage (evidence export
// blobs), Azure Container Registry, and a Container Apps environment running the backend (internal ingress)
// and the frontend (external ingress, proxies /api to the backend).
//
// Nothing here runs automatically. Deploy deliberately (see infrastructure/azure/README.md):
//   1. deployApps=false  -> shared resources + registry
//   2. build & push images to the registry
//   3. deployApps=true   -> container apps
targetScope = 'resourceGroup'

@description('Short workload name used in resource names.')
@minLength(3)
@maxLength(12)
param workloadName string = 'finflow'

@allowed(['dev', 'test', 'staging', 'prod'])
param environmentName string = 'dev'

param location string = resourceGroup().location

@description('Deploy the container apps (requires images already pushed to the registry).')
param deployApps bool = false

@description('Backend image tag in the registry, e.g. finflow-backend:1.0.0')
param backendImage string = 'finflow-backend:latest'

@description('Frontend image tag in the registry, e.g. finflow-frontend:1.0.0')
param frontendImage string = 'finflow-frontend:latest'

@description('PostgreSQL administrator login.')
param postgresAdminLogin string = 'finflowadmin'

@secure()
@description('PostgreSQL administrator password (stored only in Key Vault as part of the connection string).')
param postgresAdminPassword string

@secure()
@minLength(32)
@description('JWT signing secret (stored in Key Vault).')
param jwtSecret string

@description('Entra ID directory (tenant) ID. With entraClientId and entraClientSecret, sign-in uses Entra ID; empty keeps local accounts.')
param entraTenantId string = ''

@description('Entra ID application (client) ID of the FinFlow console registration.')
param entraClientId string = ''

@description('With Entra sign-in: also let people sign up with any email and a password. An administrator approves each one.')
param passwordSignIn bool = false

@secure()
@description('Client secret of that registration (stored in Key Vault).')
param entraClientSecret string = ''

@allowed(['mock', 'azure_openai'])
param llmProvider string = 'mock'

@description('Existing Azure OpenAI endpoint (optional; this template does not create Azure OpenAI).')
param azureOpenAiEndpoint string = ''

param azureOpenAiDeployment string = ''

@description('Seed synthetic demo data on startup. Never enable for production.')
param seedDemoData bool = false

@description('Resource ID of that Azure OpenAI account. When set, the backend is granted access to it.')
param azureOpenAiResourceId string = ''

@description('First administrator when Entra sign-in is used; ignored once any user exists.')
param firstAdminEmail string = ''
param firstAdminName string = ''
@description('Object ID of that person in Entra ID.')
param firstAdminObjectId string = ''

@description('Database, secrets and storage reachable only from a private network. Choose before the first deployment of the apps.')
param privateNetworking bool = false

@description('Zone-redundant database standby and apps. Not offered in every region or subscription.')
param highAvailability bool = false

param backupRetentionDays int = 7
@description('Address of a server restored from backup. Empty: the server created by this template.')
param databaseHostOverride string = ''
param geoRedundantBackup bool = false

@description('E-mail address for operational alerts. Empty: no alerts are created.')
param alertEmail string = ''

@description('Premium is needed only to give the queue a private endpoint too; it costs far more.')
@allowed(['Basic', 'Standard', 'Premium'])
param serviceBusSku string = 'Basic'

param postgresSkuName string = 'Standard_B1ms'

@allowed(['Burstable', 'GeneralPurpose', 'MemoryOptimized'])
param postgresSkuTier string = 'Burstable'

param tags object = {
  workload: 'finflow-ai'
  environment: environmentName
  dataClassification: environmentName == 'prod' ? 'confidential' : 'synthetic'
}

var suffix = uniqueString(resourceGroup().id, workloadName, environmentName)
// The small dev database allows 35 connections and a rollout briefly runs old and new replicas side by side.
var smallDatabase = postgresSkuTier == 'Burstable'
var openAiParts = split(empty(azureOpenAiResourceId) ? '//${subscription().subscriptionId}//${resourceGroup().name}////' : azureOpenAiResourceId, '/')
var baseName = '${workloadName}-${environmentName}'

module monitoring 'modules/monitoring.bicep' = {
  name: 'monitoring'
  params: {
    name: baseName
    location: location
    tags: tags
  }
}

module identity 'modules/identity.bicep' = {
  name: 'identity'
  params: {
    name: 'id-${baseName}'
    location: location
    tags: tags
  }
}

// The public frontend gets its own identity with AcrPull only: compromising the nginx container must not
// yield the backend's Key Vault, Service Bus or Storage permissions.
module frontendIdentity 'modules/identity.bicep' = {
  name: 'identity-web'
  params: {
    name: 'id-${baseName}-web'
    location: location
    tags: tags
  }
}

module registry 'modules/registry.bicep' = {
  name: 'registry'
  params: {
    name: take(toLower(replace('acr${workloadName}${environmentName}${suffix}', '-', '')), 50)
    location: location
    tags: tags
  }
}

module postgres 'modules/postgres.bicep' = {
  name: 'postgres'
  params: {
    name: 'psql-${baseName}-${take(suffix, 6)}'
    location: location
    tags: tags
    adminLogin: postgresAdminLogin
    adminPassword: postgresAdminPassword
    skuName: postgresSkuName
    skuTier: postgresSkuTier
    highAvailability: highAvailability
    privateAccess: privateNetworking
    backupRetentionDays: backupRetentionDays
    geoRedundantBackup: geoRedundantBackup
  }
}

module messaging 'modules/messaging.bicep' = {
  name: 'messaging'
  params: {
    serviceBusName: 'sb-${baseName}-${take(suffix, 6)}'
    storageName: take(toLower(replace('st${workloadName}${environmentName}${suffix}', '-', '')), 24)
    location: location
    tags: tags
    serviceBusSku: serviceBusSku
    privateAccess: privateNetworking
    storageRedundancy: highAvailability ? 'Standard_ZRS' : 'Standard_LRS'
    blobRetentionDays: environmentName == 'prod' ? 90 : 7
  }
}

module keyVault 'modules/keyvault.bicep' = {
  name: 'keyvault'
  params: {
    name: take('kv-${workloadName}-${environmentName}-${suffix}', 24)
    location: location
    tags: tags
    purgeProtection: environmentName == 'prod'
    privateAccess: privateNetworking
    jwtSecret: jwtSecret
    entraClientSecret: entraClientSecret
    databaseUrl: 'postgresql+asyncpg://${postgresAdminLogin}:${uriComponent(postgresAdminPassword)}@${empty(databaseHostOverride) ? postgres.outputs.fqdn : databaseHostOverride}:5432/${postgres.outputs.databaseName}?ssl=require'
  }
}

module roles 'modules/roles.bicep' = {
  name: 'roles'
  params: {
    principalId: identity.outputs.principalId
    registryName: registry.outputs.name
    keyVaultName: keyVault.outputs.name
    serviceBusName: messaging.outputs.serviceBusName
    storageName: messaging.outputs.storageName
    frontendPrincipalId: frontendIdentity.outputs.principalId
  }
}

module openAiRole 'modules/openai-role.bicep' = if (!empty(azureOpenAiResourceId)) {
  name: 'openai-role'
  scope: resourceGroup(openAiParts[2], openAiParts[4])
  params: {
    accountName: openAiParts[8]
    principalId: identity.outputs.principalId
  }
}

module network 'modules/network.bicep' = if (privateNetworking) {
  name: 'network'
  params: {
    name: baseName
    location: location
    tags: tags
    postgresId: postgres.outputs.id
    keyVaultId: keyVault.outputs.id
    storageId: messaging.outputs.storageId
    serviceBusId: serviceBusSku == 'Premium' ? messaging.outputs.serviceBusId : ''
  }
}

module apps 'modules/containerapps.bicep' = if (deployApps) {
  name: 'containerapps'
  dependsOn: [roles]
  params: {
    baseName: baseName
    location: location
    tags: tags
    environmentName: environmentName
    logAnalyticsName: monitoring.outputs.logAnalyticsName
    appInsightsConnectionString: monitoring.outputs.appInsightsConnectionString
    identityId: identity.outputs.id
    identityClientId: identity.outputs.clientId
    frontendIdentityId: frontendIdentity.outputs.id
    registryServer: registry.outputs.loginServer
    backendImage: '${registry.outputs.loginServer}/${backendImage}'
    frontendImage: '${registry.outputs.loginServer}/${frontendImage}'
    keyVaultUri: keyVault.outputs.uri
    serviceBusFqdn: messaging.outputs.serviceBusFqdn
    serviceBusQueue: messaging.outputs.queueName
    blobAccountUrl: messaging.outputs.blobEndpoint
    blobContainer: messaging.outputs.containerName
    llmProvider: llmProvider
    azureOpenAiEndpoint: azureOpenAiEndpoint
    azureOpenAiDeployment: azureOpenAiDeployment
    seedDemoData: seedDemoData
    entraTenantId: entraTenantId
    entraClientId: entraClientId
    passwordSignIn: passwordSignIn
    firstAdminEmail: firstAdminEmail
    firstAdminName: firstAdminName
    firstAdminObjectId: firstAdminObjectId
    appsSubnetId: privateNetworking ? network!.outputs.appsSubnetId : ''
    zoneRedundant: highAvailability
    minReplicas: environmentName == 'prod' ? 2 : 1
    maxBackendReplicas: smallDatabase ? 1 : 4
    dbPoolSize: smallDatabase ? 5 : 10
    dbMaxOverflow: smallDatabase ? 5 : 10
    checkpointerPoolSize: smallDatabase ? 4 : 10
  }
}

module alerts 'modules/alerts.bicep' = if (!empty(alertEmail)) {
  name: 'alerts'
  params: {
    name: baseName
    location: location
    tags: tags
    email: alertEmail
    postgresId: postgres.outputs.id
    serviceBusId: messaging.outputs.serviceBusId
    logAnalyticsId: monitoring.outputs.logAnalyticsId
    backendAppId: deployApps ? apps!.outputs.backendId : ''
    frontendAppId: deployApps ? apps!.outputs.frontendId : ''
    backendAppName: deployApps ? apps!.outputs.backendName : ''
  }
}

output registryLoginServer string = registry.outputs.loginServer
output registryName string = registry.outputs.name
output keyVaultName string = keyVault.outputs.name
output postgresFqdn string = postgres.outputs.fqdn
output serviceBusNamespace string = messaging.outputs.serviceBusFqdn
output frontendUrl string = deployApps ? apps!.outputs.frontendUrl : ''
output entraRedirectUri string = deployApps ? apps!.outputs.entraRedirectUri : ''
output backendAppName string = deployApps ? apps!.outputs.backendName : ''
output managedIdentityClientId string = identity.outputs.clientId
