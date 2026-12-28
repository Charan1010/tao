# 03 — Orchestrate the actual M0–M7 code, not the CI wrappers

## Current baseline versus target
The milestones are real and tested independently. The job CLI still returns EXIT_NOT_IMPLEMENTED. FastAPI serves health only. Existing demo scripts generate UUID, scan directories/CI artifact ZIPs, pass numeric GitHub run IDs and write per-stage outputs. Production will run the shared agent/provider functions with preallocated application identity and typed stage inputs, not call GitHub Actions as the production orchestrator.

## Job 1: draft
- M0: API creates episode, records validated question (or explicitly selected topic mode), target and provider profile, config hash, owner, run ID. Job loads exact input, reserves claim, emits started/validated stages. M0 scaffolding already exists.
- M1: initialize existing Visvarupa client, validate pinned tools, read the live canon/catalogue. Store compatibility report and actual resource receipts, no new database.
- M2: build context index; planner creates ordered objectives; ResearchAgent runs discovery/expansion/verse retrieval with existing guards and budgets. Persist context, plan, tool receipts, evidence, transcript-safe summaries, sufficiency. Record events when actual tool calls complete; use cache-hit flag, not extra nodes for repeated results.
- M3: prepare_script_context from exact M2 evidence/receipts, Scriptwriter.write, persist review and immutable selected candidate; no fake quotations. Reuse scriptwriter validators, bounded repair. Only valid M3 review candidate transitions to awaiting_approval. Draft exits even if human approval will take days.

## Job 2: produce
Starts after approved script hash and evidence refs validated. Keep immutable source manifest across all stages.
| Stage | Inputs | Real implementation / output | Gate |
|---|---|---|---|
| M4 | exact reviewed M3 script, context, report | StoryboardPlanner -> storyboard, scene/shot plan, verse role, prompts, estimate | text, source IDs and planned coverage |
| M5 | M2 evidence + M3 script + M4 storyboard | audio director -> Andrew Dragon HD Omni, Madhur hi-IN recitation measured (natural pitch, -15% rate, 250ms half-verse pauses); actual narration, word events, recitation refs, measured shot timeline | every required span, exact spoken text, measured timeline, max 180 seconds |
| M6 | M2–M5 manifests incl exact new timings | visual_pipeline / FLUX.2 Pro, previous selected reference, bounded director/review; selected image sequence + continuity + timings | actual usable assets + provenance; warnings separate from failure |
| M7 | M5 WAV, timing and M6 selected image assets + upstream context | video_context compile, cinematic_editor creative or deterministic, Remotion render, video_qc; final video, captions, render report, manifest | verified audio sync, source cards, duration, technical readiness |
No change to already accepted voice quality. Preview scale 0.5 default in tests, explicit 1.0 production selected after budget; do not use a historic CI run ID. Store final video and review warning, no automatic publication.

## Refactor seam
Add `backend/workflows` with named draft/produce runner and StageServices using existing agent APIs, typed Inputs/Results and shared ArtifactStore/StateStore. Extract reusable pure orchestration from scripts into backend functions, keep manual CLI callers as compatibility adapters; call graph same validators. Avoid duplicating prompts or creative logic. Use fixture providers only in explicit demo config; production never falls back to sample Gita/Katha.
- `scripts/demo_research.py::run` currently creates UUID and target 75; extract core with provided episode/revision/target and ArtifactStore. Demo wrapper can allocate UUID separately.
- `scripts/demo_scriptwriter.py::run_one`, `demo_storyboard.py::run_one` currently instantiate LocalArtifactStore; extract/inject store and explicit source refs. Do not mutate old snapshot formats without compatibility tests.
- `demo_audio.py::_run_single`, `demo_visual.py::run` local artifact path materialization; introduce manifest reader/staging directory adapter and reuse underlying pipeline, not production CLI flags that scan unrelated episodes.
- `backend/agents/video_context.py::compile_episode` and demo_video.py currently validate CI run pins (numeric CLI) including legacy defaults; split source-pin validation into shared provenance representation supporting application UUIDs. Legacy CI numeric IDs remain supported for manual replay; production fail closed when no exact predecessor manifest supplied. No fabricated CI run number.
- `backend/job.py` dispatches modes with correct state store, explicit run args; verify mode matches reserved job, claim exactly once. Register stage events and final state. Use scratch staging with safe keys.

## Generalization invariants
Question is input data; not an if/else deciding a known scripture. An arbitrary valid corpus might yield zero, one, or many evidence records; source forms and long Sanskrit vary. Use exact episode and revision, evidence-linked narration, discovered loci, scene semantics; do not require specific verse count, Gita/Katha, or existing hold. Longer shloka gets measured space or a bounded runtime rejection, never cut the verse. Absence of recitable licensed text yields explicit supported non-recitation behavior/needs_review, not invented text. Some verified loci lack attributable translation; preserve locus-only status. Mixed sources allowed if planner scope and evidence support them.

## Failure budget
A real failing stage reports precise reason with safe diagnostic artifacts and leaves last committed input available. For provider ambiguous submit do not blindly regenerate. Reuse verified outputs with same input hashes. Repeat paid calls only within bounded existing policy and explicit budget. No billable media before approval or when ownership lost. Later resume capabilities must not invalidate approval, duplicate calls, or alter truth.
