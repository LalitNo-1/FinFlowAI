param name string
param location string
param tags object
param adminLogin string
@secure()
param adminPassword string
param skuName string
param skuTier string
param highAvailability bool = false
param privateAccess bool = false
@minValue(7)
@maxValue(35)
param backupRetentionDays int = 7
@description('Copy backups to the paired region. Can only be chosen when the server is created.')
param geoRedundantBackup bool = false
param databaseName string = 'finflow'

resource server 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: name
  location: location
  tags: tags
  sku: {
    name: skuName
    tier: skuTier
  }
  properties: {
    version: '16'
    administratorLogin: adminLogin
    administratorLoginPassword: adminPassword
    storage: { storageSizeGB: 32, autoGrow: 'Enabled' }
    backup: { backupRetentionDays: backupRetentionDays, geoRedundantBackup: geoRedundantBackup ? 'Enabled' : 'Disabled' }
    highAvailability: { mode: highAvailability ? 'ZoneRedundant' : 'Disabled' }
    authConfig: { passwordAuth: 'Enabled', activeDirectoryAuth: 'Disabled' }
    network: { publicNetworkAccess: privateAccess ? 'Disabled' : 'Enabled' }
  }
}

// Without private networking the apps connect from Azure's shared addresses, so all Azure traffic must be let in.
resource allowAzure 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = if (!privateAccess) {
  parent: server
  name: 'AllowAzureServices'
  properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
}

resource db 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: server
  name: databaseName
  dependsOn: [allowAzure] // the server accepts one management operation at a time
  properties: { charset: 'UTF8', collation: 'en_US.utf8' }
}

output id string = server.id
output fqdn string = server.properties.fullyQualifiedDomainName
output databaseName string = db.name
