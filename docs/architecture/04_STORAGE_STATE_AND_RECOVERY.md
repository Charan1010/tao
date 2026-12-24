# 04 — Storage architecture, durable state and recovery

## 1. What are we storing, and where?

Use **one Azure Storage account** with two data services and a small amount of container-local scratch. Separate storage account from Container Apps Environment. Blob and Table can be accessed independently through SDKs; they are not tables inside the container filesystem.

| Storage | Stores | Why |
|---|---|---|
| Azure Table Storage (`Episodes`) | Small episode/run/revision state, status, timestamps, IDs, checkpoint references, usage counters | Efficient point reads and conditional updates. Survives restart. |
| Azure Blob Storage (private `episodes` container) | Research JSON, plan, evidence, script, storyboard, WAV/PNG/MP4, timeline, final package | Durable file/object storage; supports large artifacts and download |
| Azure Blob Storage (private `channel-assets` container, optional) | Channel visual guidelines, reusable licensed music/branding assets | Reuse assets across episodes; rights information with originals |
| Job container ephemeral disk | Downloaded input assets and temp render files for current execution | FFmpeg uses local file paths, faster straightforward rendering. Not durable. |
| Local filesystem (dev only) | Equivalent metadata, artifacts and temp directories | Test on Windows before deployment; not a production database |

No Azure Storage Queue, Azure SQL, Cosmos DB, vector DB or graph database. Visvarupa is the external knowledge layer. Do not create an ingestion pipeline or mirror its complete graph. We only persist episode-specific retrieved receipts for traceability.

```mermaid
flowchart LR
  UI["React browser"]
  API["FastAPI"]
  JOB["Container Apps Job"]
  TB[("Azure Table<br/>state and checkpoints")]
  BL[("Private Blob<br/>research + media artifacts")]
  TMP[("Job scratch<br/>temporary files")]
  UI <-->|"status + authorized download"| API
  API <--> TB
  API <--> BL
  JOB <--> TB
  JOB <--> BL
  JOB <--> TMP
```

Status and contents are separate. Table answers "what has happened / which revision is current?" Blob answers "what exact script, source or video file was produced?".

## 2. Lifecycle: what gets stored before, during and after

### 2.1 Before episode creation

A small channel config holds language, audience, selected Indian-philosophy scope, art style, target duration, voice, max scene/clip budget, allowed models and optional licensed assets. Store the config in version-controlled defaults and/or private Blob; record its version/hash per run. Model/API secrets in Key Vault/Container App secrets/managed identity, never in Table or Blob manifests. Episode history lives in Table; planner receives compact recent titles/themes only.

### 2.2 Once user requests episode — before draft runs

FastAPI creates an episode ID and revision=1, stores question, mode settings, channel config version, budget and initial state `draft_requested`. It allocates a unique `run_id` (not Azure execution ID) and conditionally reserves start. It stores the ARM accepted operation/execution metadata as available. Do not store the raw bearer token or signed access URLs in metadata.

### 2.3 During draft execution

| Step | Blob artifacts | Table checkpoint |
|---|---|---|
| Catalog context | catalog_snapshot.json, tool_schemas.json | planning / context ready |
| Topic planner | research_plan.json | plan ready |
| MCP research | receipts/R01.json, R02.json, …; mcp_receipts_index.json | researching, call count, last safe receipt |
| Evidence extraction | evidence.json | evidence verified / references |
| Scriptwriter | script.json or attempt artifacts | scripting, revision/attempt |
| Fact-check/refine | review.json, bounded repair attempts | reviewing/pass/fail |
| Successful draft | approved-candidate manifest and hash of reviewed script/evidence | awaiting_approval |
| Too little evidence/failure | notes and completed receipts | needs_review/failed; no media calls |

Each step only marks completion after its required artifacts are uploaded and verified. A draft ends at `awaiting_approval`. API/React can display these artifacts while no job exists.

### 2.4 Human approval (between the two executions)

- Approve a specific revision/hash and record user identity + timestamp.
- Persist immutable approved_script.json or immutable pointer to exact reviewed script with hash.
- Bind production run to approved evidence and config hashes. Do not let scriptwriter modify it later.
- Store approved scene/animation budget and run reservation.
- Start fresh job execution in `produce` mode.

If edited/re-generated, new revision with new artifacts. Old revision remains auditable; approval does not carry across revisions. A user-approved script is not automatically approval to publish the video.

### 2.5 During production execution

| Step | Blob artifacts | Table checkpoint |
|---|---|---|
| Storyboard | storyboard.json | storyboard ready |
| TTS | scenes/scene01/narration.wav, words.json, speech_meta.json | scene01 audio complete, duration |
| FLUX | scenes/scene01/illustration.png, image_meta.json | image complete; request status |
| Optional MiniMax | video_request.json, animation.mp4, video_meta.json | submitted/polling/downloaded; provider ID |
| Timing | timeline.json, captions.srt data, narration_master.wav if retained | timeline validated |
| Per-scene render | segment.mp4 (optional checkpoint) / render metadata | rendering, scene progress |
| Packaging | thumbnail.png, description.txt, sources.json, package.json | packaging |
| Final encode | final.mp4, captions.srt, render_report.json, bundle_manifest.json | verifying → complete |

