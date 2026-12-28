# 07 — Azure infrastructure and deployment

## Resources
| Resource | Ownership / configuration |
|---|---|
| Personal Tao resource group | explicit subscription and region; existing personal shared environment reference optional |
| Container Apps Environment | existing compatible Logistics environment OR own new workload-profiles environment using Consumption; do not alter Logistics |
| Azure Container Registry | ACR Basic candidate after actual current pricing and capacity check; admin credentials disabled; tag images with git SHA and deploy digest |
| Container App `tao-api` | FastAPI + compiled React UI, one worker, authenticated HTTPS ingress only after verified auth, explicit CPU/RAM |
| Manual Job `tao-draft` | independent CPU/RAM/timeout, mode asserted draft, no inbound HTTP |
| Manual Job `tao-produce` | independent larger render CPU/RAM/scratch, mode asserted produce |
| Storage account | private Blob container episodes (block blobs), Table Episodes; managed identity. No anonymous blob access |
| Logs | environment Log Analytics or compatible existing workspace, sanitized structured logs and retention budget |
| Foundry GPT and FLUX + Speech | reuse existing personal deployed models and quota where verified; no new deployment by default |

Model inventory: existing Azure GPT-4.1-mini (chat/structured output, used for planner/research/script/creative directors); FLUX.2 Pro (still images, current deployment previously Central US); Azure Speech (Andrew Dragon HD Omni English and classic hi-IN Madhur for verified Sanskrit). Speech is not a chat LLM. Regional endpoints need not equal compute region, but assess latency, data boundaries and egress; check actual configured owner resources; never hard-code prior URLs or keys. Remotion locally renders, not a new paid video model. No public upload, generated soundtrack or extra AI model for V1.

## Container build and runtime
Use multi-stage Docker builds: Node lockfile builds studio; Python 3.12 (uv locked deps) lean API image with built UI; worker image includes agents, Node/Remotion lockfile, compatible headless Chromium with documented fonts, FFmpeg/ffprobe. Two images initially: API and worker shared between jobs; if measured cold-start cost makes it worthwhile, split lighter draft and render worker stages later. Use pinned base image versions/digests, nonroot, writable run scratch outside application source, deterministic local install; no secret baked into image layers. Verify Linux Speech SDK, Devanagari font, H.264/AVC + AAC and headless Remotion in actual container. Build and run offline smoke before ACR push.

ACR is a registry, not compute or blob storage. GitHub Actions builds OCI images, uses short-lived Azure OIDC federation with scoped deployment permissions, pushes to ACR and pins digest for App/Jobs. Runtime identities have pull permission only on appropriate repository/registry per configured ACR permission mode (check RBAC vs ABAC). No storage/register admin password in GitHub. Existing GitHub manual workflows remain regression tools. Dedicated release workflow is manual, gated to approved environment. It must never automatically provision or start paid jobs on PR.

## Identity and access
API identity can reserve state, read authorized artifacts and start/reconcile only configured draft & produce Job resources. Job-specific identity accesses necessary storage and provider services. Azure Job start permission allows template overrides that may use identities/secrets, therefore no direct untrusted caller access, only trusted API and constrained execution template. Avoid broad Contributor grants. ACR pull identities assigned per resource (user-assigned if needed for reliable deployment); role assignment propagation verified.
- Blob and Table data roles on dedicated Tao resources; minimal sufficient scopes.
- Entra app single tenant, assignment restriction + server owner check. Auth required on every episode/artifact endpoint; reject other users, verify Range download authorization. No external ingress until private auth validated.
- Provider identity support tested individually. Where existing key-only integration is necessary, store via Container App Job secret references or Key Vault reference, never emit/read GitHub secrets out. Draft job needs GPT/MCP only; produce needs GPT/Speech/FLUX. Don't expose keys in API, front end, artifact manifests/logs.
- Bicep parameters include two job IDs, resource IDs to reuse, explicit CPU/RAM, replica timeout, retries, image digests, region, allowed tenant/user, provider endpoints/deployment names, secret references/identity. Secrets supplied securely out-of-band. No literal credentials in parameter file.

## Deployment gates
1. Read-only environment/resource/region/SKU/quota and auth inventory with owner. Decide reuse vs new environment and estimated cost.
2. Build container images locally, run offline full pipeline and UI. Validate Bicep build/lint/what-if with no mutation; review changes to existing resources (zero Logistics changes).
3. After approval, provision only named Tao resources and ACR; configure identities/role scopes and service secret references; push tested digests; deploy API private authenticated and jobs. Start neither job automatically.
4. Verify deployed health, login, non-owner denial, storage read/write, job mode config, image pull, API fast acceptance and draft/produce offline demo. Owner starts a bounded fresh live question only after reviewing estimated provider cost.
5. Inspect final report, actual Azure usage and latency; keep prior revision/digests for rollback. Do not delete prior resource or data automatically. User reviews first real new-topic reel.

Cost = ACR registry tier + storage (bytes/operations/egress) + app idle/active compute/requests + job execution vCPU-seconds/GiB-seconds + logging ingestion/retention + GPT tokens + FLUX images + Speech characters. Prices change; verify region/currency, quotas, actual usage and current pricing before deployment. Start on consumption and measure; a shared environment is not free compute and two long jobs aren't free.

