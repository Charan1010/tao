# Tao M8: owner-approved deployment runbook

**Status:** application, Azure storage adapters, Docker targets and Bicep
compiled and tested offline. No live Azure resources are provisioned by this
work. The manual deployment workflow is prepared but must not be dispatched
until Charan approves the subscription, region, cost and identity choices.

## 1. Review the exact main commit and CI

The M8 recovery landed as individually reviewed PRs on main. Never merge the
superseded stack. New code and infrastructure changes use separate reviewed
pull requests targeting main directly. The deployment runner checks the exact
main commit passed the five main CI jobs including container replay and Bicep.

## 2. Choose the deployment and verify cost (before any Azure write)

| Choice | Recommended V1 | Reason |
|---|---|---|
| Resource group | New, dedicated Tao RG | Scope IAM, billing, cleanup and role operations; don't change Logistics RG |
| Container Apps environment | New Consumption environment | Independent logging/security and easier interview explanation; reuse existing only by choice |
| Region | Same approved region as chosen ACA environment | Existing Foundry/Speech may be in other regions; validate quota and cross-region latency |
| Registry | New dedicated ACR Basic | Small private image library, managed identity pulls; no admin password |
| Storage | Standard LRS, private Blob and Table | Durable state and versioned artifacts; independent of API and job lifetimes |
| API | 0–1 replica, 0.5 vCPU / 1 GiB | Scale down when idle, respond via async API; cold start tradeoff |
| Draft | Manual one replica, 1 vCPU / 2 GiB | M0–M3, bounded timeout, no automatic duplicate retry |
| Produce | Manual one replica, 2 vCPU / 4 GiB | M4–M7; Chromium and render isolated; start at preview scale |
| Logs | 30-day Log Analytics, 0.5 GB/day ingestion cap | Enough for troubleshooting; not a spend cap |

Review the actual Azure Pricing Calculator for the chosen region, budget alert
thresholds and quota before provisioning. ACR has an ongoing SKU charge,
storage and logs charge by use/retention, ACA jobs and API consumption incur
compute charges when active, and existing GPT/FLUX/Speech calls are billed
separately. A budget alert is not a hard spending stop. Do **not** enable a
new paid model deployment. No pipeline invocation is part of infrastructure
deployment. Ensure approval is explicit before any real generation.

## 3. Provision prerequisites explicitly (owner)

1. Create the reviewed dedicated Tao resource group. Reuse the existing
   app registration **only** if appropriate; otherwise register a dedicated
   single-tenant web application in Microsoft Entra. Note its **Application
   (client) ID**, the **Directory (tenant) ID**, and your user **Object ID**.
   These IDs are distinct. The application registration is for browser
   sign-in, not deployment or workers.
2. Use or create an Azure RBAC-enabled Key Vault. Store the existing Azure
   GPT, FLUX and Speech API keys and the new Entra web application client
   secret there. Name the secrets as below; no values are copied into
   workflow inputs, source files, chat or GitHub variables. Vault firewall
   and DNS must allow the intended Container Apps environment to resolve them.
   Do not rotate or expose existing GitHub secrets just to perform this setup.
3. Create a distinct **deployment** service principal (or managed identity)
   with a GitHub OIDC federated credential. Scope trust to
   the exact GitHub signed subject for `tao-azure-deploy` (including immutable
   owner/repository IDs if present in the real token), audience
   `api://AzureADTokenExchange`. Configure a GitHub environment named
   **tao-azure-deploy**, restrict deployment branches to main, require owner
   review, and prevent unreviewed deployment. If the GitHub plan cannot enforce
   required reviewers, use the local owner-run commands instead of enabling
   a less-protected workflow.
4. Bootstrap needs resource creation and custom role/role assignment permissions
   in the Tao RG, plus permission to assign the secret-scoped roles in the
   reviewed vault resource group. Prefer an owner-run, time-bounded bootstrap
   if granting that ability to CI is not appropriate. Do not grant subscription
   Owner or broad Logistics permissions to the runtime identities. The
   deployment principal needs scoped ACR push and reviewed app/job update
   permissions for release. After bootstrap, remove elevated bootstrap-only
   access if it is not needed for a reviewed future infrastructure change.
   The API and two worker identities are created by Bicep and are separate
   from both the web app registration and deployment identity.

## 4. Configure non-secret GitHub environment variables

The workflow reads variables under the protected `tao-azure-deploy` environment.
Every endpoint must refer to an existing authorized resource. No provider key
or client secret belongs in the workflow environment variables.

