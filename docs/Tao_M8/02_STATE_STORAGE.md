# 02 — Durable state, storage and handoffs

## Why two storage services?
Use one Tao-owned Azure Storage account, private block blobs in container `episodes`, and table `Episodes`. Blob holds binary media and structured JSON files. Table holds small state pointers, an optimistic concurrency token and execution reservations. Both outlive API restarts and Job termination. Avoid shared volume, SQL, Redis or storing MP4 in Table. Keep the user able to inspect all stages.

## Identity and immutable keys
- episode_id: API-generated canonical UUID, constant from initial question to final video. To make idempotent create atomic in Azure Table, derive UUIDv5 from a fixed Tao namespace, owner identity, and client idempotency key (never from the question). The ID is not a security credential; always authorize by owner.
- revision: positive monotonically increasing integer, incremented for edited/re-generated script or changed published input; never generated independently by M2/M3.
- run_id: unique application execution UUID, draft and produce differ; recovery either resumes a known attempt or explicitly reserves a new attempt for the same revision.
- Azure execution reference: infrastructure ID, **not** episode/run identity.
- stage_id M0..M7; stage_attempt positive integer. Every artifact names episode/revision/stage/attempt and has content_type, byte length, SHA-256 and schema version. Preserve existing stage artifact names and validated path patterns, not a second storage layout containing redundant copied data.

Canonical prefix `{episode_id}/revisions/{revision:04d}/` (existing `revision_key`). Existing paths are e.g. `research_plan.json`, receipts, `attempts/research-01`, stage folders. New production run uses immutable stage manifests; if stage output needs replacement, put in new attempt namespace. Keep exact existing JSON payload contracts until a tested migration.

```json
{
  "schema_version": 1,
  "episode_id": "canonical UUID",
  "revision": 1,
  "run_id": "application UUID",
  "stage_id": "M5",
  "attempt": 1,
  "input_manifests": [{"stage": "M4", "key": "canonical key", "sha256": "..."}],
  "artifacts": [{"kind": "narration_master", "key": "canonical key", "sha256": "...", "size": 123, "content_type": "audio/wav"}],
  "status": "ready",
  "warnings": [],
  "started_at": "UTC",
  "completed_at": "UTC"
}
```
Illustrative new envelope; stage schema stays unchanged. Validate artifact IDs, SHA256, length and input hashes at load; stage inputs are pinned manifest refs, not newest blob or title. All stage events reference the actual manifest.

## Write-before-read contract
1. Job verifies reservation/owner; reads predecessor manifest and hashes before any billed call.
2. Run stage using current job's isolated temp directory / provider adapters.
3. Save JSON, WAV/PNG/MP4 and diagnostics as create-only blobs. Repeat identical content is idempotent; conflicting bytes are rejected. For large files use streaming upload/download from pathlib, not full bytes in API.
4. Validate required artifact presence, hashes, stage schema, provenance and timings. Upload immutable stage manifest last.
5. Update episode/run via conditional Table transaction where possible, publishing new pointer and progress only after validated manifest is durably written.
6. Next stage reads that committed pointer. An orphan blob after crash isn't completion; verify and reconcile, never auto-promote unverified data.

## Table schema and ownership
PartitionKey = episode UUID. RowKey = episode, rev#0001, run#uuid, stage#0001#M5#0001, event#uuid#0000000042. Store owner object/tenant IDs; question/title/config hash; status; current and approved revision; exact approved_script_sha; active_run; claim ID; stage; stage-manifest pointer; timestamps, heartbeat, safe error, usage summary. Keep raw trace JSON in Blob; Table event row can contain safe metadata and artifact refs. Stage-specific progress counters only when real totals are known. Use event cursor ordered by a per-run sequence (single writer); if competing writes, use compare-and-set and monotonic sequence. Store ETag as service opaque token; local provider uses process-safe CAS/transaction with equivalent semantics.

- atomic reservation before starting Azure Job; idempotency key scoped to caller and exact request hash. Deterministic UUIDv5 places a repeated create in the same episode partition, so a create-only insertion and input hash comparison are atomic without a cross-partition index transaction. Same hash returns existing episode and **should_start=false**; different request on reused key conflicts. Only the first reservation authorizes start. If the API crashes before/around ARM handoff, reconcile that reservation instead of blindly starting the same execution.
- atomic job claim before model/paid work; only the winning execution owns checkpoints for the active run ID and revision; stale worker cannot publish output or spend again.
- do not hold transaction during inference. Recheck ownership before each costly call or checkpoint. Record heartbeat; do not automatically steal a stale claim.
- ambiguous ARM timeout = start_unknown; reconcile execution reference/claim before another start. Job retries initially zero; only safe or explicitly authorized retry of verified checkpoint. API returns 202 when durable acceptance/start reservation and accurate launch status exist; failure is visible, not fabricated success.

## Status lifecycle
```mermaid
stateDiagram-v2
 [*] --> draft_requested
 draft_requested --> starting_draft
 starting_draft --> researching
 researching --> scripting
 scripting --> reviewing
 reviewing --> awaiting_approval
 reviewing --> needs_review
 awaiting_approval --> production_requested: approved exact script hash
 awaiting_approval --> draft_requested: new revision
 production_requested --> starting_production
 starting_production --> producing
 producing --> rendering
 rendering --> verifying
 verifying --> complete
 starting_draft --> start_unknown
 starting_production --> start_unknown
 start_unknown --> researching: confirmed draft claim
 start_unknown --> producing: confirmed production claim
 start_unknown --> failed: confirmed failure
 researching --> failed
 scripting --> failed
 producing --> failed
 rendering --> failed
 verifying --> failed
```
Existing backend/core/state.py is the base source, extend only when justified and tested (e.g. recovery). Stage progress is separate from episode status. A healthy private preview can still be publication-blocked; expose validation warnings in M7.

## Approval gate
Show exact review candidate script from committed M3 manifest and hash. POST approve includes revision, candidate script hash, frozen generation options/cost authorization. Server confirms owner, current status, exact validated M3 artifact and evidence references. Atomic compare-and-set approves once, persists immutable approval record, reserves produce run. No approval by guessed UI flag; no subsequent editor modification of narration. Wrong revision/hash returns 409 and current status. Changing approved narration creates new revision and reapproval. Job 2 checks the approval hash and input manifest again before M4, M5, M6, M7.

## Storage adapters
Use existing ArtifactStore Protocol get/put/exists, LocalArtifactStore for dev. Add AzureBlobArtifactStore with create-only semantics, scoped authorization, streaming paths. Add StateStore protocol for reserve/create/claim/transition/approve/publish/read/list/events. Local implementation should use robust process-safe atomic writes/transactions, not asyncio.Lock alone; Azure Table transactional batches for rows in same partition and ETags. Run both adapters against common interface tests. Do not expose Azure keys to browser. Table and Blob are not one atomic transaction; commit pointer last, recover from orphan blobs.
