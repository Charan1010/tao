targetScope = 'resourceGroup'
param vaultName string
param entraSecretName string
param openAiSecretName string
param speechSecretName string
param fluxSecretName string
param apiPrincipalId string
param draftPrincipalId string
param producePrincipalId string

var secretsUser = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: vaultName
}
resource entraSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: vault
  name: entraSecretName
}
resource gptSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: vault
  name: openAiSecretName
}
resource speechSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: vault
  name: speechSecretName
}
resource fluxSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: vault
  name: fluxSecretName
}
resource apiAuth 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: entraSecret
  name: guid(entraSecret.id, apiPrincipalId, secretsUser)
  properties: { roleDefinitionId: secretsUser, principalId: apiPrincipalId, principalType: 'ServicePrincipal' }
}
resource gptAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for id in [draftPrincipalId, producePrincipalId]: {
  scope: gptSecret
  name: guid(gptSecret.id, id, secretsUser)
  properties: { roleDefinitionId: secretsUser, principalId: id, principalType: 'ServicePrincipal' }
}]
resource speechAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: speechSecret
  name: guid(speechSecret.id, producePrincipalId, secretsUser)
  properties: { roleDefinitionId: secretsUser, principalId: producePrincipalId, principalType: 'ServicePrincipal' }
}
resource fluxAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: fluxSecret
  name: guid(fluxSecret.id, producePrincipalId, secretsUser)
  properties: { roleDefinitionId: secretsUser, principalId: producePrincipalId, principalType: 'ServicePrincipal' }
}
output vaultUri string = vault.properties.vaultUri
