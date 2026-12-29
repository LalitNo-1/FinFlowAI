param baseName string
param location string
param tags object
param environmentName string
param logAnalyticsName string
@secure()
param appInsightsConnectionString string
param identityId string
param identityClientId string
param frontendIdentityId string
param registryServer string
param backendImage string
param frontendImage string
param keyVaultUri string
param serviceBusFqdn string
param serviceBusQueue string
param blobAccountUrl string
param blobContainer string
param llmProvider string
param azureOpenAiEndpoint string
param azureOpenAiDeployment string
param seedDemoData bool
param entraTenantId string
param entraClientId string
@description('With Entra sign-in: also let people sign up with any email and a password.')
param passwordSignIn bool = false
param firstAdminEmail string
param firstAdminName string
param firstAdminObjectId string
@description('Empty: no private network. Cannot be changed after the environment is created.')
param appsSubnetId string = ''
param zoneRedundant bool = false
param minReplicas int = 1
param maxBackendReplicas int = 3
@description('Connections per backend replica, sized for the database tier.')
param dbPoolSize int
param dbMaxOverflow int
param checkpointerPoolSize int

var backendName = 'ca-${baseName}-api'
var frontendName = 'ca-${baseName}-web'

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = { name: logAnalyticsName }

resource env 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-${baseName}'
  location: location
  tags: tags
  properties: {
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
    vnetConfiguration: empty(appsSubnetId) ? null : { infrastructureSubnetId: appsSubnetId, internal: false }
    zoneRedundant: zoneRedundant && !empty(appsSubnetId)
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

// The console's address is stable for the life of the environment.
var frontendOrigin = 'https://${frontendName}.${env.properties.defaultDomain}'

var useEntra = !empty(entraTenantId)

resource backend 'Microsoft.App/containerApps@2024-03-01' = {
  name: backendName
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identityId}': {} }
  }
  properties: {
    managedEnvironmentId: env.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: false          // reachable only from inside the environment (the frontend proxy)
        targetPort: 8000
        transport: 'http'
        allowInsecure: true      // internal hop frontend -> backend inside the environment
      }
      registries: [{ server: registryServer, identity: identityId }]
      // JWT_SECRET, DATABASE_URL and the Entra secret are not here: the app reads them from Key Vault at start with
      // its managed identity, which also works when the vault is reachable only through the private network.
      secrets: [{ name: 'appinsights', value: appInsightsConnectionString }]
    }
    template: {
      containers: [
        {
          name: 'backend'
          image: backendImage
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: concat([
            { name: 'FINFLOW_PROFILE', value: 'azure' }
            { name: 'ENVIRONMENT', value: environmentName }
            { name: 'AZURE_CLIENT_ID', value: identityClientId }
            { name: 'KEYVAULT_URL', value: keyVaultUri }
            { name: 'CHECKPOINTER', value: 'postgres' }
            { name: 'QUEUE_BACKEND', value: 'azure_servicebus' }
            { name: 'SERVICEBUS_NAMESPACE', value: serviceBusFqdn }
            { name: 'SERVICEBUS_QUEUE', value: serviceBusQueue }
            { name: 'BLOB_BACKEND', value: 'azure_blob' }
            { name: 'BLOB_ACCOUNT_URL', value: blobAccountUrl }
            { name: 'BLOB_CONTAINER', value: blobContainer }
            { name: 'LLM_PROVIDER', value: llmProvider }
            { name: 'AZURE_OPENAI_ENDPOINT', value: azureOpenAiEndpoint }
            { name: 'AZURE_OPENAI_DEPLOYMENT', value: azureOpenAiDeployment }
            { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', secretRef: 'appinsights' }
            { name: 'APPLICATIONINSIGHTS_STATSBEAT_DISABLED_ALL', value: 'true' } // no SDK usage statistics to Microsoft
            { name: 'CORS_ORIGINS', value: frontendOrigin }
            { name: 'SEED_ON_START', value: seedDemoData ? 'true' : 'false' }
            { name: 'DB_POOL_SIZE', value: string(dbPoolSize) }
            { name: 'DB_MAX_OVERFLOW', value: string(dbMaxOverflow) }
            { name: 'CHECKPOINTER_POOL_SIZE', value: string(checkpointerPoolSize) }
            { name: 'LOG_LEVEL', value: 'INFO' }
          ], useEntra ? [
            { name: 'AUTH_MODE', value: passwordSignIn ? 'both' : 'entra' }
            { name: 'ENTRA_TENANT_ID', value: entraTenantId }
            { name: 'ENTRA_CLIENT_ID', value: entraClientId }
            { name: 'ENTRA_REDIRECT_URI', value: '${frontendOrigin}/api/v1/auth/sso/callback' }
            { name: 'FIRST_ADMIN_EMAIL', value: firstAdminEmail }
            { name: 'FIRST_ADMIN_NAME', value: firstAdminName }
            { name: 'FIRST_ADMIN_OBJECT_ID', value: firstAdminObjectId }
          ] : [])
          probes: [
            {
              type: 'Startup' // database migrations run first; allow up to 5 minutes (10 is Azure's maximum threshold)
              httpGet: { path: '/api/v1/health', port: 8000 }
              periodSeconds: 30
              timeoutSeconds: 5
              failureThreshold: 10
            }
            {
              type: 'Liveness'
              httpGet: { path: '/api/v1/health', port: 8000 }
              periodSeconds: 15
              timeoutSeconds: 5
              failureThreshold: 4
            }
            {
              type: 'Readiness' // no traffic while the database is unreachable
              httpGet: { path: '/api/v1/health/ready', port: 8000 }
              periodSeconds: 10
              timeoutSeconds: 5
            }
          ]
        }
      ]
      scale: {
        minReplicas: minReplicas // at least 1: it also consumes the alert queue
        maxReplicas: maxBackendReplicas
        rules: [{ name: 'http', http: { metadata: { concurrentRequests: '50' } } }]
      }
    }
  }
}

resource frontend 'Microsoft.App/containerApps@2024-03-01' = {
  name: frontendName
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${frontendIdentityId}': {} }
  }
  properties: {
    managedEnvironmentId: env.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8080
        transport: 'auto'
        allowInsecure: false
      }
      registries: [{ server: registryServer, identity: frontendIdentityId }]
    }
    template: {
      containers: [
        {
          name: 'frontend'
          image: frontendImage
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [{ name: 'BACKEND_URL', value: 'http://${backend.name}' }]
          probes: [{ type: 'Liveness', httpGet: { path: '/healthz', port: 8080 }, periodSeconds: 30 }]
        }
      ]
      scale: { minReplicas: minReplicas, maxReplicas: 3 }
    }
  }
}

output frontendUrl string = 'https://${frontend.properties.configuration.ingress.fqdn}'
output entraRedirectUri string = '${frontendOrigin}/api/v1/auth/sso/callback'
output backendName string = backend.name
output backendId string = backend.id
output frontendId string = frontend.id
