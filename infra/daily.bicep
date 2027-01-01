targetScope = 'resourceGroup'

@description('Dedicated additive Tao daily deployment. No changes to existing public studio or draft/produce jobs.')
@minLength(3)
@maxLength(10)
param prefix string = 'tao'
param location string
param environmentId string
param registryName string
param storageAccountName string
param vaultName string
param vaultResourceGroup string = resourceGroup().name
param vaultUri string
param ownerTenantId string
param ownerObjectId string
@minLength(71)
@maxLength(71)
@description('Immutable produce image digest from exact main CI; contains every backend stage and FFmpeg/Remotion.')
param produceImageDigest string

@description('Nonsecret JSON configuration: exact reviewed owner policy and rates. No credentials or permits.')
param dailyConfiguration object = {}

param azureOpenAiBaseUrl string
param azureOpenAiDeployment string = 'gpt-4.1-mini'
param azureSpeechRegion string
param azureFluxUrl string
param azureFluxDeployment string = 'FLUX.2-pro'
param visvarupaMcpUrl string = 'https://visvarupa.pages.dev/api/mcp'
param openAiSecretName string = 'tao-openai-key'
param speechSecretName string = 'tao-speech-key'
param fluxSecretName string = 'tao-flux-key'
param instagramSecretName string = 'tao-instagram-token'

@description('Explicit owner RBAC bootstrap; routine Contributor deployments leave false.')
param assignDailyRoles bool = false
@description('Only the verified human owner can write grant and permit tables.')
param assignOwnerAuthorizerRoles bool = false
@description('First bootstrap identities and roles, allow propagation, then create Manual jobs. False does not delete existing resources.')
param deployJobs bool = false
@description('No paid generation by default. Also requires exact, current read-only owner grant.')
param enableLiveGeneration bool = false
@description('No publishing by default. Requires current independent one-shot permit or bounded standing owner grant.')
param enablePublication bool = false
@description('Schedule generation only after explicit owner activation and live-generation gate; default Manual.')
param enableDailyGenerationSchedule bool = false
@description('UTC schedule: 11:30 UTC = 17:00 IST; 12:30 UTC = 18:00 IST.')
@allowed(['30 11 * * *', '30 12 * * *'])
param dailyGenerationCron string = '30 11 * * *'
@description('Standing publication schedule requires separate owner grant and publication gate, disabled by default.')
param enableStandingPublicationSchedule bool = false
@description('Poll at 30-minute intervals, 12:00–16:30 UTC, within the IST day after generation.')
@allowed(['*/30 12-16 * * *'])
param standingPublicationCron string = '*/30 12-16 * * *'

@description('Account-wide lifecycle singleton: only opt in after retrieving and reviewing existing rules; no account-level settings are overwritten by default.')
param manageStagingLifecycle bool = false
@description('Exact existing policy rules, excluding an old copy of this module rule if present. Preserve all unrelated rules.')
param existingLifecycleRules array = []

var generationScheduled = deployJobs && enableLiveGeneration && enableDailyGenerationSchedule
var publisherScheduled = deployJobs && enablePublication && enableStandingPublicationSchedule
var tags = { project: 'tao', deployment: 'daily' }
var acrPull = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
var blobReader = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1')
var blobContributor = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'ba92f5b4-2d11-453d-a403-e96b0029c9fe')
var blobDelegator = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'db58b8e5-c6ad-4a2a-8342-4190687cbf4a')
var tableReader = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '76199698-9eea-4c19-bc75-cec21354c6b6')
var tableContributor = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3')
var stagingName = 'tao-instagram-staging'
var dailyStateName = 'TaoDailyState'
var generationGrantName = 'TaoGenerationGrants'
var permitName = 'TaoPublicationPermits'
var publicationLedgerName = 'TaoPublicationLedger'
var lifecycleName = 'tao-instagram-staging-expire-v1'

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' existing = {
  name: registryName
}
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageAccountName
}
// Existing bootstrap has versioning enabled. Preflight confirms actual property before M8.
resource blobs 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}
resource episodes 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' existing = {
  parent: blobs
  name: 'episodes'
}
resource tables 'Microsoft.Storage/storageAccounts/tableServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}
resource episodeStates 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' existing = {
  parent: tables
  name: 'Episodes'
}
resource staging 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobs
  name: stagingName
  properties: { publicAccess: 'None' }
}
resource dailyStates 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' = {
  parent: tables
  name: dailyStateName
}
resource generationGrants 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' = {
  parent: tables
  name: generationGrantName
}
resource publicationPermits 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' = {
  parent: tables
  name: permitName
}
resource publicationLedger 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' = {
  parent: tables
  name: publicationLedgerName
}

