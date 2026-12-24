# 01 — Execution architecture, job modes, workers and event loops

## 1. The exact components

A **Container App** is an always-available (or scale-to-zero) HTTP application. A **Container Apps Job** is a configuration for finite computations. Each execution starts container replica(s), runs a command and terminates. Jobs have no public HTTP ingress for our episode workflow.

There are **two Azure resource definitions**, but **three distinct runtime roles** during an episode: the HTTP container app, the draft job container, and the production job container. The last two run at different times and use the same manually triggered Job definition.

```mermaid
flowchart TD
  UI["React UI"]
  API["API CONTAINER APP<br/>FastAPI / Uvicorn<br/>HTTP requests, status and approval"]
  ARM["Azure Resource Manager<br/>Start the same Job definition with a mode"]
  DRAFT["DRAFT JOB CONTAINER · Execution D1<br/>Separate Python process and event loop<br/>Planner → Research Agent → Scriptwriter → Fact-checker"]
  PROD["PRODUCTION JOB CONTAINER · Execution P1<br/>Fresh Python process and event loop<br/>Storyboard → TTS / Images / Animation → FFmpeg → MP4"]
  MCP["External Visvarupa MCP server<br/>Knowledge graph retrieval"]
  STORAGE[("Azure Blob + Table Storage<br/>Draft artifacts · approval · final assets")]

  UI <-->|"HTTP requests and responses"| API
  API -->|"Start execution"| ARM
  ARM -->|"mode=draft: Generate"| DRAFT
  ARM -->|"mode=produce: Approve"| PROD
  DRAFT <-->|"Python MCP client: read-only tool calls"| MCP
  DRAFT -->|"Write script, evidence, awaiting_approval; EXIT"| STORAGE
  STORAGE -->|"Load APPROVED script only"| PROD
  PROD -->|"Write final MP4, complete; EXIT"| STORAGE
  API <-->|"Read status and artifacts; record approval"| STORAGE

  classDef api fill:#e8f1ff,stroke:#5277af,color:#16375e
  classDef draft fill:#e6f4ed,stroke:#5e9a7b,color:#21553c
  classDef prod fill:#eee9fa,stroke:#8e73ad,color:#49346b
  class UI,API,ARM api
  class DRAFT,MCP draft
  class PROD prod
```

**Only the draft job execution initializes the MCP client and calls Visvarupa.** It also calls the managed GPT endpoint for planning, research, scriptwriting and review. The production container receives the approved script from Blob Storage; its GPT calls are for storyboard/packaging, its other calls are Azure Speech/FLUX/optional MiniMax, and it launches FFmpeg as a child process inside its own container. It does not perform research or call Visvarupa again. The API container makes none of those model/MCP calls.

This drawing shows runtime roles, **not three simultaneously running app services**. D1 exits before the owner reviews. P1 is launched only after approval. There is no network connection between D1 and P1; durable storage provides the handoff. The Azure job definition and Docker image are shared, not the running process or memory.

*One Uvicorn worker* is a good starting point for the API; not one per CPU core. Azure Job parallelism=1 and replica completion count=1 are separate settings, unrelated to the API's Uvicorn worker count. Initially app 0.5–1 vCPU/1–2 GiB; job 2 vCPU/4 GiB, subject to fitting the selected plan and actual profiling. This is a starting hypothesis, not a guarantee of rendering time.

## 2. What are the two modes?

They are a command/environment parameter to **our Python program**, not an Azure Container Apps setting. Both start executions of the same manually triggered Azure Job definition. A mode is mutually exclusive for one execution.

| Mode | Input | Work | Last durable state | Why exit? |
|---|---|---|---|---|
| draft | episode ID, requested revision, input question | Catalog context, research plan, MCP research, evidence, narration, review/refine | awaiting_approval (or needs_review/failed) | No job compute waiting for user |
| produce | episode ID, approved revision/hash, run ID | Storyboard, audio/images/optional clips, timeline, render, packaging | complete (or failed) | All artifacts are in durable storage |

Example command in the job replica, not in FastAPI:

```bash
python -m backend.job --episode-id EP-001 --mode draft --revision 1 --run-id RUN-D1
python -m backend.job --episode-id EP-001 --mode produce --revision 1 --run-id RUN-P1
```