| Variable | Value / default |
|---|---|
| AZURE_CLIENT_ID | Deployment identity application/client ID |
| AZURE_TENANT_ID | Deployment identity tenant ID |
| AZURE_SUBSCRIPTION_ID | Reviewed Azure subscription ID |
| TAO_RESOURCE_GROUP | Dedicated Tao RG (already created) |
| TAO_PREFIX | `tao` (3–10 lowercase alphanumeric chars) |
| TAO_LOCATION | Reviewed Azure region, e.g. `centralindia` only if approved |
| TAO_REUSE_EXISTING_ENVIRONMENT | `false` (default). Set true only after review |
| TAO_EXISTING_ENVIRONMENT_NAME, TAO_EXISTING_ENVIRONMENT_RG | Required only if reusing; must be same region |
| TAO_VAULT_NAME, TAO_VAULT_RG | Existing RBAC-enabled vault and its RG |
| TAO_ENTRA_SECRET_NAME | `tao-entra-client-secret` |
| TAO_OPENAI_SECRET_NAME | `tao-openai-key` |
| TAO_SPEECH_SECRET_NAME | `tao-speech-key` |
| TAO_FLUX_SECRET_NAME | `tao-flux-key` |
| TAO_ACR_PUSH_OBJECT_ID | Deployment service principal **object** ID, not client ID, if granting AcrPush in bootstrap |
| TAO_ENTRA_CLIENT_ID | Browser web app registration client ID |
| TAO_OWNER_TENANT_ID, TAO_OWNER_OBJECT_ID | Exact owner's tenant/user object IDs |
| TAO_AZURE_OPENAI_BASE_URL | Existing Foundry OpenAI v1 endpoint |
| TAO_AZURE_OPENAI_DEPLOYMENT | `gpt-4.1-mini` (confirm deployment name) |
| TAO_AZURE_SPEECH_REGION | Existing Speech region |
| TAO_AZURE_FLUX_URL | Existing FLUX endpoint |
| TAO_AZURE_FLUX_DEPLOYMENT | `FLUX.2-pro` (confirm deployment name) |
| TAO_MAX_TARGET_SECONDS | `180` hard maximum; start live smoke shorter |
| TAO_API_MIN_REPLICAS | `1` warm for testing (set `0` to scale down when idle) |

Identity secrets: **none** for OIDC. Provider secret values live only in Key
Vault; bootstrap references secret names and grants exact secret-scoped
permissions. The API's managed identity gets its Entra sign-in secret,
not model keys. ACR admin account is disabled.

## 5. Run the manual workflow one step at a time

GitHub Actions → **Tao Azure deployment (owner gated)** → Run workflow on
main. Choose the action, type its exact confirmation, and approve the
protected environment review. Do not execute these steps from a PR branch.

| Action | Exact confirmation | Effect |
|---|---|---|
| bootstrap-plan | `PLAN TAO BOOTSTRAP` | Read-only Azure ARM what-if (resource IDs only) |
| bootstrap-apply | `APPLY TAO BOOTSTRAP` | Repeat plan, reject deletion/unsupported result, provision approved ACR/Blob/Table/identities/environment/roles |
| publish-images | `PUBLISH TAO IMAGES` | Build three role targets at exact main SHA, publish to dedicated ACR, check digests; refuse overwrite |
| release-plan | `PLAN TAO LOCKED RELEASE` | Resolve the same commit's three ACR manifests and plan app/jobs/auth without provisioning |
| release-locked | `APPLY TAO LOCKED RELEASE` | Provision/update jobs and API, keep serving locked, verify HTTPS auth and exact image contracts |
| enable-studio | `ENABLE TAO AFTER OWNER SIGN-IN` | Only after manual owner callback/sign-in below; recheck auth and image/job contracts, unlock API, repeat external negative tests |
| lock-studio | `LOCK TAO STUDIO` | Disable serving, no resource deletion and no job start/stop |

Each apply has an internal what-if and refuses any delete. A plan and
typed approval are not the same thing. Review the separate plan output
before selecting the apply action. The deployment is incremental, not
complete-mode. An unsupported what-if is a blocker, not an invitation to
skip it. Do not invent subscription IDs or change existing unrelated
resources to satisfy a plan.

For an initial owner-run bootstrap, ARM what-if may report Unsupported for
secret-scoped role assignments in the nested vault module, even on a repeat
preview. Do not relax the automated plan gate. Inspect the exact intended five
assignments, review the incremental owner-run plan explicitly, and verify the
assignments after deployment. Routine release actions reuse the verified
bootstrap outputs and do not rerun this template.