## Primary references (checked during design)
- [Jobs and manual start](https://learn.microsoft.com/en-us/azure/container-apps/jobs)
- [Manual job quickstart](https://learn.microsoft.com/en-us/azure/container-apps/jobs-get-started-cli)
- [Workload profiles](https://learn.microsoft.com/en-us/azure/container-apps/workload-profiles-overview)
- [Consumption billing](https://learn.microsoft.com/en-us/azure/container-apps/billing)
- [Managed identities](https://learn.microsoft.com/en-us/azure/container-apps/managed-identity)
- [Secrets and job override risks](https://learn.microsoft.com/en-us/azure/container-apps/manage-secrets)
- [Entra authentication](https://learn.microsoft.com/en-us/azure/container-apps/authentication-entra)
- [Restrict application users](https://learn.microsoft.com/azure/active-directory/develop/howto-restrict-your-app-to-a-set-of-users)
- [Optimistic Blob concurrency](https://learn.microsoft.com/en-us/azure/storage/blobs/concurrency-manage)
Implementation must verify exact current ARM/API versions, quotas, ACR RBAC mode and deployed endpoint permissions. No estimated resource price in this spec is treated as verified.

## Implemented templates (M8)

The actual files are `infra/bootstrapping.bicep`, `infra/vault-access.bicep`,
and `infra/studio.bicep`. The bootstrap is deployed first into a dedicated
Tao resource group. It creates Basic ACR (no admin credentials or anonymous
pull), private Blob container, Table, three user-assigned identities and
scoped roles. ACR uses the standard AcrPull/AcrPush RBAC mode, with ARM
audience token support enabled for Container Apps image pulls. The owner
chooses a new Consumption-only Container Apps environment with a 30-day Log
Analytics workspace, or explicitly references the existing Logistics
environment. The latter is **not changed** by this template. Do not reuse a
shared environment until its network and security policies are reviewed.

The blob account is HTTPS-only and denies shared keys and public blobs;
versioning and seven-day deletion recovery are enabled. Azure service
endpoints remain network-reachable for V1 but require managed identity.
This is not a private network/VNet deployment. If required, a private
endpoint/VNet and runner reachability are a separate design exercise.

One dedicated managed identity per role. The API receives only Blob Data
Reader and Table Data Contributor at the actual container/table, AcrPull,
the Entra app's one secret reference and narrowly scoped permissions for
the two declared manual jobs. The draft/produce identities receive only
their respective Key Vault secret(s), the two storage data roles and AcrPull.
Provider keys never go into the API container. The bootstrap grants
Key Vault Secrets User on the named secret resources in an existing
RBAC-enabled vault; no secret values are read, entered in the Bicep parameter
file or returned as outputs. Role definitions are restricted to the Tao
resource group; job start/read is assigned on the two individual job resources.
Azure's start API can override worker templates, so this API identity
remains a trusted high-value principal; restrict anyone else who can start
jobs or change app configuration.

The API deployment uses owner-only Microsoft Entra Easy Auth at HTTPS
ingress, tenant-specific issuer, exact audience and owner object ID.
The app independently verifies the injected tenant and object claims. Initial
deployment sets `STUDIO_SERVING_ENABLED=false`, which denies every private
endpoint even if a client forges identity headers during auth-configuration
creation. Enable only after verifying the platform auth config, untrusted
HTTP rejection and the owner callback registration. No public data or
anonymous app use is enabled. The HTTPS hostname can be reached from the
browser once authorized; this is not a private IP endpoint.

First build three images from one reviewed commit SHA; use ACR manifest
digests (`sha256:…`) for the actual deployments instead of mutable tags.
API scale defaults 0–1 replica at 0.5 vCPU/1 GiB. Each independent job is
manual, one completion and one parallel replica, retry limit zero.
Draft starts at 1 vCPU/2 GiB with 30-minute timeout; produce starts at
2 vCPU/4 GiB with 60-minute timeout. No jobs are started by deployment.
This preserves the approval gate and prevents automatic duplicate paid calls.

The templates compile without Azure access using
`bash scripts/build_infra.sh`. The static test checks compiled ARM for
managed identities, private storage, exact role actions, digest images,
manual jobs, no provider secrets in the API, disabled initial serving and
owner Easy Auth. Bicep compiler success is **not** a live Azure what-if or
proof of resource availability/RBAC propagation. Owner approval is required
for any actual deployment and paid inference.

Cost-bearing resources: Basic ACR, storage transactions/capacity, ACA
consumption compute on each request/job, and Log Analytics ingestion.
Scale-to-zero reduces idle API compute; ACR and retained data can still
incur ongoing charges. The log workspace's 0.5 GB/day cap is not a budget
limit. Region, quota, Azure pricing, subscription budget and reuse/new
environment must be confirmed before any provisioning.

Official references:
[ACA Jobs](https://learn.microsoft.com/en-us/azure/container-apps/jobs);
[Entra authentication](https://learn.microsoft.com/en-us/azure/container-apps/authentication-entra);
[Key Vault secret references](https://learn.microsoft.com/en-us/azure/container-apps/manage-secrets);
[ARM long-running operations](https://learn.microsoft.com/en-us/azure/azure-resource-manager/management/async-operations);
[Azure RBAC role definitions](https://learn.microsoft.com/en-us/azure/role-based-access-control/role-definitions);
[ACR Bicep schema](https://learn.microsoft.com/en-us/azure/templates/microsoft.containerregistry/2025-11-01/registries).