All long-running work persists; UI reads Table not job memory to show progress. Temporary scratch copies of these assets are not a source of truth. The job can download missing local bytes from Blob on re-entry.

### 2.6 After production

- Table: episode complete, total measured duration, approved revision, final artifact manifest reference, thumbnails/download paths, timestamp, usage summary and overall stage.
- Blob: final MP4, thumbnail, metadata, sources, caption file, script, evidence and reproducibility manifest; retain originals and provider metadata initially.
- Job container: exits; temp working files removed. Do not count on them being available after exit.
- Human downloads/preview; upload manually.

Retention policy: keep source evidence, approved script, manifests and final package long-term (until explicit user deletion). Raw intermediate assets can be placed under a configurable retention/lifecycle policy after checking whether they are needed for future edits; don't purge automatically in v1. Logs and costs follow configured retention. Don't retain signed URLs or keys.

## 3. Suggested object paths (one canonical naming scheme)

Use episode ID and immutable revision; separate specific step attempts when output is not approved. The examples below are relative to private blob container `episodes`. Use a single consistent layout across code, APIs and documents.

```text
{episode_id}/
  revisions/
    0001/
      input.json
      catalog_snapshot.json
      tool_schemas.json
      research_plan.json
      receipts/
        R01.json
        R02.json
      mcp_receipts_index.json
      evidence.json
      attempts/
        script-01.json
        review-01.json
      script.json
      review.json
      draft_manifest.json
      approved_script.json
      approval.json
      storyboard.json
      scenes/
        scene01/
          narration.wav
          words.json
          speech_meta.json
          illustration.png
          image_meta.json
          video_request.json   # only if submitted
          animation.mp4       # only if generated
          video_meta.json
          segment.mp4         # optional checkpoint
          scene_manifest.json
        scene02/
          ...
      timeline.json
      narration_master.wav   # optional durable render input
      captions.srt
      final.mp4
      thumbnail.png
      description.txt
      sources.json
      render_report.json
      usage.json
      bundle_manifest.json
    0002/
      ...
```

Blob has object names, not true filesystem directories; SDK uses these as prefixes. All path components validated. Do not concatenate arbitrary user/model file paths; use stable generated IDs and known artifact kinds.

## 4. Table schema: episode metadata, runs and artifacts

Start with Table `Episodes` and entities within an episode partition, e.g. PartitionKey = episode ID; RowKey = "episode", "run#RUN-D1", "rev#0001", "scene#0001#scene01". For small single-user use, query only rows of kind=episode to list history (bounded); point reads use known partition and row keys. If history grows, add efficient listing index later; no new DB for MVP. Use native entity properties for state/timestamps/IDs, small JSON for compact metadata only; never put videos or full transcripts into Table.

### Example episode entity (illustrative)
```json
{
  "PartitionKey": "EP-001",
  "RowKey": "episode",
  "kind": "episode",
  "question": "How to act without attachment to results?",
  "title": "Act without being controlled by the outcome",
  "current_revision": 1,
  "approved_revision": 1,
  "approved_script_hash": "<sha256>",
  "status": "producing",
  "stage": "image_generation",
  "active_run_id": "RUN-P1",
  "created_at": "<UTC timestamp>",
  "updated_at": "<UTC timestamp>",
  "artifact_manifest": "EP-001/revisions/0001/draft_manifest.json",
  "completed_scenes": 1,
  "total_scenes": 8,
  "error_summary": null
}
```

Table includes service-managed ETag/Timestamp. ETag is opaque concurrency token, not a version number chosen by our app.

### Run entity
```json
{
  "PartitionKey":"EP-001",
  "RowKey":"run#RUN-P1",
  "mode":"produce",
  "revision":1,
  "trigger_status":"accepted",
  "azure_execution_ref":"<resource ID if known>",
  "arm_operation_ref":"<safe operation reference if needed>",
  "worker_instance_id":"<unique execution trace ID>",
  "state":"running",
  "last_stage":"image_generation",
  "started_at":"<UTC>",
  "updated_at":"<UTC>",
  "heartbeat_at":"<UTC>",
  "last_error":null
}
```

Each paid scene asset uses compact stage/attempt record: scene ID, provider/model deployment, approved input hash, request ID, timestamp, result artifact pointer, actual dimensions/duration, cost units, status. Scene manifest contains precise inputs/outputs and hashes. A completed asset isn't regenerated unless input hash changed or user explicitly requests regeneration.

## 5. Status machine, ownership and atomicity

```mermaid
stateDiagram-v2
  [*] --> draft_requested
  draft_requested --> starting_draft
  starting_draft --> researching
  starting_draft --> start_unknown: ambiguous ARM result
  researching --> scripting
  scripting --> reviewing
  reviewing --> researching: insufficient evidence
  reviewing --> scripting: revise
  reviewing --> awaiting_approval: validated/pass
  reviewing --> needs_review: limit reached
  awaiting_approval --> production_requested: current revision approved
  awaiting_approval --> draft_requested: regenerate new revision
  production_requested --> starting_production
  starting_production --> producing
  starting_production --> start_unknown: ambiguous ARM result
  producing --> rendering
  rendering --> verifying
  verifying --> complete: final bundle manifest valid
  researching --> failed
  producing --> failed
  rendering --> failed
  start_unknown --> failed: confirmed no run or failure
  start_unknown --> researching: reconciled draft
  start_unknown --> producing: reconciled production
```

