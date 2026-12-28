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
