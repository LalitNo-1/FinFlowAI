// E-mail alerts for the failures that need a person.
param name string
param location string
param tags object
param email string
param postgresId string
param serviceBusId string
param logAnalyticsId string
@description('Empty until the apps are deployed.')
param backendAppId string = ''
param frontendAppId string = ''
param backendAppName string = ''

resource group 'Microsoft.Insights/actionGroups@2023-01-01' = {
  name: 'ag-${name}'
  location: 'global'
  tags: tags
  properties: {
    groupShortName: 'finflow'
    enabled: true
    emailReceivers: [{ name: 'operations', emailAddress: email, useCommonAlertSchema: true }]
  }
}

var infra = [
  { key: 'database-down', scope: postgresId, ns: 'Microsoft.DBforPostgreSQL/flexibleServers', metric: 'is_db_alive', op: 'LessThan', value: 1, agg: 'Maximum', severity: 0, text: 'The database is not responding.' }
  { key: 'database-cpu', scope: postgresId, ns: 'Microsoft.DBforPostgreSQL/flexibleServers', metric: 'cpu_percent', op: 'GreaterThan', value: 85, agg: 'Average', severity: 2, text: 'Database CPU above 85% for 15 minutes.' }
  { key: 'database-storage', scope: postgresId, ns: 'Microsoft.DBforPostgreSQL/flexibleServers', metric: 'storage_percent', op: 'GreaterThan', value: 85, agg: 'Average', severity: 1, text: 'Database storage above 85%.' }
  { key: 'dead-letters', scope: serviceBusId, ns: 'Microsoft.ServiceBus/namespaces', metric: 'DeadletteredMessages', op: 'GreaterThan', value: 0, agg: 'Maximum', severity: 1, text: 'An alert failed five times and was set aside. It has not been investigated.' }
  { key: 'queue-backlog', scope: serviceBusId, ns: 'Microsoft.ServiceBus/namespaces', metric: 'ActiveMessages', op: 'GreaterThan', value: 500, agg: 'Average', severity: 2, text: 'More than 500 alerts are waiting for investigation.' }
]
var apps = empty(backendAppId) ? [] : [
  { key: 'api-restarts', scope: backendAppId, ns: 'Microsoft.App/containerApps', metric: 'RestartCount', op: 'GreaterThan', value: 3, agg: 'Maximum', severity: 1, text: 'The backend keeps restarting.' }
  { key: 'api-down', scope: backendAppId, ns: 'Microsoft.App/containerApps', metric: 'Replicas', op: 'LessThan', value: 1, agg: 'Maximum', severity: 0, text: 'No backend replica is running.' }
  { key: 'web-down', scope: frontendAppId, ns: 'Microsoft.App/containerApps', metric: 'Replicas', op: 'LessThan', value: 1, agg: 'Maximum', severity: 0, text: 'The console is not running.' }
]

resource metricAlerts 'Microsoft.Insights/metricAlerts@2018-03-01' = [for a in concat(infra, apps): {
  name: 'alert-${name}-${a.key}'
  location: 'global'
  tags: tags
  properties: {
    description: a.text
    severity: a.severity
    enabled: true
    scopes: [a.scope]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    autoMitigate: true
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: a.key
          metricNamespace: a.ns
          metricName: a.metric
          operator: a.op
          threshold: a.value
          timeAggregation: a.agg
        }
      ]
    }
    actions: [{ actionGroupId: group.id }]
  }
}]

resource serverErrors 'Microsoft.Insights/metricAlerts@2018-03-01' = if (!empty(frontendAppId)) {
  name: 'alert-${name}-http-5xx'
  location: 'global'
  tags: tags
  properties: {
    description: 'The console returned more than 10 server errors in 15 minutes.'
    severity: 1
    enabled: true
    scopes: [frontendAppId]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'http-5xx'
          metricNamespace: 'Microsoft.App/containerApps'
          metricName: 'Requests'
          operator: 'GreaterThan'
          threshold: 10
          timeAggregation: 'Total'
          dimensions: [{ name: 'statusCodeCategory', operator: 'Include', values: ['5xx'] }]
        }
      ]
    }
    actions: [{ actionGroupId: group.id }]
  }
}

resource errorLogs 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = if (!empty(backendAppName)) {
  name: 'alert-${name}-backend-errors'
  location: location
  tags: tags
  properties: {
    displayName: 'Backend errors in the log'
    description: 'The backend logged more than 5 errors in 15 minutes.'
    severity: 2
    enabled: true
    scopes: [logAnalyticsId]
    evaluationFrequency: 'PT15M'
    windowSize: 'PT15M'
    skipQueryValidation: true // the log table appears only after the first container writes to it
    criteria: {
      allOf: [
        {
          query: 'ContainerAppConsoleLogs_CL | where ContainerAppName_s == "${backendAppName}" | where Log_s has "ERROR"'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 5
          failingPeriods: { numberOfEvaluationPeriods: 1, minFailingPeriodsToAlert: 1 }
        }
      ]
    }
    actions: { actionGroups: [group.id] }
  }
}
