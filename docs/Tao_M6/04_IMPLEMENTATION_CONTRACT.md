# Implementation contract — build from current main after design review
Proposed modules follow existing repository patterns, not commands to modify anything now. Inspect current main and reuse its storage, settings, LLM factory, retry primitives, snapshot loader, strict schema conventions. Keep M2/M3/M4/M5 immutable. Preserve existing repo documentation and workflows.

## 1. Context compiler
Add `backend/agents/visual.py` or focused `visual_context.py`, `visual_director.py`, `backend/providers/azure_image.py` and `scripts/demo_visual.py` after checking naming conventions. Create Pydantic models extra=forbid. `VisualContext` contains episode source identity, original source hashes, immutable maps (actual paths in field map), global look/treatment, one asset table, exact ordered shot table, optional M5 measured summaries, warnings, and capabilities. `prepare_visual_context(...)` accepts original bytes for M3/M4 verifying SHA, matching revision and valid beat/unit/asset links. Explicit M2 evidence source validated against M3 provenance. M5 timeline when supplied must match episode/revision, script and storyboard source hashes, shot IDs, contiguous sample ranges, and WAV hash when WAV present. Use JSON artifact hash not a reconstructed dictionary when matching exact bytes. Null M4 run ID in accepted timeline is tolerated only because exact M4 hashes verify; do not silently treat an actual mismatch as acceptable. Missing optional M5 timing is normal. Reject failed/unverified upstream, duplicate IDs or ambiguous attempt selection. A source run and exact artifact/attempt are passed explicitly. Never search storage for newest.

Example shape:
```json
{"schema_version":"1","source":{"episode_id":"<uuid>","revision":1,"m2_run_id":"51771934367","m3_run_id":"51839237702","m4_run_id":"51860709263","m5_run_id":"51999856065","sha256":{}},"episode":{},"research":{},"beats":{},"units":{},"canonical_segments":[],"profile":{},"treatment":{},"ordered_shots":[],"assets":[],"optional_audio":null,"capabilities":{}}
```

## 2. Global visual director
- LLM provider reuses configured Azure model/structured-response calling. Default design `llm` plus offline `scripted`; retain a deterministic direct-M4-prompt comparison, not silent fallback if requested LLM failed. Same M5 pattern: developer prompt with full creative contract + episode payload; prompt/version/schema hashes saved.
- Proposed `VisualDirection`, `EpisodeLook`, `ContinuityAnchor`, `AssetDirection`, `ReferenceDependency`, `Composition`. See schema. Python imposes exactly set/order of non-null asset IDs; references valid in DAG, no self/cycle, no cross-episode, no unsupported generation preset; each linked shot listed exactly; evidence subset of supplied registry; all source paths resolve. If asset declared but unused, warn and do not generate unless explicit review.
- More than one shot per asset yields one plan; match all expected shot uses. Model can add continuity label, not new asset ID. Text leakage detector checks positive request for readable text, not false positives like "no lettering"; record corrections to conflicting source prompts. For warnings requiring judgment, report before generation rather than erase context. New model output never owns timestamps, source quote text, motion filters or overlay contents.
- Validate shape and semantic constraints before calling image provider. On ordered-subset error, pass full story context + validated rows and request only missing/invalid row IDs, then combine and revalidate including DAG. Two calls max initially. On broad invalid plan, one full retry. Do not repeat good rows. Store both attempts/issues.
- Generate dependent anchors first using a stable topological order; budget reservations atomic. Approved actual reference bytes, not arbitrary URLs or unreviewed rejected candidates. If anchor fails, dependent assets remain blocked, independent work may continue. If anchor changes, dependent cache keys invalidate. Asset generation otherwise bounded concurrency.
- Optional reference-free baseline uses original M4 prompt normalized for no generated text and fixed visual style, so compare director benefit against simpler approach using same model/size/preset. Never claim deterministic output from generative model merely because request is deterministic.

## 3. Provider contract
```python
class ImageProvider(Protocol):
    async def generate(self, request: ImageRequest) -> ImageResult: ...
```
`ImageRequest`: validated model/deployment, endpoint config (not from LLM), prompt, width, height, format, count=1, optional supported seed/preset, ordered reference image bytes with SHA and role, logical request key. `ImageResult`: request_id, resolved model/version if exposed, actual status, mime, dimensions, image bytes/hash, latency, billed usage if returned, sanitized transport metadata. Async HTTP with explicit timeout, no shell interpolation. Prefer reuse existing httpx. Actual Azure response schema must be confirmed by authorized single-image smoke and mock test capture. If provider supplies queued ID, poll and resume same ID. If failure before submit, retry only confirmed unbilled/transient under cap. If POST timeout or ambiguous submit, set uncertain state and reconcile via persisted request ID/account logs; do not re-submit blind. Respect 429 Retry-After and do not bypass moderation.

