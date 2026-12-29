targetScope = 'resourceGroup'

@description('Same prefix as the reviewed bootstrap deployment.')
@minLength(3)
@maxLength(10)
param prefix string = 'tao'
param location string
param environmentId string
param environmentDefaultDomain string
param registryName string
param storageAccountName string
param dispatchRoleId string

@description('Owner-only initial role assignment; routine Contributor releases must leave false.')
param assignJobDispatchRoles bool = false
@description('The exact Azure Key Vault URI from bootstrap; values are never submitted to ARM.')
param vaultUri string
param entraSecretName string = 'tao-entra-client-secret'
param openAiSecretName string = 'tao-openai-key'
param speechSecretName string = 'tao-speech-key'
param fluxSecretName string = 'tao-flux-key'

@description('Pre-created single-tenant Entra application registration and the one permitted human owner.')
param entraClientId string
param ownerTenantId string
param ownerObjectId string

@description('Full sha256: digest for each image published from one reviewed commit. No latest tag.')
@minLength(71)
@maxLength(71)
param apiImageDigest string
@minLength(71)
@maxLength(71)
param draftImageDigest string
@minLength(71)
@maxLength(71)
param produceImageDigest string

@description('Existing Azure model deployments only; no new model deployments are created.')
param azureOpenAiBaseUrl string
param azureOpenAiDeployment string = 'gpt-4.1-mini'
param azureSpeechRegion string
param azureFluxUrl string
param azureFluxDeployment string = 'FLUX.2-pro'
param visvarupaMcpUrl string = 'https://visvarupa.pages.dev/api/mcp'

@description('Must be false on the first deployment. Enable only after Easy Auth, owner allowlist and callback verification.')
param enableStudio bool = false

@description('Serve only the bundled read-only showcase. All worker entrypoints are disabled.')
param publicDemoOnly bool = true

@allowed([0, 1])
param apiMinReplicas int = 1
@minValue(15)
@maxValue(180)
param maxTargetSeconds int = 180

var appName = '${prefix}-studio'
var origin = 'https://${appName}.${environmentDefaultDomain}'
var tags = { project: 'tao', deployment: 'm8' }
var roles = ['draft', 'produce']
var jobNames = ['${prefix}-draft', '${prefix}-produce']
var imageDigests = [draftImageDigest, produceImageDigest]

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' existing = {
  name: registryName
}
resource apiIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: '${prefix}-api-mi'
}
resource jobIdentities 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = [for role in roles: {
  name: '${prefix}-${role}-mi'
}]

var publicDemoPaths = [
  '/'
  '/public-demo/config'
  '/public-demo/data'
  '/public-demo/media'
  '/public-demo/script.js'
  '/public-demo/style.css'
]
var commonEnv = [
  { name: 'STUDIO_PUBLIC_DEMO_ONLY', value: publicDemoOnly ? 'true' : 'false' }
  { name: 'STUDIO_MODE', value: 'live' }
  { name: 'STUDIO_REPLAY_ENABLED', value: 'true' }
  { name: 'STUDIO_STORAGE', value: 'azure' }
  { name: 'STUDIO_EXECUTOR', value: 'azure' }
  { name: 'STUDIO_AUTH', value: 'entra' }
  { name: 'STUDIO_OWNER_TENANT_ID', value: ownerTenantId }
  { name: 'STUDIO_OWNER_OBJECT_ID', value: ownerObjectId }
  { name: 'STUDIO_ALLOWED_ORIGIN', value: origin }
  { name: 'AZURE_STORAGE_ACCOUNT', value: storageAccountName }
  { name: 'AZURE_BLOB_CONTAINER', value: 'episodes' }
  { name: 'AZURE_TABLE_NAME', value: 'Episodes' }
  { name: 'AZURE_DRAFT_JOB_RESOURCE_ID', value: resourceId('Microsoft.App/jobs', jobNames[0]) }
  { name: 'AZURE_PRODUCE_JOB_RESOURCE_ID', value: resourceId('Microsoft.App/jobs', jobNames[1]) }
  { name: 'AZURE_JOB_CONTAINER_NAME', value: 'worker' }
  { name: 'MAX_TARGET_SECONDS', value: string(maxTargetSeconds) }
  { name: 'LOG_LEVEL', value: 'INFO' }
]
var workerEnv = [
  { name: 'LLM_PROVIDER', value: 'azure' }
  { name: 'VISVARUPA_MCP_URL', value: visvarupaMcpUrl }
  { name: 'AZURE_OPENAI_BASE_URL', value: azureOpenAiBaseUrl }
  { name: 'AZURE_OPENAI_DEPLOYMENT', value: azureOpenAiDeployment }
  { name: 'AZURE_OPENAI_API_KEY', secretRef: 'gpt-key' }
  { name: 'ENABLE_ANIMATION', value: 'false' }
]
var mediaEnv = [
  { name: 'AZURE_SPEECH_REGION', value: azureSpeechRegion }
  { name: 'AZURE_SPEECH_KEY', secretRef: 'speech-key' }
  { name: 'AZURE_FLUX_URL', value: azureFluxUrl }
  { name: 'AZURE_FLUX_DEPLOYMENT', value: azureFluxDeployment }
  { name: 'AZURE_FLUX_API_KEY', secretRef: 'flux-key' }
]