After bootstrap, ensure the role assignments propagated, storage and ACR
exist, and provider secrets are present. Image publish must finish all three
roles from the exact main SHA (same commit as release); no automatic overwrite.
A partial push fails safely: inspect ACR with the owner before addressing
missing tags, or publish a new reviewed commit. Lock old manifest versions in
ACR where supported; the runtime uses content-addressed digests regardless
of tags. Never use `latest`.

### Owner callback and sign-in

After bootstrap, the environment default domain is in the non-secret ARM
deployment outputs. Register exactly:

`https://<prefix>-studio.<environment-default-domain>/.auth/login/aad/callback`

The callback must be a Web redirect URI in the single-tenant Entra app.
Do not use a wildcard or a different hostname. After release-locked, compare
the actual ACA FQDN against that value. Sign in as the one authorized owner
in your browser. A successful platform login should reach the intentional
studio-locked response (HTTP 503) rather than permit any episode operation.
Do not unlock until the owner confirms this step.

First-time job dispatch permissions: Contributor cannot assign Azure roles.
The routine release template leaves `assignJobDispatchRoles=false`. After
the initial locked release creates the two jobs, an owner must grant the API
managed identity the custom bootstrap dispatch role on the **exact two job
resource IDs**, not on the whole resource group. Retrieve the role ID from
the bootstrap deployment output, and principal ID from `tao-api-mi`.
Check existing assignments first; create only missing exact-scope assignments.
Alternatively, an owner-run first locked template deployment may explicitly
set `assignJobDispatchRoles=true` after plan review. Later Contributor
releases must leave it false. The enable action refuses to unlock until both
job-level assignments are verified. No elevated deployment identity is needed.

The enable step reads platform auth configuration and checks exact issuer,
app audience, owner allowlist and HTTPS. Plain and forged owner-shaped
headers must both receive an Entra challenge, not the locked app or data.
It verifies the exact API and job digests, then changes only
`STUDIO_SERVING_ENABLED` in a new revision. If a post-enable check fails,
it attempts to relock and fails the workflow. If the relock itself fails,
the owner must manually set the lock variable false immediately; do not
run a pipeline until the lock and auth are verified.

## 6. Live smoke (separately approved paid actions)

1. Open the authenticated URL. Verify unauthorized user/anonymous access
   is rejected; the owner can inspect the actual studio.
2. Start with a short new question, not Gita/Katha hardcoding. Before clicking
   Start draft, the owner deliberately enables the paid draft checkbox.
3. Read M2 receipts/graph and M3 script. The first job stops for approval.
4. Only after inspecting the exact script, explicitly authorize paid production.
   Check M4–M7 stage panels, actual Andrew/Madhur audio, FLUX still sequence,
   final reel and range playback. Confirm no paid request was repeated due
   to retry. Evaluate warnings; never publicly publish from the studio.
5. See Azure Cost Management for actual usage and scale diagnostics before
   changing replicas, resource sizes or inference settings.

## 7. Recovery and limits

If the ARM job start outcome is unknown, do not click a new submission merely
to retry. Inspect exact execution/state and job logs; a worker can claim
its durable reservation even before ARM returns an execution ID. A proven
lost/failed run can be handled through a reviewed retry path; no blind
resubmission. Blob/Table artifacts and state survive a disabled API or new
app revision. Locking the API does not stop already active jobs. Stop those
only with explicit owner direction through Azure, reviewing side effects.
Restore prior reviewed image digests and corresponding compatible template
only using an explicit rollback plan; no delete/complete-mode deploy.
Do not delete resource groups, storage, existing provider resources or the
shared Logistics environment.

What is verified: compiled Bicep and invariants, Azure SDK storage emulator,
real three independent local containers, Chromium draft→approval→produce.
What is not yet verified: the selected real Azure subscription's quota,
identity propagation, provider region/network, Entra callback, actual ARM
what-if, live container start and cloud billing. They are deployment gates,
not evidence the system has already been deployed.

Official reference: [GitHub OIDC with Azure](https://learn.microsoft.com/azure/developer/github/connect-from-azure-openid-connect),
[ARM what-if](https://learn.microsoft.com/en-us/azure/azure-resource-manager/templates/deploy-what-if),
[Entra Container Apps authentication](https://learn.microsoft.com/en-us/azure/container-apps/authentication-entra).

The final deployment and stage handoff diagram is
[Tao_Deployment_Architecture.svg](Tao_Deployment_Architecture.svg).
