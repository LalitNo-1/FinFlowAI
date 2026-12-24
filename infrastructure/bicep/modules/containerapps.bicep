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

var backendName = 'ca-${baseName}-api'
var frontendName = 'ca-${baseName}-web'

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = { name: logAnalyticsName }

resource env 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-${baseName}'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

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
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: false          // reachable only from inside the environment (the frontend proxy)
        targetPort: 8000
        transport: 'http'
        allowInsecure: true      // internal hop frontend -> backend inside the environment
      }
      registries: [{ server: registryServer, identity: identityId }]
      secrets: concat([
        { name: 'jwt-secret', keyVaultUrl: '${keyVaultUri}secrets/finflow-jwt-secret', identity: identityId }
        { name: 'database-url', keyVaultUrl: '${keyVaultUri}secrets/finflow-database-url', identity: identityId }
        { name: 'appinsights', value: appInsightsConnectionString }
      ], useEntra ? [
        { name: 'entra-client-secret', keyVaultUrl: '${keyVaultUri}secrets/finflow-entra-client-secret', identity: identityId }
      ] : [])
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
            { name: 'DATABASE_URL', secretRef: 'database-url' }
            { name: 'JWT_SECRET', secretRef: 'jwt-secret' }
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
            { name: 'CORS_ORIGINS', value: frontendOrigin }
            { name: 'SEED_ON_START', value: string(seedDemoData) }
            { name: 'LOG_LEVEL', value: 'INFO' }
          ], useEntra ? [
            { name: 'AUTH_MODE', value: 'entra' }
            { name: 'ENTRA_TENANT_ID', value: entraTenantId }
            { name: 'ENTRA_CLIENT_ID', value: entraClientId }
            { name: 'ENTRA_CLIENT_SECRET', secretRef: 'entra-client-secret' }
            { name: 'ENTRA_REDIRECT_URI', value: '${frontendOrigin}/api/v1/auth/sso/callback' }
          ] : [])
          probes: [
            {
              type: 'Liveness'
              httpGet: { path: '/api/v1/health', port: 8000 }
              initialDelaySeconds: 20
              periodSeconds: 15
            }
            {
              type: 'Readiness'
              httpGet: { path: '/api/v1/health', port: 8000 }
              initialDelaySeconds: 10
              periodSeconds: 10
            }
          ]
        }
      ]
      scale: {
        minReplicas: 1 // keeps the Service Bus consumer running
        maxReplicas: 3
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
      scale: { minReplicas: 1, maxReplicas: 3 }
    }
  }
}

output frontendUrl string = 'https://${frontend.properties.configuration.ingress.fqdn}'
output backendInternalHost string = backend.name