resource jobs 'Microsoft.App/jobs@2025-07-01' = [for (role, i) in roles: {
  name: jobNames[i]
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${jobIdentities[i].id}': {} }
  }
  properties: {
    environmentId: environmentId
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: role == 'draft' ? 1800 : 3600
      replicaRetryLimit: 0
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      registries: [{
        server: registry.properties.loginServer
        identity: jobIdentities[i].id
      }]
      secrets: concat(
        [{
          name: 'gpt-key'
          keyVaultUrl: uri(vaultUri, 'secrets/${openAiSecretName}')
          identity: jobIdentities[i].id
        }],
        role == 'produce' ? [
          {
            name: 'speech-key'
            keyVaultUrl: uri(vaultUri, 'secrets/${speechSecretName}')
            identity: jobIdentities[i].id
          }
          {
            name: 'flux-key'
            keyVaultUrl: uri(vaultUri, 'secrets/${fluxSecretName}')
            identity: jobIdentities[i].id
          }
        ] : []
      )
    }
    template: {
      containers: [{
        name: 'worker'
        image: '${registry.properties.loginServer}/tao/${role}@${imageDigests[i]}'
        resources: {
          cpu: role == 'draft' ? 1 : 2
          memory: role == 'draft' ? '2Gi' : '4Gi'
        }
        env: concat(commonEnv, publicDemoOnly ? [] : workerEnv, [
          { name: 'AZURE_MANAGED_IDENTITY_CLIENT_ID', value: jobIdentities[i].properties.clientId }
          { name: 'JOB_MODE', value: role }
        ], !publicDemoOnly && role == 'produce' ? mediaEnv : [])
      }]
    }
  }
}]

resource jobDispatch 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (role, i) in roles: if (assignJobDispatchRoles) {
  scope: jobs[i]
  name: guid(jobs[i].id, apiIdentity.id, dispatchRoleId)
  properties: {
    principalId: apiIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: dispatchRoleId
  }
}]

resource api 'Microsoft.App/containerApps@2025-07-01' = {
  name: appName
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${apiIdentity.id}': {} }
  }
  properties: {
    environmentId: environmentId
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8000
        allowInsecure: false
        transport: 'http'
        traffic: [{ latestRevision: true, weight: 100 }]
      }
      registries: [{
        server: registry.properties.loginServer
        identity: apiIdentity.id
      }]
      // Only the Entra web-app secret enters the API service. It holds no paid model keys.
      secrets: [{
        name: 'entra-client-secret'
        keyVaultUrl: uri(vaultUri, 'secrets/${entraSecretName}')
        identity: apiIdentity.id
      }]
    }
    template: {
      containers: [{
        name: 'api'
        image: '${registry.properties.loginServer}/tao/api@${apiImageDigest}'
        resources: { cpu: json('0.5'), memory: '1Gi' }
        env: concat(commonEnv, [
          { name: 'AZURE_MANAGED_IDENTITY_CLIENT_ID', value: apiIdentity.properties.clientId }
          { name: 'STUDIO_SERVING_ENABLED', value: enableStudio ? 'true' : 'false' }
        ])
        probes: [
          { type: 'Startup', tcpSocket: { port: 8000 }, initialDelaySeconds: 5, periodSeconds: 5, failureThreshold: 30 }
          { type: 'Readiness', tcpSocket: { port: 8000 }, periodSeconds: 10, failureThreshold: 6 }
          { type: 'Liveness', tcpSocket: { port: 8000 }, periodSeconds: 15, failureThreshold: 6 }
        ]
      }]
      scale: {
        minReplicas: apiMinReplicas
        maxReplicas: 1
        rules: [{ name: 'http', http: { metadata: { concurrentRequests: '10' } } }]
      }
    }
  }
  dependsOn: [jobDispatch]
}
resource auth 'Microsoft.App/containerApps/authConfigs@2025-07-01' = {
  parent: api
  name: 'current'
  properties: {
    platform: { enabled: true }
    globalValidation: {
      unauthenticatedClientAction: 'RedirectToLoginPage'
      redirectToProvider: 'azureactivedirectory'
      excludedPaths: publicDemoOnly ? publicDemoPaths : []
    }
    httpSettings: { requireHttps: true }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          clientId: entraClientId
          clientSecretSettingName: 'entra-client-secret'
          openIdIssuer: uri(environment().authentication.loginEndpoint, '${ownerTenantId}/v2.0')
        }
        validation: {
          allowedAudiences: [entraClientId]
          defaultAuthorizationPolicy: { allowedPrincipals: { identities: [ownerObjectId] } }
        }
      }
    }
    login: { tokenStore: { enabled: false } }
  }
}
output studioUrl string = 'https://${api.properties.configuration.ingress.fqdn}'
output expectedOrigin string = origin
output servingEnabled bool = enableStudio
output draftJobId string = jobs[0].id
output produceJobId string = jobs[1].id
