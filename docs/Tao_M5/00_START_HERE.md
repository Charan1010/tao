# Tao M5 — narration direction, synthesis and measured synchronization
Implementation handoff for Copilot • 26 December 2026

## Decision
M5 is narration ONLY. M6 generates still visuals. M7 assembles the finished v1 using FFmpeg. Background music and ambience are explicitly deferred, but their M4 directions are preserved as inputs to a later independent soundscape layer. Do not add a provider, music generation, asset downloading, renderer, deployment or mixing in this PR.

The director's storyboard is frozen after successful M4 run 51860709263. Both Gita and Katha passed on the first model call. Retain M3 and M4 as they stand. M5 must use their actual creative information, not only plain text. The reference is pleasant, continuous, thoughtful narration, with meaningful changes in delivery as the story shifts; not a list of isolated sentence reads.

## Pipeline
M2 evidence + verified source receipts → M3 script context → M3 script → M4 storyboard context → M4 storyboard.
M5 prepares its own audio_context.json from the same approved M3 and M4 artifacts. It creates an expressive audio_direction.json plan, compiles exact text into SSML, synthesizes one coherent narration, collects actual speech events, and outputs a lossless WAV plus measured timing. M6 generates the visuals separately; M7 syncs to the measured M5 clock, not estimates.

Read in order:
1. 01_UPSTREAM_FIELD_MAP.md — precise artifact joins, field purposes and retention.
2. 02_NARRATION_DIRECTION_AND_SSML.md — voice direction, modulation, Azure capabilities and implementation.
3. 03_TIMELINE_AND_ARTIFACTS.md — output contracts, precise timestamps, recovery.
4. 04_INTEGRATION_AND_ACCEPTANCE.md — offline tests and opt-in real Azure workflow.
5. 05_REFERENCE_AND_FUTURE_SOUNDSCAPE.md — reference observations, listening tests and future branch.
6. fixtures/manifest.json plus exact snapshots for both real episodes. JSON is the source of truth; Markdown is review only.

## Copilot execution
This is ChatGPT's system-design handoff; Copilot owns implementation. First fetch origin/main and branch fresh from it (unique feature/m5-narration-timing name). Verify merge base, do not revive old branches or reverted prompt experiments. Inspect existing repository conventions, config, storage and M3/M4 code before coding. Implement only M5; no rewrites of existing scripts, M4 schema, creative prompts or infrastructure. Prefer existing provider abstraction, Pydantic, storage and job conventions. Update README and architecture changelog with the revised milestone map, retain historical spec. No real API calls until explicitly authorized by the owner. Demonstrate both fixtures offline and add a manual live GitHub workflow; then open one focused PR with tests and exact run instructions.

User has already created tao-rg / tao-charan-speech (Central India, F0); repo secret AZURE_SPEECH_KEY and repo variable AZURE_SPEECH_REGION=centralindia. Voice selection is configurable and pending audition. Do not ask for the actual key or put it into logs/fixtures. 
