targetScope = 'resourceGroup'

// Explicit owner-reviewed bootstrap only. Existing secrets, no values read or emitted.
param vaultName string
param generationPrincipalId string
param publisherPrincipalId string
param openAiSecretName string
param speechSecretName string
param fluxSecretName string
param instagramSecretName string
param grantGenerationSecrets bool = false
param grantPublicationSecret bool = false

var secretsUser = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: vaultName
}
resource generationSecrets 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = [for secretName in [openAiSecretName, speechSecretName, fluxSecretName]: {
  parent: vault
  name: secretName
}]
resource instagramSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: vault
  name: instagramSecretName
}
resource generationAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for i in range(0, 3): if (grantGenerationSecrets) {
  scope: generationSecrets[i]
  name: guid(generationSecrets[i].id, generationPrincipalId, secretsUser)
  properties: { roleDefinitionId: secretsUser, principalId: generationPrincipalId, principalType: 'ServicePrincipal' }
}]
resource publisherAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (grantPublicationSecret) {
  scope: instagramSecret
  name: guid(instagramSecret.id, publisherPrincipalId, secretsUser)
  properties: { roleDefinitionId: secretsUser, principalId: publisherPrincipalId, principalType: 'ServicePrincipal' }
}
