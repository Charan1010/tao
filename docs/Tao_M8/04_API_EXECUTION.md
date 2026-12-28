# 04 — FastAPI, non-blocking execution and job triggering

## Request lifecycle
```mermaid
sequenceDiagram
 participant U as React
 participant A as FastAPI
 participant T as StateStore
 participant ARM as Azure Resource Manager
 participant J as Draft Job
 U->>A: POST /api/episodes (question, options, idempotency)
 A->>T: atomic reserve episode + draft run
 A->>ARM: async start exact draft job
 ARM-->>A: accepted/unknown/failed
 A-->>U: 202 with episode ID + status URL (or accurate failure)
 ARM->>J: separate execution (no API thread)
 loop progress
 J->>T: committed stage status
 U->>A: GET episode status + event cursor
 A->>T: read
 A-->>U: real progress + artifact references
 end
```
When M3 completes, API no longer polls infrastructure unnecessarily; job exits. Approve endpoint repeats the reserve-and-start pattern for the produce job. API keeps serving independent clients during provider waits.

## Routes V1 (owner authentication required except minimal health)
| Route | Contract |
|---|---|
| GET /api/health | minimal service readiness (no secrets, private detailed config health only) |
| POST /api/episodes | validate question, target, profile; idempotency key; reply 202 episode, revision, draft run, status URL |
| GET /api/episodes | bounded list scoped to owner; cursor |
| GET /api/episodes/{id} | stage statuses, revision, run, approval, warnings, artifact descriptors |
| GET /api/episodes/{id}/events?after=... | bounded ordered sanitized events, next cursor |
| GET /api/episodes/{id}/revisions/{rev}/artifacts/{kind} | approved artifact lookup, JSON/Range bytes or narrowly scoped short-lived read-only SAS |
| POST /api/episodes/{id}/approve | revision/sha and explicit generation profile; return 202, producing requested |
| POST /api/episodes/{id}/regenerate | revision and feedback, creates new unapproved draft |
| POST /api/episodes/{id}/retry | safe checkpoint only; explicit action on ambiguous paid request |
| GET /api/episodes/{id}/runs/{run_id} | confirmed execution and diagnostic summary |

Prefer polling every 2–5 seconds while active, exponential backoff/cursor, stop on approval/terminal states. Resume poll on refresh. Abort old requests on episode switch. No WebSocket/SSE until metrics show need. API return limits and ranges: don't repeatedly include full graph/media in every status response.

## When to use which concurrency mechanism
| Operation | Design choice | Why/limits |
|---|---|---|
| Async HTTP to ARM, GPT, MCP / async Azure SDK | async def + await | idle network intervals free the loop; timeouts and bounded concurrent requests |
| Sync speech SDK futures/get, local file operations, sync SDK calls | await asyncio.to_thread(...) using bounded thread pool/semaphore | keeps main loop responsive; a thread is not a queue or durability guarantee |
| Native C/C++ code that releases GIL, e.g. verified operation | bounded threads if measured useful | only operations that release GIL can parallelize Python-side execution with other work; don't assume all NumPy/Pillow operations |
| Pure Python CPU-heavy | process pool only if profiling justifies within job | each process separate GIL, memory copy/IPC overhead; avoid in API |
| Remotion/Node/FFmpeg/Chromium | child processes inside produce job; await asyncio.create_subprocess_exec (or offload blocking subprocess in synchronous worker) | external processes really run in parallel; cap render concurrency and memory |
| Long workflow | Azure Job execution | distinct finite lifetime, CPU/RAM, restart boundary, durable checkpoints |
No create_task-only dispatch for durable work. No blocking SDK call, time.sleep, synchronous render or whole MP4 loaded in main event loop. A request awaits ARM acceptance, not execution completion. One Uvicorn worker initially. Use async client lifetime in lifespan, pooled connections, bounded timeouts. CPU budget needs measurement; don't add process pools unnecessarily.

## Azure adapters
JobStarter interface start(mode, episode_id, rev, run_id) -> LaunchReceipt; reconcile(read-only state). LocalJobStarter launches a separate subprocess for local integration, not a thread in API. AzureJobStarter uses managed identity access token scoped to ARM, exact configured job resource for mode, allowlisted fixed command/env override only for opaque IDs, with validated timeout and errors. Don't forward arbitrary Azure Job templates or provider credentials supplied by client. Current config single AZURE_JOB_RESOURCE_ID needs explicit two-ID replacement with compatibility test and no silent mixups. Use official Jobs Start API version checked during implementation.

Authorization: authenticated Entra owner object+tenant identity verified server-side. Azure Easy Auth alone validates identity but default tenant access is broader; restrict assigned owner and server check. Auth headers only from trusted platform ingress; local demo binds loopback and clearly labels unsafe for external use. No raw secrets/SAS tokens in logs or UI. Reject cross-episode artifact path traversal; only typed known artifacts.

## Reconciliation
For launch accepted but response lost, state becomes start_unknown, UI shows uncertainty. API can inspect known execution/claim without retry side effect. Heartbeat stale is not proof remote job stopped. Job with duplicated execution loses CAS claim, exits before any provider. On cancellation/retry, preserve earlier artifacts; no hidden rerun.
