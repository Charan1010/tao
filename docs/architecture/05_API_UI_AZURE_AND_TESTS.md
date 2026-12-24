# 05 — API and frontend contracts, Azure infrastructure, security and testing

This file covers the remaining components required to make the application complete. Read after the execution, MCP, media and storage specifications. Keep v1 small; no queue, custom graph, debate engine, complex orchestration product or public publishing.

## 1. API architecture and routing

FastAPI has one job: expose a private UI/API for managing episodes, persisting state, and starting/reconciling job executions. It does not run the research LLM or render a video in the HTTP handler. React can be built by Vite and served as static assets by FastAPI in the same app image; during local dev use Vite dev server/proxy for /api.

### Public (authenticated) API endpoints

All identifiers are opaque generated UUIDs; examples such as EP-001 are illustrative shorthand. Validate ID format server side.

| Method / route | Input | Output |
|---|---|---|
| GET /api/health | None | mode, readiness; no secrets |
| POST /api/episodes | optional question, target duration, channel config, animation preference/budget | 202 episode_id, run_id, starting status |
| GET /api/episodes | pagination optional, status filter | episode summary list |
| GET /api/episodes/{id} | ID | status, stage, revision, progress, current run and artifact manifest |
| GET /api/episodes/{id}/revisions/{rev}/artifacts/{kind} | known artifact kind | authorized JSON or streamed file / short-lived link |
| POST /api/episodes/{id}/approve | current revision, reviewed script SHA-256, approved animation budget | 202 same episode_id, new run_id, production requested |
| POST /api/episodes/{id}/regenerate | current revision, user feedback | 202 new revision draft run; prior approval invalid |
| POST /api/episodes/{id}/retry | failed run ID; explicit permission where prior paid request ambiguous | 202 same revision, resume eligible checkpoint |
| GET /api/episodes/{id}/runs/{run_id} | run ID | execution state and safe diagnostics |

These endpoints are enough. No WebSocket or SSE for job status in first version; poll every 2–5 seconds while active, back off when idle, stop on awaiting approval/complete/failed. API can reconcile stale status by querying Azure execution status on demand, with rate limit and short timeout. No extra monitoring worker necessary.

### Create example

```json
{
  "question": "Can we act without attachment to results?",
  "target_seconds": 75,
  "channel_profile": "default-in-philosophy",
  "allow_animation": false,
  "max_animated_scenes": 0
}
```

```json
{
  "episode_id": "EP-001",
  "run_id": "RUN-D1",
  "revision": 1,
  "status": "starting_draft",
  "status_url": "/api/episodes/EP-001"
}
```

This is HTTP 202 after the application durably reserves and starts/accepts the launch; it is not a video response. Include idempotency key from UI/client if repeated create requests are possible; map to existing episode rather than create two. A known start rejection returns recoverable error with existing episode ID; a timeout with unknown acceptance is recorded explicitly, not silently retried.

### Status example

```json
{
  "episode_id": "EP-001",
  "revision": 1,
  "status": "producing",
  "stage": "voiceover_and_illustrations",
  "run_id": "RUN-P1",
  "completed_scenes": 3,
  "total_scenes": 8,
  "artifacts": {
    "script": {"available": true},
    "storyboard": {"available": true},
    "final_video": {"available": false}
  },
  "updated_at": "<UTC timestamp>",
  "error": null
}
```

Progress based on actual checkpoint counts, not estimated percentage fabricated by LLM. A running ARM job has different status from our app lifecycle; successful draft run corresponds to app state awaiting_approval, not complete.

### Approval example

```json
{
  "revision": 1,
  "script_sha256": "<displayed reviewed script hash>",
  "allow_animation": false,
  "max_animated_scenes": 0
}
```

Verify current state awaiting_approval, matching reviewed script/evidence hashes and user auth, guard with ETag transaction. Never start production based on frontend's unverified yes flag alone. On conflict return 409 and current state. Distinct modes, immutable revision.

## 2. React screens

Use a compact studio, not complex dashboard:
- **Episode creation**: question or auto-topic, duration, visible live/demo badge, model/cost guard (no animation by default).
- **Episode list**: title, status, stage, timestamp.
- **Research and review panel**: plan, selected tradition, cited evidence/verse links, distinctions between translations and interpretations, script and reviewer findings. Include revision ID. Button to regenerate/approve.
- **Production panel**: actual scene/asset progress, storyboard viewer (optional simple cards), failure with safe next action. No claim that a provider-generated clip is ready before completion.
- **Completed episode**: video player, download MP4, thumbnail, description incl source attribution, captions and research sources. Preview before manual upload.
- **Settings**: channel style, voice, duration/scene caps. Changes apply to new episode or explicit revision; not existing approved runs.