Each line represents a separate Azure job execution, with a fresh Python interpreter and isolated local temp files. Draft stops before production. The second invocation retrieves the exact approved script from Blob; it does not inherit process memory from the first.

One Docker image can contain API and job code. API entrypoint: `uvicorn backend.api.main:app --host 0.0.0.0 --port 8000 --workers 1`. Job entrypoint: `python -m backend.job`. Azure job's execution template includes command and approved input arguments. Read/deep-copy existing template and override only allowed per-run values; preserve required image, resources and secret refs. Never modify the global default environment variables between requests.

## 3. What happens when the user clicks Generate?

### 3.1 Entire episode lifecycle — two separate background containers

This is the high-level flow. The blue API control path launches each job and returns 202; the draft and production containers are distinct temporary environments. The next two sequence diagrams show detailed storage and HTTP interactions.

```mermaid
flowchart TD
  G["React: click Generate"]
  A["FastAPI: store episode E1 and draft run D1<br/>Call Azure Job Start with mode=draft"]
  A1["React receives HTTP 202 (E1, D1)<br/>Request finished; poll GET status"]
  D["DRAFT JOB CONTAINER D1<br/>Topic planner → Research Agent with Visvarupa MCP<br/>Evidence → Scriptwriter → Fact-checker"]
  B1[("Blob: script + evidence<br/>Table: awaiting_approval")]
  E1["D1 exits"]
  H["React reads saved script and evidence<br/>Human approves current revision"]
  AP["FastAPI: record approval, reserve run P1<br/>Call same Azure Job Start with mode=produce"]
  A2["React receives HTTP 202 (E1, P1)<br/>Request finished; poll GET status"]
  P["PRODUCTION JOB CONTAINER P1<br/>Load approved script → Storyboard<br/>TTS + visuals → Timeline → FFmpeg"]
  B2[("Blob: final MP4, thumbnail, captions, credits<br/>Table: complete")]
  E2["P1 exits"]
  V["React reads completed bundle<br/>Preview and download"]

  G --> A
  A -->|"Start accepted"| A1
  A -->|"Azure starts independently"| D
  D --> B1 --> E1
  E1 --> H
  A1 -->|"Status becomes awaiting_approval"| H
  H --> AP
  AP -->|"Start accepted"| A2
  AP -->|"Azure starts fresh container"| P
  P --> B2 --> E2
  E2 --> V
  A2 -->|"Status becomes complete"| V

  classDef api fill:#e8f1ff,stroke:#5277af,color:#16375e
  classDef work fill:#e6f4ed,stroke:#5e9a7b,color:#21553c
  classDef prod fill:#eee9fa,stroke:#8e73ad,color:#49346b
  classDef gate fill:#fff2d9,stroke:#c3994b,color:#73541a
  class G,A,A1,AP,A2,V api
  class D,B1,E1 work
  class P,B2,E2 prod
  class H gate
```

Each launch has two independent outcomes: Azure starts a new container, and FastAPI returns a launch acknowledgment to the browser. Azure may start the execution before or after the API has returned HTTP 202; the HTTP handler does not wait for research or video generation.

Throughout both jobs, every stage saves artifacts/checkpoints in Blob/Table. The browser only polls FastAPI, which reads durable state. If the user asks for changes rather than approving, create a new draft revision/run for E1; do not launch production. Job failures and retry rules are in sections 6–7 and the storage specification.

### 3.2 Exact request/response sequence — click Generate, research and script review

This expands steps 1–6 to show precisely who calls whom. D1 is a specific execution of the registered Azure Job definition. The API and D1 have separate processes and event loops.

