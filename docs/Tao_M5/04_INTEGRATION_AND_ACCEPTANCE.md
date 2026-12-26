# 4. CI, real-episode validation and acceptance

## Implementation slices
1. Add M5 data preparation, typed contracts and exact M3/M4 linkage. Use current backend folder conventions (e.g. backend/agents/audio.py, provider adapter backend/providers/azure_speech.py; adapt names to repo). Read existing configuration/storage, do not replace them.
2. Add deterministic offline director and optional compact existing LLM audio-director using validated expressive controls. Create SSML compiler, capability checks, Azure SDK adapter plus fake PCM adapter with deterministic bookmark/word events. SDK must be optional or safely testable in CI, no live service at import. 
3. Create real sample-clock timeline builder and artifacts. Provide source-aware CLI analogous to demo_storyboard.py. 
4. Add tests and manual live workflow; report both Gita and Katha. Update roadmap docs with M5 narration; M6 images; M7 FFmpeg assembly, deferred soundtrack layer; leave earlier milestones unchanged.

## Tests and gates
- Both exact included fixture episodes: verify hashes, canonical M3/M4 text, units once in original order, exact slices and separators, M4 shot coverage and beat membership. Mismatched revision, missing beat/asset/unknown ID, altered source and malformed XML must fail before provider calls.
- Verify every M3 beat's function/purpose/narration_kind is carried even though M4 omitted them. Verify pronunciation, delivery, visual role and source context are used in direction plan. Fixture plan must demonstrate hook vs quoted vs explanation/closing differences in applied controls where supported, not just store them. No rewriting narration. Unavailable capabilities are reported and safe fallback applied. Test exact quote display and spoken-only/visual-only distinction; repeated overlay remains multiple visuals but only one canonical spoken quote.
- SSML XML escaping for &, <, quotes, Unicode; reconstruct original text with SSML tags ignored; validated pronunciation notes only. Unit/shot markers stable and not invalid nesting.
- Beat pause applied once, visual-only quote hold once per beat, explicit additional shot hold once; zero hold valid without reason; long valid creative holds warn, not reject. No duplicate silence.
- Fake PCM adapter emits known sample-frame lengths and event ticks. Test offsets/rounding, contiguous coverage, missing/invalid required bookmarks => incomplete, missing optional unit/word events => warnings; measured source vs estimates distinct; null card asset works. Real report actual duration and difference from M4 estimate. 
- Config: secret/proper region variable, selected voice; no credentials printed; invalid secret/config sanitized errors; offline no network; live mode never falls back to synthetic. Bounded retry only on transient errors, independent episode results; artifact storage create-only and stable hashes.
- No new rules that reject ordinary creative variation. Tests prove correctness, live audition proves emotional quality. 
- Ruff, pytest, existing secret scan; all earlier tests pass. Do not treat offline fixture audio as real quality evidence.

## Manual live workflow
File .github/workflows/audio-integration.yml; workflow_dispatch, permissions contents:read and actions:read, no push/PR paid calls.
Inputs m4_run_id default 51860709263; m3_run_id derived/verified from each M4 source (default only for example 51839237702); episode_selection gita/katha/both; voice optional; director_mode deterministic/llm; allow_paid_calls explicit YES. Download exact upstream M4 and M3 artifacts using actions/download-artifact with supplied source run IDs and token, never search latest silently. The final reviewed M4 artifact is azure-m4-storyboard-runs-51860709263 (artifact ID 17877578739), M3 artifact run 51839237702 (artifact ID 17868952265). If name differs, validate via exact run metadata; use exact path layout. Fixture directories only for explicit offline tests. 
Set AZURE_SPEECH_KEY from repository Secrets, AZURE_SPEECH_REGION from repository Variables, AZURE_SPEECH_VOICE optional variable/override. Existing GPT-4.1-mini provider config only when LLM director requested, use existing paid gate. Respect Azure F0 quotas and voice availability; serialize two live episodes if needed. Use current SDK on GitHub Linux x64, dependency lock, correct PCM WAV. Use explicit authorization for all paid calls (including F0), no credentials in artifacts, no actual calls during coding. Report Azure request count and character usage, LLM call/usage, attempts, durations, warnings. Upload artifacts azure-m5-audio-runs-<current_run_id> even on failure so both episode diagnostics can be reviewed. 

## Acceptance checklist for owner
- M5 passes offline tests and both real episodes run after user authorizes. Open/download narration.wav, audio.md, audio_timeline.json. Audition full narration once per episode, using same voice.
- Listen for expressive hook, natural everyday example, measured quote, understandable Sanskrit names, clear contrast and reflective ending. No abrupt restarts at each picture, robotic sentence cuts, excessive pitch changes, clipping or missing word. Confirm selected voice and applied capability effects. Compare with reference for flow, not copying its voice or music.
- Inspect S001 and quote reveal/recitation pairs in timeline. Confirm all text is exact, verse appears as intended, no duplicate spoken section, measured durations and intentional pauses; future M7 will synchronize images and verse cards with these timings.
- No background track in the WAV. Retain future soundscape directions separately. If audio quality is lacking, change voice/settings/director plan only; no M3/M4 rewrite unless a concrete upstream error is discovered.
- Fresh branch diff and CI reviewed before user merges. Stop after M5 PR, not M6 implementation.

## Git and PR workflow
git fetch origin --prune; create fresh feature branch from origin/main; verify upstream merge base; do not reuse stale branches; no force push/reset. Conventional commit, small PR. Report exact files changed, both offline and live test status, and explicit known limitations. 
