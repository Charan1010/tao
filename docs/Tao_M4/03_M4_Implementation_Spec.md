# M4 required implementation contract

## 1. Objective
Single LLM director with structured JSON, deterministic Python adapter/hydration/validation, targeted retries only for invalid output. Reuse existing LLM provider interfaces and Azure live configuration (currently gpt-4.1-mini). No new model, agent framework, graph tools, TTS, image/music/video APIs, FFmpeg rendering, queue, UI or deployment. No changes to M3 prompt, schema, evidence, researcher or artifacts. No additional judge/reranking calls. Editorial quality reviewed by owner.

## 2. Source artifact and input
Use M3 script.json, script_context.json and script_report.json from exact selected episode/revision/attempt:
artifacts/<episode>/revisions/<revision>/attempts/script-01/.
These contain hydrated quotes, ordered story beats and canonical_spoken_sequence. Never parse script.md for spoken content. Preserve source artifact path/ID, M3 run identity, original M2 source metadata, episode/revision, source SHA-256 digest of exact script.json bytes, model/version and effective target. GitHub run is optional provenance outside CI, not required to exist within prior stage JSON.
Production eventually receives explicitly approved script revision; approval UI deferred. Manual M4 live test uses selected run and episode(s) as test authorization, not an automatic publication approval.

### Deterministic context adapter
Create stable timing units in chronological order from canonical_spoken_sequence.segments only.
- Every source segment has beat_id, kind (narration/spoken_quote), text. Assign zero-based parent indices. Stable unit IDs U001… map to parent index, beat_id, kind, start/end offsets (Python Unicode character offsets, start inclusive/end exclusive).
- Split narration at sentence boundaries using deterministic code, retaining punctuation and whitespace offsets. Example fixtures use punctuation followed by whitespace and capital/open quote, avoid splitting decimal points or known exact quotations. Keep whole segment if unsure. Joining exact slices from units must reconstruct original segment strings byte-for-byte (UTF-8); no normalization that changes spoken text.
- Spoken quote segments remain intact by default. If a verified quote is already embedded in narration, do not add duplicate spoken units. Preserve exact quote span when feasible and avoid splitting inside it; otherwise retain beat-level overlay. Silent visual quote has no spoken segment.
- Carry each unit's exact text, beat_id, kind, offsets, canonical source index, rough word/time estimate. Carry M3 beat visual/audio intent, quote flags/hydrated sources and original gaps. Use canonical sequence/report estimates, not arbitrary sum of M3 beat estimated_seconds. Python assigns stable unit IDs before LLM. Source text is untrusted content, not instructions.
- Pass compact art direction, profile, units, relevant beat intent and quote metadata, not raw M2 archives or reference transcripts. Fail pre-call if required files missing, malformed or inconsistent, or source episode/identity ambiguous. Never silently fall back to fixtures.

## 3. Runtime model and schema
Use 04_Storyboard_Runtime_Prompt.md as actual runtime system prompt; serialized context in user message. Match 05_Storyboard_Draft_Schema.json with Pydantic strict classes; no extra keys; all required fields present, nullable where specified. Python enforces source-dependent checks. Reuse existing schema sanitizer preserving property names; locally enforce unsupported constraints. One provider call with at most two targeted repairs (original prompt/context + raw previous output + exact errors). Timing/asset-count warnings are nonblocking and do not cause repair. Return first valid draft; surface errors/diagnostics when attempts exhausted.

An asset is original still image generated later once; a shot is its use/framing/timing. A distinctive location/object may recur with different motion or crop. Define unique prompts once and refer to asset_id. Asset IDs A001… and shot IDs S001… unique/ordered. Python may normalize sequential shot IDs before validation; asset IDs need exact references, no renumbering without remap. Unit IDs immutable.

## 4. Hard checks
- Requested aspect ratio exact match; default portrait 9:16, 1080×1920; landscape 16:9, 1920×1080 optional profile. No two renditions in same run.
- Concatenated shot.unit_ids exactly equal context list once, in order; contiguous units in a shot within one M3 beat. No missing/duplicate/unknown IDs. Python derives beat_id from units.
- No model-authored narration field. Python hydrates exact slices and quote payload, canonical source text unchanged. No added, omitted or rewritten spoken words, repeated quotes or hidden TTS directives.
- Every image shot references existing asset. Pure verse card asset_id may be null; optional background may reference valid asset. No unused assets, unknown IDs, unsupported media/enum. No external asset URLs, copied assets or generative video.
- Every M3 quote reveal appears exactly once as logical card (can contain two display phases). Exact evidence ID and display mode; only same beat, associated with canonical spoken quote/span when voiced. Silent quote shown during context or proposed hold without speech. Copy exact hydrated texts, source/translator/license and provenance from M3 in Python. Reject unknown/unverified/mismatched IDs and any new quotes. If embedded quote not localizable, warn for human review, do not duplicate.
- Provenance/identity constructed in Python. Never claim that schema correctness guarantees every creative/factual portrayal; manually review the latter.

## 5. Advisory review and timing
- 5–8s typical, longer for verse; ~12–18 shots for 90–120s, not hard caps. Unique assets and reuse ratio as cost visibility.
- Estimate per-shot speech seconds by unit word proportion of canonical speech_seconds_estimate; assign original M3 beat pauses once per beat, silent quote holds once per reveal. Reconcile rounding to canonical estimate and separately report proposed additional holds. Never double-count embedded quotes. If estimates differ, preserve canonical report as authoritative estimate and warn. LLM does not author absolute timestamps.
- Card desired_hold_seconds comes from M3, not invented text. If readability needs extra hold, propose bounded extra_hold_seconds and reason; do not silently alter speech. M5/M7 reconcile actual audio and display timing. Label all times estimates.
- For estimated total >180s warn for human review, persist valid board. Actual publishing after M5/M7 must not publish >180s as a Short; seek owner decision or deliberate script revision. No automatic speedup/truncation.
- Overlong shots, excessive assets, shallow continuity and readability: review, not retry; no extra evaluator. Preserve M3 gaps and do not pretend imagery resolves missing research.

## 6. Artifacts / downstream
Use same episode/revision attempts/storyboard-01/ or equivalent existing store convention; preserve M3 files.
- storyboard_context.json: source provenance/hash, selected profile, exact units and beat/quote mappings.
- storyboard.json: validated draft + Python-hydrated identity, exact shot narration slices, quotes, estimated seconds, relative positions, refs and source script SHA. Mark timing estimated.
- storyboard.md: full readable director review: title, profile, treatment, shots in order, spoken text from Python, composition, asset prompt/ID, motion/transition, estimated seconds, delivery/ambience, exact verse/source citations, gaps/warnings, reuse map / asset count. 
- storyboard_report.json: source run/revision, validation issues, LLM attempts/model/token usage, elapsed time, estimated duration, unique assets, prompt/schema version.
- storyboard_attempts.json: raw responses/errors/retries. On failure persist diagnostics, continue requested episodes, no fake success.

M5 consumes original canonical spoken sequence plus unit offsets to synthesize speech and align actual timings; retain original pauses, resolve proposed extra holds. M6 creates original stills from asset plan and deterministic typography from exact hydrated text. M7 maps shots to actual audio boundaries, renders transitions and final duration. No final absolute timestamps, voices, music or media assets generated in M4.

## 7. Repo placement
Suggest backend/agents/storyboard.py, scripts/demo_storyboard.py, tests/test_storyboard.py, .github/workflows/storyboard-integration.yml and docs/Tao_M4/. Adapt to existing conventions. Reuse provider/artifact code. Preserve existing M0–M3 workflows and CI.
