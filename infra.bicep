param location string = 'swedencentral'
param suffix string = uniqueString(resourceGroup().id)

resource scheduler 'Microsoft.DurableTask/schedulers@2026-02-01' = {
  name: 'rescue-${suffix}'
  location: location
  properties: {
    sku: { name: 'Consumption' }
    ipAllowlist: ['0.0.0.0/0']
    publicNetworkAccess: 'Enabled'
  }
}

resource hub 'Microsoft.DurableTask/schedulers/taskHubs@2026-02-01' = {
  parent: scheduler
  name: 'rescue'
  properties: {}
}

resource automation 'Microsoft.Logic/automationProjects@2026-04-01-preview' = {
  name: 'rescue-learning'
  location: location
  properties: {
    description: 'Fictional order rescue learning demo; budget USD 300'
  }
}

resource automationApp 'Microsoft.Logic/automationProjects/applications@2026-04-01-preview' = {
  parent: automation
  name: 'rescue-app'
  location: location
  properties: {}
}

resource sandboxes 'Microsoft.App/sandboxGroups@2026-07-01' = {
  name: 'rescue'
  location: location
  properties: {
    defaultCpu: '1'
    defaultMemory: '2Gi'
    defaultDisk: '20Gi'
    maxSandboxCount: 3
    defaultTimeoutSeconds: 1800
  }
}

resource website 'Microsoft.Web/staticSites@2025-03-01' = {
  name: 'rescue-learning-${suffix}'
  location: 'westeurope'
  sku: {
    name: 'Free'
    tier: 'Free'
  }
  properties: {}
}

output schedulerId string = scheduler.id
output schedulerProperties object = scheduler.properties
output websiteName string = website.name
output websiteEndpoint string = 'https://${website.properties.defaultHostname}'
output automationProperties object = automation.properties