Status labels are the public state contract; stage is the detailed current work. UI displays both. A run owns writes only while active run ID/revision matches. Verify ownership before checkpoint and paid calls. Azure may run multiple executions even with job replica parallelism=1; atomic claim prevents duplicate paid work.

### Concrete idempotency scenario

User clicks Approve twice:
1. Both requests read current status awaiting_approval and ETag = E1.
2. First writes production_requested + RUN-P1 with If-Match E1; succeeds.
3. Second attempts same conditional update E1; storage rejects it (412 precondition conflict); API returns current run or 409.
4. Only the winner is permitted to start job. Worker claims same RUN-P1 atomically before making any model call.
5. If ARM start times out, do NOT create RUN-P2 blindly; record unknown and reconcile Azure executions/claim records.

An ETag conditional write is needed at launch and job claim. For a transition involving episode and run entities in same partition, use Azure Table transactional batch when practical; otherwise implement recoverable reservation protocol. Use the same approach with file locking/atomic rename or local transaction in dev; thread lock alone does not coordinate two separate OS processes.

### No distributed transaction between Blob and Table

Saving file and updating state are separate services. Pattern:
1. Upload content at immutable deterministic path; use conditional create or verify hash on conflict.
2. Verify artifact length/hash/content as required.
3. Publish small manifest.
4. ETag-update state pointer last.
5. On recovery, treat uploaded-but-unreferenced files as uncommitted artifacts; reconcile safely. Do not mark state ready before upload completes.

Source receipts, approved script and final bundle should be immutable per revision; write attempts into explicit attempt paths. A complete state points to final bundle manifest listing all required files plus hash/size/type. Never infer completion from existence of final.mp4 alone.

## 6. Recovery, paid-call tracking and retry semantics

- Read-only MCP, GET artifact, status polling can retry boundedly with backoff on transient failures.
- For an expensive generate-image/video call, persist an "intent" record (input hash, run ID, scene ID) before request; persist provider request ID immediately when returned. Poll/resume using stored provider ID, not another generation.
- If response times out after submitting and provider has no reliable idempotency/status mechanism, mark request `submission_unknown`. Owner may decide if repeat charge is acceptable. Do not silently retry.
- Every asset record: provider, deployment, input/version/hash, submission time, request ID, status, result path, and usage units. Resume uses completed artifact if hash matches.
- Job worker updates heartbeat occasionally; API reconciliation checks execution status if stale, rather than blindly assuming failure. Job retry limit conservative; duplicate executions must fail claim without paid work.
- Retry endpoint resumes same approved version from safe checkpoint. Regeneration creates new revision; production requires reapproval if script/evidence/config changes materially.
- Keep final user-facing errors concise; full provider diagnostic details sanitized in logs. No private tokens in logs or raw URL query strings.

## 7. Asset access, streaming and temp disk

Blob containers private. User authenticates to FastAPI/Entra; API authorizes exact episode/revision and known artifact before download. For small JSON, use SDK read; for large MP4 allow HTTP range streaming or issue narrowly scoped short-lived user-delegation SAS after authorization to support seeking. Do not load entire large video into API memory. Restrict SAS to exact object and read permission; do not expose storage account keys, list/write permission or log SAS. Similar one-object short-lived image access for optional video provider; disable animation if safe URL cannot be issued.

FFmpeg generally expects local files. Worker stages needed assets in per-run temporary directory, validates/free-space checks, creates outputs, uploads and cleans after confirmed save. Don't mount Blob as if local filesystem or rely on the job disk for handoff. Size budget covers all current source/segment/output copies; cap duration/resolution and monitor scratch use. Do not expose episode artifacts publicly by default.

## 8. Tests

- Create episode before job launch; prove state persists after API restart.
- Draft writes all artifacts and exits at approval; produce loads exact approved script from Blob, not an in-memory dict.
- ETag race: 2 approvals -> one accepted run only; duplicate worker claim rejected.
- Crash after Blob upload before state pointer -> safe reconciliation; crash after paid provider accepts -> request ID reused, no repeated spend.
- Wrong/stale revision, hash mismatch and unauthorized artifact access refused.
- Validate final bundle completeness; final MP4 missing thumbnail/captions must not mark complete unless explicitly permitted by output contract.
- Long MP4 seek/download via streaming or scoped SAS; no secrets exposed.
- Local executor uses cross-process-safe metadata writes, not merely thread locks.

References: [Azure Table design](https://learn.microsoft.com/en-us/azure/storage/storage-table-design-guide), [Table ETag conditional update](https://learn.microsoft.com/en-us/rest/api/storageservices/Update-Entity2), [Storage SAS guidance](https://learn.microsoft.com/en-us/azure/storage/common/storage-sas-overview).
