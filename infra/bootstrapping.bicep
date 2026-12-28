targetScope = 'resourceGroup'

@description('Use a dedicated Tao resource group, not the AI Logistics application resource group.')
@minLength(3)
@maxLength(10)
param prefix string = 'tao'
param location string = resourceGroup().location

@description('Default: create an independent Consumption environment. Reuse only after confirming its network, region and logging policies.')
param reuseExistingEnvironment bool = false
param existingEnvironmentName string = ''
param existingEnvironmentResourceGroup string = resourceGroup().name

@description('Existing Azure RBAC-enabled Key Vault in the same subscription; no secret values are passed to ARM.')
param vaultName string
param vaultResourceGroup string = resourceGroup().name
param entraSecretName string = 'tao-entra-client-secret'
param openAiSecretName string = 'tao-openai-key'
param speechSecretName string = 'tao-speech-key'
param fluxSecretName string = 'tao-flux-key'

@description('Non-secret object ID of the trusted GitHub OIDC deployment service principal. Optional during an owner-run bootstrap.')
param registryPushPrincipalObjectId string = ''

var suffix = uniqueString(resourceGroup().id)
var tags = { project: 'tao', deployment: 'm8' }
var roles = ['api', 'draft', 'produce']
var acrPull = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
var acrPush = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '8311e382-0749-4cb8-b61a-304f252e45ec')
var blobReader = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1')
var blobContributor = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'ba92f5b4-2d11-453d-a403-e96b0029c9fe')
var tableContributor = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3')

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' = {
  name: '${prefix}${suffix}acr'
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: {
    adminUserEnabled: false
    anonymousPullEnabled: false
    publicNetworkAccess: 'Enabled'
    roleAssignmentMode: 'LegacyRegistryPermissions'
    policies: {
      azureADAuthenticationAsArmPolicy: { status: 'enabled' }
    }
  }
}

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: '${prefix}${suffix}'
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    accessTier: 'Hot'
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    allowCrossTenantReplication: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: 'Enabled'
  }
}
resource blobs 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
  properties: {
    isVersioningEnabled: true
    deleteRetentionPolicy: { enabled: true, days: 7 }
    containerDeleteRetentionPolicy: { enabled: true, days: 7 }
  }
}
resource episodes 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobs
  name: 'episodes'
  properties: { publicAccess: 'None' }
}
resource tables 'Microsoft.Storage/storageAccounts/tableServices@2023-05-01' = {
  parent: storage
  name: 'default'
}
resource stateTable 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' = {
  parent: tables
  name: 'Episodes'
}

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' = if (!reuseExistingEnvironment) {
  name: '${prefix}-logs-${suffix}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: json('0.5') }
  }
}
resource newEnvironment 'Microsoft.App/managedEnvironments@2025-07-01' = if (!reuseExistingEnvironment) {
  name: '${prefix}-env'
  location: location
  tags: tags
  properties: {
    zoneRedundant: false
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: workspace!.properties.customerId
        // This is an internal ARM-to-service reference, never a deployment output.
        sharedKey: workspace!.listKeys().primarySharedKey
      }
    }
  }
}
resource existingEnvironment 'Microsoft.App/managedEnvironments@2025-07-01' existing = if (reuseExistingEnvironment) {
  name: existingEnvironmentName
  scope: resourceGroup(existingEnvironmentResourceGroup)
}

resource identities 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for role in roles: {
  name: '${prefix}-${role}-mi'
  location: location
  tags: tags
}]

resource registryPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (role, i) in roles: {
  scope: registry
  name: guid(registry.id, identities[i].id, acrPull)
  properties: {
    roleDefinitionId: acrPull
    principalId: identities[i].properties.principalId
    principalType: 'ServicePrincipal'
  }
}]
resource registryPusher 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(registryPushPrincipalObjectId)) {
  scope: registry
  name: guid(registry.id, registryPushPrincipalObjectId, acrPush)
  properties: {
    roleDefinitionId: acrPush
    principalId: registryPushPrincipalObjectId
    principalType: 'ServicePrincipal'
  }
}
resource blobAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (role, i) in roles: {
  scope: episodes
  name: guid(episodes.id, identities[i].id, role == 'api' ? blobReader : blobContributor)
  properties: {
    roleDefinitionId: role == 'api' ? blobReader : blobContributor
    principalId: identities[i].properties.principalId
    principalType: 'ServicePrincipal'
  }
}]
resource tableAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (role, i) in roles: {
  scope: stateTable
  name: guid(stateTable.id, identities[i].id, tableContributor)
  properties: {
    roleDefinitionId: tableContributor
    principalId: identities[i].properties.principalId
    principalType: 'ServicePrincipal'
  }
}]

module vaultAccess 'vault-access.bicep' = {
  name: '${prefix}-vault-access'
  scope: resourceGroup(vaultResourceGroup)
  params: {
    vaultName: vaultName
    entraSecretName: entraSecretName
    openAiSecretName: openAiSecretName
    speechSecretName: speechSecretName
    fluxSecretName: fluxSecretName
    apiPrincipalId: identities[0].properties.principalId
    draftPrincipalId: identities[1].properties.principalId
    producePrincipalId: identities[2].properties.principalId
  }
}

// Read/start only: no update, stop, exec, listSecrets, wildcard or subscription-wide assignment.
resource dispatchRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(resourceGroup().id, 'tao-job-dispatch-v1')
  properties: {
    roleName: 'Tao job dispatch ${suffix}'
    description: 'Read and start named Tao jobs, read their execution IDs and status.'
    type: 'CustomRole'
    assignableScopes: [resourceGroup().id]
    permissions: [{
      actions: [
        'Microsoft.App/jobs/read'
        'Microsoft.App/jobs/start/action'
        'Microsoft.App/jobs/execution/read'
        'Microsoft.App/jobs/executions/read'
      ]
      notActions: []
      dataActions: []
      notDataActions: []
    }]
  }
}
resource operationReadRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(resourceGroup().id, 'tao-job-operation-read-v1')
  properties: {
    roleName: 'Tao job operation read ${suffix}'
    description: 'Read long-running Microsoft.App operation references in the dedicated Tao resource group.'
    type: 'CustomRole'
    assignableScopes: [resourceGroup().id]
    permissions: [{
      actions: [
        'Microsoft.App/locations/containerappsjoboperationresults/read'
        'Microsoft.App/locations/containerappsjoboperationstatuses/read'
        'Microsoft.App/locations/operationresults/read'
        'Microsoft.App/locations/operationstatuses/read'
      ]
      notActions: []
      dataActions: []
      notDataActions: []
    }]
  }
}
resource operationRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, identities[0].id, operationReadRole.name)
  properties: {
    roleDefinitionId: operationReadRole.id
    principalId: identities[0].properties.principalId
    principalType: 'ServicePrincipal'
  }
}

output registryName string = registry.name
output registryLoginServer string = registry.properties.loginServer
output storageAccountName string = storage.name
output environmentId string = reuseExistingEnvironment ? existingEnvironment!.id : newEnvironment!.id
output environmentDefaultDomain string = reuseExistingEnvironment ? existingEnvironment!.properties.defaultDomain : newEnvironment!.properties.defaultDomain
output environmentLocation string = reuseExistingEnvironment ? existingEnvironment!.location : newEnvironment!.location
output identityNames object = {
  api: identities[0].name
  draft: identities[1].name
  produce: identities[2].name
}
output dispatchRoleId string = dispatchRole.id
output vaultUri string = vaultAccess.outputs.vaultUri