```mermaid
sequenceDiagram
  autonumber
  actor User
  participant UI as React browser
  participant API as FastAPI / Container App
  participant T as Table Storage
  participant ARM as Azure control plane
  participant D as Job D1 / draft
  participant B as Blob Storage

  User->>UI: Click Generate
  UI->>API: POST /api/episodes (question)
  activate API
  API->>T: Create episode E1 + reserve draft run D1
  T-->>API: Persisted
  API->>ARM: Start job (E1, revision 1, D1, mode=draft)
  Note over API,ARM: API awaits launch acceptance only

  par Browser/API path
    ARM-->>API: Accepted + execution or operation reference
    API->>T: Record launch receipt (do not overwrite newer state)
    T-->>API: Saved
    API-->>UI: HTTP 202 · E1, D1, status URL
    deactivate API
    Note over UI,API: Request finished; API is free for other requests
    loop Poll while status is active
      UI->>API: GET /api/episodes/E1
      API->>T: Read episode state
      T-->>API: Status + stage + artifact refs
      API-->>UI: State snapshot
    end
  and Independent background execution
    ARM->>D: Launch fresh container, run Python entrypoint
    activate D
    D->>T: Atomically claim D1 and load episode config
    D->>D: Planner + research agent (GPT + MCP calls)
    D->>B: Save plan, MCP receipts and verified evidence
    D->>T: Progress = scripting
    D->>D: Scriptwriter + fact-check (bounded revisions)
    D->>B: Save reviewed script, review and manifest
    D->>T: Set awaiting_approval (exact revision/hash)
    D-->>ARM: Process exits successfully
    deactivate D
  end

  UI->>API: GET current reviewed script + evidence
  API->>B: Read authorized revision artifacts
  B-->>API: Saved script, evidence, review
  API-->>UI: Display review page
  Note over User,B: HUMAN REVIEW · D1 has exited; no draft job is kept running
```

While the API awaits the short ARM HTTP request, its async event loop can serve other requests. When it returns 202, subsequent requests are ordinary short status reads. **No video/script work is running on the API event loop, in a FastAPI BackgroundTasks callback, or in a persistent API worker thread.** Azure has launched a separate background job.

### 3.3 Exact request/response sequence — approve, produce and download

Expand steps 7–11. D1 is already terminated; P1 is an entirely new job execution of the same definition and image.

```mermaid
sequenceDiagram
  autonumber
  actor User
  participant UI as React browser
  participant API as FastAPI / Container App
  participant T as Table Storage
  participant ARM as Azure control plane
  participant P as Job P1 / produce
  participant B as Blob Storage

  User->>UI: Approve reviewed script revision 1
  UI->>API: POST /api/episodes/E1/approve (revision, hash, budget)
  activate API
  API->>T: Validate state/hash and reserve P1 via ETag
  T-->>API: Approved once; P1 reserved
  API->>ARM: Start same job definition (E1, rev 1, P1, mode=produce)

  par Browser/API path
    ARM-->>API: Accepted + execution or operation reference
    API->>T: Record launch receipt
    API-->>UI: HTTP 202 · E1, P1, status URL
    deactivate API
    loop Poll while production active
      UI->>API: GET /api/episodes/E1
      API->>T: Read stage + scene progress
      T-->>API: Snapshot
      API-->>UI: Display progress
    end
  and Fresh background production execution
    ARM->>P: Launch new container and Python process
    activate P
    P->>T: Claim P1; verify exact approved revision/hash
    P->>B: Read immutable approved script and evidence
    B-->>P: Approved inputs
    P->>P: Storyboard planner
    P->>B: Save scene blueprint
    par Independent voice requests
      P->>P: Azure Speech TTS + measure audio timing
    and Independent visual requests
      P->>P: FLUX stills + optional selected MiniMax clips
    end
    P->>B: Save WAV, word timing, images, clips, provider metadata
    P->>T: Progress = rendering
    P->>P: Build timeline from real audio; FFmpeg renders MP4
    P->>P: Generate thumbnail, metadata; verify package
    P->>B: Upload final MP4, captions, thumbnail, description, sources, manifest
    P->>T: Set complete (verified final artifact refs)
    P-->>ARM: Exit process
    deactivate P
  end

  UI->>API: GET final bundle / authorized MP4
  API->>B: Authorize and serve artifact or scoped download
  B-->>API: Artifact reference / stream
  API-->>UI: Preview and download
  User->>UI: Review final video before manual upload
```

### 3.4 What the UI receives versus what Azure executes

| Moment | Our API returns | Azure / job state | What is durable? |
|---|---|---|---|
| Generate accepted | 202: E1, D1, starting_draft | Azure starts D1 | Episode, run reservation |
| UI polls while D1 runs | 200: researching / scripting / reviewing | D1 performs research + script checks | Intermediate receipts, evidence, progress |
| Script ready | 200: awaiting_approval | D1 exits | Reviewed script, evidence, revision hash |
| Approval accepted | 202: E1, P1, starting_production | Azure starts P1 (new process) | Approval, same episode and revision, new run |
| UI polls while P1 runs | 200: producing / rendering / verifying | P1 creates media | Scene assets, provider receipts and render checkpoints |
| Video ready | 200: complete | P1 exits | Final verified bundle |
| User previews/downloads | Authorized file response/link | No job required | Final output from Blob |

