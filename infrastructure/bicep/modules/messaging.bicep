param serviceBusName string
param storageName string
param location string
param tags object
param serviceBusSku string = 'Basic'
param privateAccess bool = false
param storageRedundancy string = 'Standard_LRS'
param blobRetentionDays int = 7
param queueName string = 'finflow-alerts'
param containerName string = 'finflow-evidence'

resource sb 'Microsoft.ServiceBus/namespaces@2022-10-01-preview' = {
  name: serviceBusName
  location: location
  tags: tags
  sku: serviceBusSku == 'Premium' ? { name: 'Premium', tier: 'Premium', capacity: 1 } : { name: serviceBusSku, tier: serviceBusSku }
  properties: {
    // Private endpoints exist only in Premium. In the other tiers the queue stays reachable but accepts Entra ID
    // sign-in only, and its messages carry record IDs, never customer data.
    publicNetworkAccess: privateAccess && serviceBusSku == 'Premium' ? 'Disabled' : 'Enabled'
    disableLocalAuth: true // Entra ID (managed identity) only — no SAS keys
    minimumTlsVersion: '1.2'
  }
}

resource queue 'Microsoft.ServiceBus/namespaces/queues@2022-10-01-preview' = {
  parent: sb
  name: queueName
  properties: {
    maxDeliveryCount: 5                    // then moved to the dead-letter sub-queue
    lockDuration: 'PT2M'
    deadLetteringOnMessageExpiration: true
    defaultMessageTimeToLive: 'P7D'
    requiresDuplicateDetection: serviceBusSku != 'Basic'
    duplicateDetectionHistoryTimeWindow: serviceBusSku != 'Basic' ? 'PT30M' : null
  }
}

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageName
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: { name: storageRedundancy }
  properties: {
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false // managed identity only
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: privateAccess ? 'Disabled' : 'Enabled'
    networkAcls: { bypass: 'None', defaultAction: privateAccess ? 'Deny' : 'Allow' }
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
  properties: {
    deleteRetentionPolicy: { enabled: true, days: blobRetentionDays }
    containerDeleteRetentionPolicy: { enabled: true, days: blobRetentionDays }
    isVersioningEnabled: true // an exported evidence packet can always be recovered after an overwrite
  }
}

resource container 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: containerName
  properties: { publicAccess: 'None' }
}

output serviceBusId string = sb.id
output storageId string = storage.id
output serviceBusName string = sb.name
output serviceBusFqdn string = '${sb.name}.servicebus.windows.net'
output queueName string = queue.name
output storageName string = storage.name
output blobEndpoint string = storage.properties.primaryEndpoints.blob
output containerName string = container.name
