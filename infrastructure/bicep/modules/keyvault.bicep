param name string
param location string
param tags object
param purgeProtection bool = false
param privateAccess bool = false
@secure()
param jwtSecret string
@secure()
param databaseUrl string
@secure()
param entraClientSecret string = ''

resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: name
  location: location
  tags: tags
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 30
    enablePurgeProtection: purgeProtection ? true : null
    // Secrets are written by the template through Azure's management plane, which these rules do not affect.
    publicNetworkAccess: privateAccess ? 'Disabled' : 'Enabled'
    networkAcls: { bypass: 'AzureServices', defaultAction: privateAccess ? 'Deny' : 'Allow' }
  }
}

resource jwt 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'finflow-jwt-secret'
  properties: { value: jwtSecret }
}

resource dbUrl 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'finflow-database-url'
  properties: { value: databaseUrl }
}

resource entra 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (!empty(entraClientSecret)) {
  parent: kv
  name: 'finflow-entra-client-secret'
  properties: { value: entraClientSecret }
}

output id string = kv.id
output name string = kv.name
output uri string = kv.properties.vaultUri