Image bytes must decode, content-type cannot alone prove validity. Use Pillow (add dependency only if missing), verify image not truncated, actual pixel count, orientation, format, safe resource limits (decompression bombs), dimensions/aspect/crop feasibility. Keep original bytes immutable. No upscaling claim merely resizing. Store bounded derived thumbnails/contact sheet independently. Verify quality and continuity based on actual image; no text-only "LLM says good" without image input.

## 4. Interface and artifacts
Proposed CLI:
```
python scripts/demo_visual.py --input-mode fixture --episode-selection both --director-mode llm --llm scripted --image-provider fixture
python scripts/demo_visual.py --input-mode artifact --m2-snapshot-root m2-input --m3-snapshot-root m3-input --m4-snapshot-root m4-input --m2-run-id ... --m3-run-id ... --m4-run-id ... --episode-selection both --director-mode llm --llm azure --image-provider azure-flux --authorize-paid-calls
```
Second form optional M5 snapshot/run. No auto-run. Implement config validations before any call; offline fixture uses deterministic test images clearly labeled synthetic, not proof of creative quality. Preserve per-source actual metadata. Add manual GitHub Actions M6 integration consistent with M5: pinned run IDs and exact artifact names; validate exported artifacts; explicit `YES` for any billed provider or LLM; upload diagnostics even on failure; no auto-on-PR live. Workflow selection both/gita/katha; explicit model/preset/quality budget; artifact logging redact secrets. Default no paid. User chooses to run. Artifact extraction reject zip-slip, duplicate archive paths and ambiguously selected revisions.

```text
artifacts/<episode>/revisions/0001/attempts/visual-01/
  visual_context.json             # input registry, provenance, hashes
  visual_direction.json           # accepted plan, look, continuity DAG
  visual_direction_attempts.json  # full/targ. retries, issues, LLM usage
  visual_direction_report.json    # prompt/schema versions, model, tokens
  assets/A001/request.json        # compiled prompt, knobs, reference hashes, sanitized
  assets/A001/attempt-01/image.png
  assets/A001/attempt-01/result.json
  assets/A001/attempt-01/review.json
  assets/A001/attempt-02/...       # only if authorized and needed
  asset_manifest.json             # exact selected attempt/file/hash/status per asset
  shot_visual_manifest.json       # all shot IDs + asset link or programmatic card, preserved motion/overlay
  contact_sheet.png               # presentation only; no independent image calls
  visual_report.json              # counts, cache hits, failures, retries, quality evidence, costs
  visual.md                       # readable report and thumbnails references
```

Asset manifest entry: `asset_id`, status (ready/needs_review/failed/blocked), source paths and source hashes, provider/model/version, request key, exact prompt hash, accepted attempt key, original image file name/content hash/dimensions/mime, ordered reference IDs/hashes, review status/score/issues, cache hit, usage. Exclude secrets. Cache lookup requires entire generation request, ordered refs, model/version, exact source identity/approved direction, resolution/format/provider settings; verify bytes match hash. If no reliable provider version, treat cache within same pinned deployment/config, report caveat. Do not re-bill for exact ready artifact. 
Shot manifest entry: `shot_id`, beat/unit IDs, `asset_id` or null, resolved accepted file/hash if non-null, media_kind still/programmatic_card, M4 framing/motion/transition preserved, overlay metadata/source and holds exact, optional visual composition constraints and measured shot span reference. No LLM invented time or filters. For M6 ready, every required asset usable and every shot rendered-able; an honest `needs_review` can represent technical success before editorial approval. Preserve failures and successful independent assets on partial runs; no hidden placeholder substitution.

## 5. Proposed implementation sequence
1. Context + fixtures + cross-check tests.
2. Direction + full context prompt + schema + subset retry tests; compare original M4 direct prompts.
3. Fixture provider + artifact manifests and image technical validator.
4. Azure transport + authorization guard + mocked responses; no live calls in CI.
5. Reference DAG, resumable generation, quality review, contact sheet. Add workflow and doc.
6. User triggers smoke, then bounded actual episode image trial; verify correct model and live response. Review images before enabling M7. No paid calls by code implementer without fresh user instruction.