No public signup or external YouTube integration. User can browse/refresh while job continues. Keep UI responsive and don't repeatedly fetch large assets during polling. Display only owner-authorized episodes; private application.

## 3. Azure resource topology and identity

```mermaid
flowchart TB
  USER["Owner / browser"]
  ENTRA["Entra ID / Easy Auth"]
  subgraph RG["Personal project resource group"]
    ENV["Container Apps Environment"]
    APP["Container App · FastAPI + React"]
    JOB["Container Apps Job · CPU, manual"]
    ACR["Container Registry"]
    ST[("One Storage account<br/>Blob containers + Episodes table")]
    LOG["Log Analytics"]
    ENV --- APP
    ENV --- JOB
    APP -->|"ARM start permission"| JOB
    ACR --> APP
    ACR --> JOB
    APP <--> ST
    JOB <--> ST
    APP -. logs .-> LOG
    JOB -. logs .-> LOG
  end
  USER --> ENTRA --> APP
  JOB --> F["Azure Foundry model deployments"]
  JOB --> S["Azure AI Speech"]
  JOB --> M["External Visvarupa MCP"]
```

Bicep defines separate Container App and Job resources, storage account/table/blob containers, ACR, managed identities, role assignments, Container Apps Environment, monitoring. Foundry/Speech resources/deployments can be preexisting in personal subscription or parameterized modules; exact model availability/quota and correct SKU must be verified before provision. One resource group is logical grouping; GPU inference happens managed remotely so no GPU workload profile needed for our worker. No storage queue.

App ingress internal only until authentication is configured, or external with enforced Entra auth and correct allowed owner identity/tenant. Validate auth end-to-end; don't treat network ingress alone as authorization. CORS limited to actual UI origins. If API user supplies arbitrary URL/provider settings, reject; endpoints come from deployment config only.

### Identities and permissions

- API identity: Table episode state read/write, authorized Blob read/write for metadata/approved manifests, trusted job read/start permissions on exact job resource. If issuing SAS, scoped user delegation permission where required.
- Job identity: access necessary private storage paths, Foundry inference and Speech auth. No job start role needed for the worker. Use managed identities/Entra tokens wherever supported.
- Both: ACR image pull permission scoped to registry. Avoid admin account password.
- Key-based provider exceptions: Azure secret references; local .env ignored by Git. Never return key in API output, store in receipts or transmit to Visvarupa.
- Trust only the API identity to start execution with override template; Azure start permission can allow specifying container settings and leveraging job's identities/secret refs. Validate exact job ID and mode, don't accept arbitrary image/env/commands from user input.

## 4. Provider adapters and workflow interface

Don't mix provider-specific code with high-level workflow. Define typed interfaces; use fixtures/implementation injection.

| Adapter | Contract |
|---|---|
| JobStarter | start(episode_id, mode, revision, run_id) -> launch receipt; reconcile(run) |
| StorageProvider | put_artifact, read_artifact, create/conditional_update episode/run, claim, list |
| VisvarupaClient | initialize/connect, list_tools, call_tool(name,args), close |
| LanguageModel | complete_with_tools, structured_output; configurable deployment |
| SpeechProvider | synthesize(text, voice) -> WAV, word timings, metadata |
| ImageProvider | generate(prompt, style, dimensions) -> still bytes/ref, usage, request metadata |
| VideoProvider | submit_image_to_video; poll; retrieve; persist request ID and status |
| Renderer | render(timeline, local assets, config) -> MP4/captions/render report |

Select one verified LLM API: Azure Chat Completions or Responses, not both in one flow. Do not assume GPT model accepts every option; use documented schema/parameters and validate JSON with typed models. Use async HTTP clients with connection reuse/lifetime; SDKs with blocking methods offload explicitly. For tool call flow see 02. For scene synchronization see 03.

Media providers:
- Azure Speech Neural TTS: synthesize per scene; use word events.
- FLUX.2 Pro: use current official provider route and deployment name; verified docs describe provider endpoint `https://RESOURCE.api.cognitive.microsoft.com/providers/blackforestlabs/v1/flux-2-pro?api-version=preview`. Check request/response shape for exact configured deployment, including URL/base64 or async handling. Never pass storyboard motion JSON as raw model parameter.
- MiniMax H3 Max Turbo: optional Foundry fal route `https://RESOURCE.services.ai.azure.com/providers/falai/minimax/h3-max-turbo/image-to-video`; provider's submit/status/result contract must be verified before use. Request duration/resolution within supported choices. Motion prompt + input image; no independent narrating model audio kept.
- FFmpeg/ffprobe available in Docker runtime and developer environment. Pin compatible version where practical; run actual commands and check exit codes/output. Fonts for captions. No generative video API is required in image-only demo.

