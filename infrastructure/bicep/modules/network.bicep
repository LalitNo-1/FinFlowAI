// Private network: the apps run in one subnet and reach the database, secrets and storage through private
// endpoints in another. Only the console's ingress is public.
param name string
param location string
param tags object
param postgresId string
param keyVaultId string
param storageId string
@description('Empty unless the namespace is Premium: Service Bus supports private endpoints only in that tier.')
param serviceBusId string = ''

// Avoids the ranges Container Apps reserves (169.254/16, 172.30/16, 172.31/16, 192.0.2/24, 100.100/16).
resource vnet 'Microsoft.Network/virtualNetworks@2024-01-01' = {
  name: 'vnet-${name}'
  location: location
  tags: tags
  properties: {
    addressSpace: { addressPrefixes: ['10.40.0.0/16'] }
    subnets: [
      {
        name: 'apps'
        properties: {
          addressPrefix: '10.40.0.0/23'
          delegations: [{ name: 'containerapps', properties: { serviceName: 'Microsoft.App/environments' } }]
        }
      }
      {
        name: 'endpoints'
        properties: { addressPrefix: '10.40.2.0/27' }
      }
    ]
  }
}

var targets = concat([
  { key: 'postgres', id: postgresId, group: 'postgresqlServer', zone: 'privatelink.postgres.database.azure.com' }
  { key: 'keyvault', id: keyVaultId, group: 'vault', zone: 'privatelink.vaultcore.azure.net' }
  { key: 'blob', id: storageId, group: 'blob', zone: 'privatelink.blob.${environment().suffixes.storage}' }
], empty(serviceBusId) ? [] : [
  { key: 'servicebus', id: serviceBusId, group: 'namespace', zone: 'privatelink.servicebus.windows.net' }
])

resource zones 'Microsoft.Network/privateDnsZones@2020-06-01' = [for t in targets: {
  name: t.zone
  location: 'global'
  tags: tags
}]

resource links 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = [for (t, i) in targets: {
  parent: zones[i]
  name: 'link-${name}'
  location: 'global'
  tags: tags
  properties: { registrationEnabled: false, virtualNetwork: { id: vnet.id } }
}]

resource endpoints 'Microsoft.Network/privateEndpoints@2024-01-01' = [for t in targets: {
  name: 'pe-${name}-${t.key}'
  location: location
  tags: tags
  properties: {
    subnet: { id: '${vnet.id}/subnets/endpoints' }
    privateLinkServiceConnections: [
      { name: t.key, properties: { privateLinkServiceId: t.id, groupIds: [t.group] } }
    ]
  }
}]

resource dns 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2024-01-01' = [for (t, i) in targets: {
  parent: endpoints[i]
  name: 'default'
  dependsOn: [links[i]]
  properties: {
    privateDnsZoneConfigs: [{ name: t.key, properties: { privateDnsZoneId: zones[i].id } }]
  }
}]

output appsSubnetId string = '${vnet.id}/subnets/apps'
