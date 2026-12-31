# Tao M3 — mandatory corrective implementation and live acceptance test

**Prepared by ChatGPT / Jarvis for Charan and GitHub Copilot.**
**Baseline:** merged PR [#16](https://github.com/Charan1010/tao/pull/16), commit `30d2eea5f87b15e1aea2b64d7bf1b49b11cbc629`.
**Scope:** M3 only. This file supersedes previous M3 corrective handoffs; the existing `docs/Tao_M3/` package remains authoritative except for the explicit 90-second target change below.

## Non-negotiable instructions

Read `docs/Tao_M3/00_START_HERE.md`, `01_Reference_Breakdown.md`, `02_Tao_Creative_Style_Guide.md`, `03_M3_Scriptwriter_Spec.md`, and `04_Scriptwriter_Prompt.md` in full before implementation. The two curated JSON fixtures are real research data for tests; the contact sheet is optional design reference, not runtime context.

**Implement all requirements in this document. Do not silently simplify, omit, substitute or reinterpret them.** A shorter prompt, hardcoded sample, mock-model output, partial curation, or schema-only pass is not a substitute for the required functionality. If an implementation requirement conflicts with existing code or cannot be completed, report the exact requirement, blocker, consequences and proposed minimal adaptation explicitly; do not mark it complete. Adapt names to existing conventions only if semantics and downstream contract are preserved. Keep existing M3 models and working code; avoid a rollback or architectural redesign. Preserve M2, immutable revisions, approval boundaries and the current provider/storage abstractions. No M4–M7 production work. No paid model call without owner authorization.

## 1. Audited baseline and required corrections

PR #16 CI passed 205 offline tests (one deselected), including five scriptwriter tests. But `scripts/demo_scriptwriter.py` invokes `_scripted_draft()` via `ScriptedLanguageModel`. Its Gita and Katha audio narration consists of 81 and 71 spoken words, with estimated 56s and 59s, respectively; these are predetermined samples, not genuine model generations. No M3 live Actions workflow exists. Existing `llm-integration.yml` only runs M2 research.

| Requirement from M3 package | Merged status | Required action |
|---|---|---|
| Original compact creative prompt | Shortened runtime constant | Restore full versioned prompt |
| Actual M2 saved-revision adapter | Curated fixture-only supplemental/graph fields | Read real evidence, receipt index and raw successful receipts |
| Useful findings, claims and provenance | Partial mapping and curation | Preserve unique material, map claims and verified sources |
| Structured story-beat JSON | Largely matches spec | Retain structure; close validation and quote hydration gaps |
| Readable Sanskrit/English script, visuals, audio, claims | Markdown is a lossy projection | Render complete human-review contract |
| Editorial and provenance report | Usage/basic checks only | Add duration, claims, source and prompt/model metadata |
| Real-generation test and artifact review | Mock fixtures only | Dedicated manually triggered live LLM workflow |

## 2. Creative prompt and 90-second pilot

`backend/agents/scriptwriter.py::SCRIPTWRITER_SYSTEM` must use the **complete** `04_Scriptwriter_Prompt.md` as the versioned runtime instruction, or an equivalent runtime resource preserving every substantive direction. Do not compress it into generic instructions. The only intended changes are the 90-second duration and necessary schema terminology alignment. Add an offline test proving the actual system message contains the full intended creative prompt (or the equivalent authoritative version). Do not load all five documents, raw transcripts, video or receipt logs into runtime inference.

The reference direction is a reflective, original Indian-philosophy essay: recognisable tension or authenticated source story, natural introduction of a verified passage, Sanskrit-to-English reveal, thoughtful plain-language explanation, complementary nuance and/or practical example, and a conclusion that advances the original dilemma. Each beat must connect to the last, answer the listener's next question, and develop one through-line. Avoid listicles, filler, unsupported certainty, generic motivation, copied creator wording/voice/art/music, or treating scripture as decoration. Use the supplied style guide's scene families, recurring visual motif, calm delivery and precision of source attribution. Generate fresh narration, not hardcoded sample answer templates.

**New pilot default: 90 seconds**, configurable by episode brief and CLI/workflow. Aim approximately 165–195 spoken words at a comfortable 125–145 words/minute, adjusted for silence, pauses and actual reading time of quote cards. Use normally 1–2 complementary primary verses, with additional ones only if justified. The word target is a quality check, not an excuse to pad. Count actual spoken words after canonical quote hydration (exclude text only displayed on screen). Estimate speech plus non-overlapping pauses/reading holds; don't blindly sum concurrent display and speech. No final timing guarantees before TTS. Override duration in M3 context only; do not rewrite the original M2 artifact. Update prompt and relevant documentation/tests consistently for 90s.

## 3. Actual saved M2 revision → curated ScriptContext

Use the existing artifact storage interface and read the same episode/revision's research attempt:

- `evidence.json`: selected canonical evidence records and `scriptwriter_handoff` (original question, topic, angle, target, questions/findings/supports, claim-to-evidence and rationale, readiness, gaps, verified IDs); useful unique findings also in `research_archive.question_reports`.
- `mcp_receipts_index.json` and referenced `receipts/Rxx.json`: actual receipt metadata, raw bytes, hashes, successful verse/network results.
- Existing episode brief supplies audience/language/target; use a configurable 90-second override for this test.

The current fixture format contains `supplementary_retrieved_passages`, `graph_context` and `receipt_provenance` not present at the top level of actual production M2 evidence. Implement the real adapter, not a second production schema or a required manual format conversion. Fixtures and actual archives should converge on the same ScriptContext. Preserve the complete raw research archive; do not mutate it, rerun M2 or call MCP again.

Deterministic curation requirements:

1. Preserve all materially relevant selected verses, exact text, source and receipt IDs, context and interpretation, research findings, claim/support links and rationale, and coverage uncertainty. Keep useful related context; remove logs, conversational boilerplate, repeated results, irrelevant tool output, and duplicate claims only. Merge duplicates without deleting unique substantive information. Use bounded relevant context rather than arbitrary first-N truncation; log curation choices and retained IDs.
2. Read relevant successful unselected verse receipts. Reuse `backend/agents/evidence.py::evidence_from_verse` and `verify_evidence` for actual receipt identity, hash/raw bytes, exact locus, successful tool status, source and translation alignment. Revalidate selected records too when original archive is available. Only promote valid supplemental records to canonical evidence with stable noncolliding episode-local E IDs; otherwise retain solely as labelled leads. Never infer E IDs from receipt numbering. Deduplicate by canonical locus and translation edition, preserving meaningfully different renderings.
3. Extract useful graph relationships from successful network receipts (entity, predicate, statement, connected label/ID, cited locus, review/source/receipt). Graph context and researcher interpretation are not verified scripture; factual claims require verified passage support. Do not promote graph receipts to quotations.
4. Preserve actual readiness/gaps. A partial/budget-limited M2 package may support a scoped draft without every RQ being answered. Missing material support for a central claim must be disclosed and never guessed. Zero verified passages blocks a scripture-grounded approval.

Regression cases from [M2 baseline run](https://github.com/Charan1010/tao/actions/runs/51771934367):
- Katha: selected 1.2.1 and 1.2.2; successful supplementary 1.1.23, 1.1.26, 1.1.27 may enrich the Nachiketas narrative after verification. Preserve Study rendering attribution/licence and under-review status.
- Gita: direct support 2.47 and 12.11; 3.1 is Arjuna's question, not Krishna's teaching. The 1.15 conch verse is not support for action without attachment. Preserve partial equanimity gap without claiming the original M2 gate passed.

## 4. Complete output contract and validation

Do not replace the substantially correct `ScriptDraft`/ `StoryBeat` models with a simpler flat narration output.

**Required top-level keys** (same semantics, preserve exact current names where feasible):
`schema_version`, `title`, `central_question`, `through_line`, `target_seconds`, `language`, `audience`, `readiness`, `story_beats`, `open_gaps`, `editorial_notes`.

**Every story beat:** stable sequential `beat_id` (B01 etc.), `function`, `purpose`, `narration`, `narration_kind`, `support_evidence_ids`, `claims` (text, kind, support IDs), optional `quote_reveal` (evidence ID, display order, spoken quote flag, full/exact excerpt, desired hold), `visual_intent` (family, description, mood, recurring motif), `audio_intent` (delivery, pause, pronunciation notes), `estimated_seconds`.

- Preserve explicit distinctions between a factual statement, grounded interpretation, verified quotation, illustrative example and connective tissue. Require factual/grounded narration to have real evidence support even if the model omits the claims list. Check known IDs, same episode/revision, correct target, matching question/scope, nonempty sequential beats, and gaps. An ID existing is not proof of semantic support; inspect claims against actual passages. Do not approve fabricated attribution, unsupported facts, or graph-only quotations.
- Quote hydration is owned by Python: resolve canonical evidence ID, receipt ID, exact Devanagari/IAST where available, exact English excerpt/full translation, scriptural locus, speaker, source URL, translator, translation alignment/status, original and translation source/licence. Fix currently missing receipt ID and alignment in hydrated quote. Verify display language is present, verse-level translation is appropriate, excerpt is a contiguous exact substring, and required attribution is present. If `spoken_quote=true`, construct an exact spoken quote chunk by hydration, not generated text. Do not label paraphrase as quote. Guard against fabricated or modified quotations even when evidence ID is valid.
- Compute actual spoken-word count after hydration; report timing estimate including intentional pauses/holds. Flag material short/long output and allow targeted bounded repair. Maintain readable verse holds and narrative quality; avoid forcing one arbitrary beat count. Validate no unsupported mandatory claims and explicitly report failures. At most one generation + two targeted repairs per episode; no endless loops. Avoid re-sending growing repair history; keep compact original context and latest specific errors.

## 5. Persist inspectable artifacts, not just technically valid JSON

Use existing revision paths and original episode identity.

| Artifact | Required content |
|---|---|
| `script_context.json` | Curated input, source revision, evidence/receipt mappings, relevant graph/finding context, coverage, curation/provenance |
| `script.json` | Full structured draft including hydrated quotations, exact spoken chunks when applicable, visual/audio intent and stable beat IDs |
| `script.md` | Full human-readable narration with target/beat durations, each beat's visual/audio directions, exact Sanskrit then English as appropriate, claim/support evidence IDs, work/locus, translator/source/licence/status, unresolved gaps and editorial notes |
| `script_report.json` (optional readable report too) | Validation issues, claim→evidence mapping, provenance/coverage, spoken word count, duration/reading estimates, prompt/schema version, source revision, provider/model, actual tokens/calls/attempts and timing, editorial review status |
| raw draft and repair/error records | Preserve inspectable model output and failures, even when validation fails; no secrets or unnecessary logs |

The current Markdown contains only purpose, narration, estimated seconds and English quote. It must be a complete readable projection for human approval. JSON is the downstream machine-readable contract for storyboard/audio. No final timestamps, TTS, artwork or video in M3. Preserve draft/approval workflow; no production until approved.

## 6. Mandatory manual live M3 integration test

Create `.github/workflows/scriptwriter-integration.yml` following the existing M2 `.github/workflows/llm-integration.yml` pattern, with manual `workflow_dispatch` only:

| Input | Default / rule |
|---|---|
| `provider` | azure; support existing applicable providers through existing factory |
| `model` | gpt-4.1-mini |
| `fixture` | both, gita, katha |
| `target_seconds` | 90, validated configurable |
| `authorize_paid_calls` | requires exact YES for billed calls |

Extend `scripts/demo_scriptwriter.py` with `--llm azure|...`, `--model`, `--target-seconds`, `--authorize-paid-calls`, `--fixture`, optional actual saved research-revision input, and `--out`. Reuse `build_language_model`, exact existing provider secrets and environment config, and budgeted provider interface from `demo_research.py`. Require explicit paid authorization. Start with sufficient structured output budget (~4k output tokens); separate M3 call/token limits from M2. One real generation per episode, max two targeted repairs only. Explicitly label scripted/offline mode and real mode. **In live mode, never call `_scripted_draft`, never substitute a fake response, and never silently fall back to scripted mode.** Persist diagnostics and exit nonzero if actual generation or required validation fails.

Example commands (implement these interfaces; adapt only documented naming):
```bash
uv run python scripts/demo_scriptwriter.py --fixture katha --llm azure --model gpt-4.1-mini --target-seconds 90 --authorize-paid-calls --out runs
uv run python scripts/demo_scriptwriter.py --fixture gita --llm azure --model gpt-4.1-mini --target-seconds 90 --authorize-paid-calls --out runs
```
These are the owner-triggered test commands, not authorization to run them now.

Use saved M2 research fixtures for both runs, not new M2 paid retrieval. Test the actual archive adapter with recorded successful raw receipts/index offline (use original M2 artifact when available, with its provenance; if missing, report blocker rather than claiming ingestion verified). Upload both outputs and raw/error records via Actions artifacts even on failure (14-day retention as M2). Name artifacts unambiguously with provider and run ID, e.g. `azure-m3-scriptwriter-runs-${{ github.run_id }}`. Print compact run summary including mode, provider/model, target, word count/duration, attempts/tokens, issue summary and artifact locations. Avoid keys and sensitive data in logs. No paid calls on push/PR, and do not trigger this workflow automatically. Owner triggers it manually once code is merged. Keep offline CI green.

## 7. Completion checklist (report each item as PASS / FAIL / BLOCKED, with test or file evidence)

- [ ] Full versioned creative runtime prompt used; no unjustified simplification.
- [ ] Configurable 90-second pilot; actual spoken length and readable quote holds checked.
- [ ] Real saved M2 archive adapter tested, not just pre-curated mock shape; verified supplementary records and graph context preserved, no M2 mutation or repeat retrieval.
- [ ] Full output contract maintained; quote hydration and exact spoken quotes tested; unknown IDs and missing attribution/support rejected.
- [ ] Essential-gap honesty and semantic claim review preserved; distinguish original M2 judgment from script suitability.
- [ ] Complete reviewable Markdown, structured JSON, context, report and failure artifacts, with model/usage/provenance.
- [ ] Offline tests for both actual fixtures, duplicate/noisy findings, M2 archive adapter, receipt hash failures, unsupported claims, incorrect quotes/alignment, short/long timing and output persistence; existing 205 tests stay green.
- [ ] Manual live M3 workflow and real-provider CLI path added; mock fallback in live mode impossible; authorization and artifact upload verified.
- [ ] Actual fresh Katha and Gita narration generated through owner-authorized live workflow, artifacts available for independent review. **Until that run, mark live generation/quality PENDING, not PASS.**
- [ ] Editorial review of actual outputs against the M3 rubric: hook, through-line/transitions, accuracy, beginner clarity, interpretive depth, verse integration, original reflective voice, length/pacing. Meaningful central dimensions should score at least 4/5; invented evidence fails irrespective of aggregate score. Do not confuse deterministic schema acceptance with storytelling quality.
- [ ] No M2 regression, no audio/visual production, no unapproved paid run. List any explicit deviations or blockers; do not silently declare full compliance.

## Copilot's final response

Return a requirement-by-requirement compliance checklist with changed file paths, actual offline test results, exact command/workflow inputs, and remaining blockers. If live generation has not occurred, say so clearly. Do not claim M3 completed based on hardcoded demo artifacts. Charan and Jarvis will review the real downloadable scripts and reports before proceeding to M4.