**Cost control:** configure per-run limits on LLM rounds/tokens, MCP calls, scenes, max audio characters, image generation attempts, animation count/total seconds. Track actual usage and latency by stage. A provider quota is not just concurrency; pace requests where required. No model calls happen in offline demo; motion processing is local.

## 5. Development environment and startup

- Python version compatible with Azure SDKs, typed schema validation, async HTTP client, MCP client pinned to tested version. Node/Vite React frontend; FFmpeg/ffprobe installed locally and in Docker.
- `STUDIO_MODE=demo` default. Offline fixtures for plan/research/source/script, audio and illustration artifacts; clearly mark non-production, not researched scripture claims. No remote inference calls.
- `STUDIO_MODE=live` requires explicit credentials/deployment config and owner permission. Separate smoke test for public MCP only.
- `STUDIO_STORAGE=local|azure`, `STUDIO_EXECUTOR=local|azure`. Local background worker is a separate Python child process, not long-lived FastAPI thread. Cloud job uses ARM.
- Same workflow code for both, separate provider implementations. Never hardcode personal/work resource names.
- Docker multi-stage frontend build plus Python runtime dependencies. Registry image tagged by commit and ideally digest; API and job reference same image, different entrypoints.
- Bicep code should declare only agreed personal resources, checked with build/what-if. Deploy only after approval and known budget/region. Validate managed identity permission propagation and actual deployments.

## 6. Observability and diagnosis

Every log event carries episode_id, revision, run_id, mode, stage, scene_id if applicable; add provider request ID and safe HTTP status where needed. Never log auth headers, signed URL query strings or raw secrets. User sees friendly status and error summaries. Persist full source receipts to private Blob, not generic logs.

Measure:
- API request wall time (POST/create, approve, GET status), ARM acceptance/startup separately.
- Draft stage durations and LLM/Visvarupa call counts/errors.
- Media: wall time per voice/image/video and waiting/polling time; provider usage units.
- FFmpeg CPU time/host CPU/memory/temp disk, render wall time. Identify CPU vs I/O bottleneck using actual metrics.
- Total job wall time, asset retries, elapsed approval wait (separate from job cost), completed/failed outcomes, estimated vs metered spend.

Start with low load; use p50/p95 and throughput only when collecting enough repeated measurements. Do not horizontally scale a CPU renderer or increase API worker count until diagnosis indicates bottleneck; API isn't encoding videos.

## 7. Build and test gates

Use original Build Spec milestones M0–M9, with detail doc-specific tests. At each gate, code and run tests; no unsupported provider claims.

| Gate | Demonstrate |
|---|---|
| G1 | Local private API health, configuration, correct routing, files ignored for credentials |
| G2 | Public read-only Visvarupa MCP smoke: initialize, all six discoverable tools, real verse response; capture structure fixture |
| G3 | Planner knows catalog/previous episodes, valid preferred corpora; mock LLM calls MCP tools through harness, serialized receipts match |
| G4 | Provenance, deterministic quote checks, editorial revision loop, reject unsupported verse and invalid claims |
| G5 | Draft job exits on approval; API responds while independent slow process runs; duplicate/stale approval rejected |
| G6 | Storyboard routes fields correctly, exact script preservation and scene cap; fixture TTS actual duration/word timings correct |
| G7 | FFmpeg offline render with 2+ unequal scenes, static pan/zoom/short clip extension, master audio, synchronized captions, playable MP4 |
| G8 | Local UI end-to-end create → review → approve → complete → download; API restart doesn't lose progress; failure preserves artifacts |
| G9 | Azure container image/Bicep validation, only after authorized deploy: independent job execution, Table/Blob persisted, private access, actual model quota/connectivity check |
| G10 | One end-to-end live 60–90s episode with quality, citations, pronunciation, timing, security and cost review |

**Non-negotiable tests:** no billed media call before approval, no unknown tool execution, no fake verse citations, no unlicensed music, no double job launch or blind paid retry, no unauthorized video download/public upload, no event-loop blocking FFmpeg. Keep offline fixtures explicitly labeled. Verify environment/SDK versions, not just successful imports.

## References

- [Azure Container Apps Jobs](https://learn.microsoft.com/en-us/azure/container-apps/jobs)
- [Jobs Start REST API](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/jobs/start?view=rest-resource-manager-containerapps-2026-07-01)
- [Model catalog](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure)
- [Azure FLUX API](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/use-foundry-models-flux)
- [Azure fal API](https://learn.microsoft.com/en-us/azure/foundry/how-to/fal-ai-models/enable-fal-models)
- [Speech synthesis docs](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/text-to-speech)
- [Azure Table conditional update](https://learn.microsoft.com/en-us/rest/api/storageservices/Update-Entity2)