Example response to Generate (our HTTP API, not ARM's response):

```json
{
  "episode_id": "E1",
  "run_id": "D1",
  "revision": 1,
  "status": "starting_draft",
  "status_url": "/api/episodes/E1"
}
```

The episode ID E1 stays the same for both modes. D1 and P1 are distinct *application run IDs*. Azure's execution identifier is a third ID allocated by the platform, and may not be known at once. Azure may return 200 execution metadata or 202 operation/location headers; the JobStarter adapter handles the configured API version. Persist the safe start receipt without waiting for full completion. If acceptance is ambiguous, record start_unknown and reconcile (no blind duplicate paid run).

If draft validation fails, stop at needs_review / failed and do not launch production. If media fails, preserve completed checkpoints and show a recoverable failure. Duplicate approval is rejected by conditional Table update and run claim. No queue or persistent polling worker is needed in V1, and no compute is kept alive solely to wait for the user.

## 4. Where are the workers and event loops?

A process is an independent Python interpreter and memory space. Main thread runs its loop; worker threads are additional execution threads within a process. An event loop schedules coroutines and resumes them when external I/O becomes ready. It is not a thread pool.

| Location | What runs where |
|---|---|
| API main thread / async loop | HTTP handlers, await Table/Blob async SDK, await ARM HTTP, auth and short validations |
| API threads | Only blocking dependencies (if async SDK not available); bounded. Not episode workers. |
| Job main thread / async loop | Pipeline orchestration, LLM calls, MCP requests, async provider polling, async storage, bounded parallel scene tasks |
| Job threads | Blocking speech SDK call, synchronous file I/O or SDK calls only when required |
| FFmpeg processes | Actual CPU-intensive native video encoding; launched by Python as child processes, with their own native threads |
| Managed endpoints | LLM/image/video/speech inference executes on Azure/provider compute, not our API or job CPU |
| Visvarupa server | Executes graph retrieval remotely, not our process |

The Azure Jobs platform itself is our **background worker infrastructure**. We do not need Celery, Redis, a queue consumer, FastAPI BackgroundTasks, multiprocessing pool or a persistent Python thread to hold the execution in the API. A FastAPI BackgroundTasks callback can disappear if that replica restarts; our long-running work must survive API restarts.

### 4.1 Async functions versus threads

```python
# API: no expensive work inline
async def create_episode(request):
    episode = await table.reserve_new_episode(request)
    # Azure HTTP submission only, not the video itself:
    start = await job_starter.start(episode.id, "draft", episode.run_id)
    await table.record_start_result(episode.id, start)
    return {"episode_id": episode.id, "status": "starting"}
```

All functions in this snippet need truly non-blocking clients, or explicit offload. A synchronous helper called inside `async def` does NOT automatically run in FastAPI's threadpool. Use async Azure SDKs or bounded `asyncio.to_thread(sync_function, ...)`. A regular `def` FastAPI route is offloaded by framework, but prefer an async route with explicit I/O behavior.

```python
# Job: one event loop, structured concurrency
async def job_main(run):
    if run.mode == "draft":
        await draft_workflow(run)
    elif run.mode == "produce":
        await produce_workflow(run)


# In job entrypoint
asyncio.run(job_main(run))
```

- Remote HTTP APIs: `await httpx.AsyncClient.post(...)`/SDK equivalent; no thread needed just to wait.
- Async sleep while polling: `await asyncio.sleep(delay)`, not `time.sleep`.
- Speech SDK if its `.get()` is blocking: `await asyncio.to_thread(synthesize_scene_sync, scene)` with a semaphore. Callback words may arrive on SDK-managed threads; collect safely before returning.
- CPU-heavy FFmpeg: launch `asyncio.create_subprocess_exec(*args)`; await completion and drain stderr/stdout (use communicate or stream appropriately). Child process does encoding independent of GIL. Do not run `subprocess.run` in the event loop. Limit native FFmpeg threads to job CPU allocation.
- Python-only CPU-heavy processing can use a separate process if profiling justifies it. Small JSON validation and planning logic stays on main thread. Threads don't generally parallelize CPU-heavy Python under the normal GIL; don't confuse concurrency with parallelism.

### 4.2 Example event-loop timeline

At t=0 job starts two independent operations: voiceover scene 1 and FLUX image scene 1. The image request is awaiting network, so the event loop schedules the voiceover request or another image. Both remote models may compute in parallel, while our Python main thread executes one coroutine slice at a time. When either finishes, the loop resumes that task; we store results. FFmpeg is a separate OS process and can encode while the event loop remains free to update progress. The API process remains independent throughout.

## 5. Pipeline dependencies and safe parallelism

Draft is mostly sequential: planner -> agent retrieval loop -> evidence -> script -> review. Some independent read-only MCP queries can run concurrently after their dependencies resolve. Do not parallelize dependent tool calls; if get_entity_network needs a search result, await search.

Production can overlap independent I/O tasks:
- Storyboard depends on approved script.
- Per scene, TTS and still image can run concurrently (visual selection doesn't need exact duration initially).
- Optional video depends on completed still and usable image access URL; limit video budget. Prefer measuring narration first to choose useful clip duration within provider limits.
- Scene rendering depends on measured audio + chosen visual; start sequential FFmpeg in MVP.
- Packaging text/thumbnail can run concurrently with rendering if budget permits.
- Final concatenation needs all scene outputs. Complete state only after all final bundle files verified.

Start with conservative concurrency: at most 2 simultaneous TTS requests, 2 images, 1 optional video request, and 1 FFmpeg render. Global caps are config, not magic values. Use semaphores/TaskGroup/gather or sequential execution where easiest. Avoid unbounded `gather` across 50 assets. A semaphore limits active calls, not requests per minute; if provider rate limit matters, add pacing and bounded backoff for safe operations. Handle cancellation without losing completed checkpoints.

No job-level in-memory shared state should be required for correctness. Every completed step persists to Blob/Table.

## 6. Local development versus cloud

Local/demo implementation may use a direct child process launched by a LocalJobStarter, with a persisted run ID and local file-backed storage. It must return the same 202 contract; don't implement production via FastAPI in-process BackgroundTasks. For Windows, use an explicit executable/argument list with absolute virtual-env Python path and safe working directory. Store process PID only for local debugging; it is not a global stable job ID. Test that closing UI doesn't stop processing. No automatic leak-prone detached processes in production. Demo can run job CLI directly for step-by-step development.

## 7. Failure and completion

- API restart during job: job keeps running; UI still polls durable state.
- Draft completion waits for script approval **in storage only**; no running replica.
- Produce execution fails: mark run failed/unknown; preserve artifacts, diagnose and perform explicit safe retry.
- Job exits unexpectedly before updating state: UI/API reconciliation uses durable state + Azure execution status. Never display complete until bundle manifest validated.
- Duplicate approval: ETag conditional transition and run claim prevent double production. Don't trust parallelism=1 to stop multiple executions being launched.
- Default job timeout and resource allocation are configurable. Set replica retry limit conservatively (e.g. 0 initially) so paid steps don't rerun unexpectedly. Retries at the application step only from validated checkpoint.
- Initial monitoring: API response latency (not video latency), per-stage durations, provider wait vs active CPU, job wall time, peak memory, actual CPU use, number of requests and costs.

**Acceptance tests:** while a job is artificially delayed for 30s, GET /health and GET /episode stay responsive, POST returns 202 quickly, one draft run exits at approval, second enters only on approval, stopping/restarting API does not erase progress, repeated approval cannot create two paid runs. Measure instead of assuming.

## Official references

- [Azure Container Apps Jobs](https://learn.microsoft.com/en-us/azure/container-apps/jobs)
- [Jobs Start REST API, including execution overrides](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/jobs/start?view=rest-resource-manager-containerapps-2026-07-01)
- [Job execution status API](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/job-execution/job-execution?view=rest-resource-manager-containerapps-2026-07-01)
- [FastAPI async and threads](https://fastapi.tiangolo.com/async/)
- [FastAPI heavy background work caveat](https://fastapi.tiangolo.com/tutorial/background-tasks/)
- [Python asyncio tasks and to_thread](https://docs.python.org/3/library/asyncio-task.html)
- [Python asyncio subprocesses](https://docs.python.org/3/library/asyncio-subprocess.html)