// ManagementPolicies/default is an account-wide singleton. Never replace blindly.
resource lifecycle 'Microsoft.Storage/storageAccounts/managementPolicies@2023-05-01' = if (manageStagingLifecycle) {
  parent: storage
  name: 'default'
  properties: {
    policy: {
      rules: concat(filter(existingLifecycleRules, rule => rule.name != lifecycleName), [{
        name: lifecycleName
        type: 'Lifecycle'
        enabled: true
        definition: {
          filters: {
            blobTypes: ['blockBlob']
            prefixMatch: ['${stagingName}/m8/']
          }
          actions: {
            baseBlob: { delete: { daysAfterModificationGreaterThan: 7 } }
            version: { delete: { daysAfterCreationGreaterThan: 7 } }
          }
        }
      }])
    }
  }
}
resource generationIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-daily-generate-mi'
  location: location
  tags: tags
}
resource publisherIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-daily-publish-mi'
  location: location
  tags: tags
}

resource generationRegistryPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: registry
  name: guid(registry.id, generationIdentity.id, acrPull)
  properties: { roleDefinitionId: acrPull, principalId: generationIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource publisherRegistryPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: registry
  name: guid(registry.id, publisherIdentity.id, acrPull)
  properties: { roleDefinitionId: acrPull, principalId: publisherIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource generationArtifacts 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: episodes
  name: guid(episodes.id, generationIdentity.id, blobContributor)
  properties: { roleDefinitionId: blobContributor, principalId: generationIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource publisherArtifacts 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: episodes
  name: guid(episodes.id, publisherIdentity.id, blobReader)
  properties: { roleDefinitionId: blobReader, principalId: publisherIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource generationEpisodeState 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: episodeStates
  name: guid(episodeStates.id, generationIdentity.id, tableContributor)
  properties: { roleDefinitionId: tableContributor, principalId: generationIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource publisherEpisodeState 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: episodeStates
  name: guid(episodeStates.id, publisherIdentity.id, tableReader)
  properties: { roleDefinitionId: tableReader, principalId: publisherIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource generationDailyState 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: dailyStates
  name: guid(dailyStates.id, generationIdentity.id, tableContributor)
  properties: { roleDefinitionId: tableContributor, principalId: generationIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource publisherDailyState 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: dailyStates
  name: guid(dailyStates.id, publisherIdentity.id, tableReader)
  properties: { roleDefinitionId: tableReader, principalId: publisherIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource generationGrantRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: generationGrants
  name: guid(generationGrants.id, generationIdentity.id, tableReader)
  properties: { roleDefinitionId: tableReader, principalId: generationIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource publisherGrantRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: generationGrants
  name: guid(generationGrants.id, publisherIdentity.id, tableReader)
  properties: { roleDefinitionId: tableReader, principalId: publisherIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource publisherPermitRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: publicationPermits
  name: guid(publicationPermits.id, publisherIdentity.id, tableReader)
  properties: { roleDefinitionId: tableReader, principalId: publisherIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource publisherLedgerWrite 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: publicationLedger
  name: guid(publicationLedger.id, publisherIdentity.id, tableContributor)
  properties: { roleDefinitionId: tableContributor, principalId: publisherIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource publisherStagingWrite 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: staging
  name: guid(staging.id, publisherIdentity.id, blobContributor)
  properties: { roleDefinitionId: blobContributor, principalId: publisherIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
// User delegation key requires account-level *action*, not account-level Blob data access.
resource publisherDelegation 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignDailyRoles) {
  scope: storage
  name: guid(storage.id, publisherIdentity.id, blobDelegator)
  properties: { roleDefinitionId: blobDelegator, principalId: publisherIdentity.properties.principalId, principalType: 'ServicePrincipal' }
}
resource ownerGrantWrite 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignOwnerAuthorizerRoles) {
  scope: generationGrants
  name: guid(generationGrants.id, ownerObjectId, tableContributor)
  properties: { roleDefinitionId: tableContributor, principalId: ownerObjectId, principalType: 'User' }
}
resource ownerPermitWrite 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (assignOwnerAuthorizerRoles) {
  scope: publicationPermits
  name: guid(publicationPermits.id, ownerObjectId, tableContributor)
  properties: { roleDefinitionId: tableContributor, principalId: ownerObjectId, principalType: 'User' }
}
module vaultAccess 'daily-vault-access.bicep' = if (assignDailyRoles && (enableLiveGeneration || enablePublication)) {
  name: '${prefix}-daily-vault-access'
  scope: resourceGroup(vaultResourceGroup)
  params: {
    vaultName: vaultName
    generationPrincipalId: generationIdentity.properties.principalId
    publisherPrincipalId: publisherIdentity.properties.principalId
    openAiSecretName: openAiSecretName
    speechSecretName: speechSecretName
    fluxSecretName: fluxSecretName
    instagramSecretName: instagramSecretName
    grantGenerationSecrets: enableLiveGeneration
    grantPublicationSecret: enablePublication
  }
}
var commonEnv = [
  { name: 'STUDIO_PUBLIC_DEMO_ONLY', value: 'false' }
  { name: 'STUDIO_MODE', value: 'live' }
  { name: 'STUDIO_STORAGE', value: 'azure' }
  // M0–M7 run sequentially inside the private job; no ARM dispatch privileges.
  { name: 'STUDIO_EXECUTOR', value: 'local' }
  { name: 'STUDIO_AUTH', value: 'entra' }
  { name: 'STUDIO_REPLAY_ENABLED', value: 'false' }
  { name: 'STUDIO_OWNER_TENANT_ID', value: ownerTenantId }
  { name: 'STUDIO_OWNER_OBJECT_ID', value: ownerObjectId }
  { name: 'AZURE_STORAGE_ACCOUNT', value: storageAccountName }
  { name: 'AZURE_BLOB_CONTAINER', value: 'episodes' }
  { name: 'AZURE_TABLE_NAME', value: 'Episodes' }
  { name: 'TAO_DAILY_CONFIGURATION_JSON', value: string(dailyConfiguration) }
  { name: 'LLM_PROVIDER', value: 'azure' }
  { name: 'ENABLE_ANIMATION', value: 'false' }
  { name: 'LOG_LEVEL', value: 'INFO' }
]
var generationSecrets = [
  { name: 'gpt-key', keyVaultUrl: uri(vaultUri, 'secrets/${openAiSecretName}'), identity: generationIdentity.id }
  { name: 'speech-key', keyVaultUrl: uri(vaultUri, 'secrets/${speechSecretName}'), identity: generationIdentity.id }
  { name: 'flux-key', keyVaultUrl: uri(vaultUri, 'secrets/${fluxSecretName}'), identity: generationIdentity.id }
]
var generationEnv = [
  { name: 'VISVARUPA_MCP_URL', value: visvarupaMcpUrl }
  { name: 'AZURE_OPENAI_BASE_URL', value: azureOpenAiBaseUrl }
  { name: 'AZURE_OPENAI_DEPLOYMENT', value: azureOpenAiDeployment }
  { name: 'AZURE_OPENAI_API_KEY', secretRef: 'gpt-key' }
  { name: 'AZURE_SPEECH_REGION', value: azureSpeechRegion }
  { name: 'AZURE_SPEECH_KEY', secretRef: 'speech-key' }
  { name: 'AZURE_FLUX_URL', value: azureFluxUrl }
  { name: 'AZURE_FLUX_DEPLOYMENT', value: azureFluxDeployment }
  { name: 'AZURE_FLUX_API_KEY', secretRef: 'flux-key' }
]
resource generateJob 'Microsoft.App/jobs@2025-07-01' = if (deployJobs) {
  name: '${prefix}-daily-generate'
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${generationIdentity.id}': {} } }
  properties: {
    environmentId: environmentId
    configuration: union({
      triggerType: generationScheduled ? 'Schedule' : 'Manual'
      replicaTimeout: 5400
      replicaRetryLimit: 0
      registries: [{ server: registry.properties.loginServer, identity: generationIdentity.id }]
      secrets: enableLiveGeneration ? generationSecrets : []
    }, generationScheduled ? {
      scheduleTriggerConfig: { cronExpression: dailyGenerationCron, parallelism: 1, replicaCompletionCount: 1 }
    } : {
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
    })
    template: {
      containers: [{
        name: 'worker'
        image: '${registry.properties.loginServer}/tao/produce@${produceImageDigest}'
        command: ['python', '-m', 'backend.daily_live_job']
        args: ['--generate']
        resources: { cpu: 2, memory: '4Gi' }
        env: concat(commonEnv, [
          { name: 'AZURE_MANAGED_IDENTITY_CLIENT_ID', value: generationIdentity.properties.clientId }
          { name: 'TAO_DAILY_LIVE_ENABLED', value: enableLiveGeneration ? 'true' : 'false' }
          { name: 'TAO_DAILY_PUBLICATION_ENABLED', value: 'false' }
          { name: 'TAO_DAILY_STANDING_PUBLICATION_ENABLED', value: 'false' }
        ], enableLiveGeneration ? generationEnv : [])
      }]
    }
  }
  dependsOn: [generationRegistryPull, generationArtifacts, generationEpisodeState, generationDailyState, generationGrantRead, vaultAccess]
}
resource publisherJob 'Microsoft.App/jobs@2025-07-01' = if (deployJobs) {
  name: '${prefix}-daily-publish'
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${publisherIdentity.id}': {} } }
  properties: {
    environmentId: environmentId
    configuration: union({
      triggerType: publisherScheduled ? 'Schedule' : 'Manual'
      replicaTimeout: 900
      replicaRetryLimit: 0
      registries: [{ server: registry.properties.loginServer, identity: publisherIdentity.id }]
      secrets: enablePublication ? [{
        name: 'instagram-token', keyVaultUrl: uri(vaultUri, 'secrets/${instagramSecretName}'), identity: publisherIdentity.id
      }] : []
    }, publisherScheduled ? {
      scheduleTriggerConfig: { cronExpression: standingPublicationCron, parallelism: 1, replicaCompletionCount: 1 }
    } : {
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
    })
    template: {
      containers: [{
        name: 'worker'
        image: '${registry.properties.loginServer}/tao/produce@${produceImageDigest}'
        command: ['python', '-m', 'backend.daily_live_job']
        // Explicit one-shot override requires --publish --permit-id UUID.
        args: publisherScheduled ? ['--publish-standing'] : ['--help']
        resources: { cpu: 1, memory: '2Gi' }
        env: concat(commonEnv, [
          { name: 'AZURE_MANAGED_IDENTITY_CLIENT_ID', value: publisherIdentity.properties.clientId }
          { name: 'TAO_DAILY_LIVE_ENABLED', value: enablePublication ? 'true' : 'false' }
          { name: 'TAO_DAILY_PUBLICATION_ENABLED', value: enablePublication ? 'true' : 'false' }
          { name: 'TAO_DAILY_STANDING_PUBLICATION_ENABLED', value: publisherScheduled ? 'true' : 'false' }
        ], enablePublication ? [
          { name: 'TAO_INSTAGRAM_ACCESS_TOKEN', secretRef: 'instagram-token' }
        ] : [])
      }]
    }
  }
  dependsOn: [publisherRegistryPull, publisherArtifacts, publisherEpisodeState, publisherDailyState, publisherGrantRead, publisherPermitRead, publisherLedgerWrite, publisherStagingWrite, publisherDelegation, vaultAccess]
}
output generationIdentityName string = generationIdentity.name
output publicationIdentityName string = publisherIdentity.name
output generationJobName string = '${prefix}-daily-generate'
output publicationJobName string = '${prefix}-daily-publish'
output manualOnly bool = !generationScheduled && !publisherScheduled
output publicationManualOnly bool = !publisherScheduled
output standingPublicationScheduleEnabled bool = publisherScheduled
output generationScheduleEnabled bool = generationScheduled
output generationEnabled bool = enableLiveGeneration && deployJobs
output publicationEnabled bool = enablePublication && deployJobs
