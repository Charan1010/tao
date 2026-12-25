# TAO M4 — Director-led storyboard planning (Shorts first)

**Owner decision:** M3 complete and frozen at the restored baseline prompt. Do not reopen M3, add narration-ranking agents, or regenerate/research a selected script. First product: cinematic original philosophy Shorts, default vertical 9:16 (1080×1920), roughly 90–120 seconds; final duration up to 180 seconds for Shorts. Retain a configurable landscape profile for later films without implementing a second pipeline.

## Implement in this order
1. Read 01_Reference_Audiovisual_Analysis.md for observations and limitations.
2. Read 02_Tao_Director_Style_Guide.md for the creative direction.
3. Implement the normative 03_M4_Implementation_Spec.md and 05_Storyboard_Draft_Schema.json.
4. Use 04_Storyboard_Runtime_Prompt.md at runtime **as written**, not a shortened substitute.
5. Follow 06_Integration_and_Acceptance.md for offline and manual live-model tests on real M3 artifacts.
6. Inspect examples/gita_storyboard_example.json and its readable Markdown. These are an illustrative, hand-authored director interpretation, not live output or a forced pattern.
7. fixtures/ contains actual M3 script/context/report snapshots from run 51839237702 for Gita and Katha. Use these for offline regression tests. Use real downloaded artifacts for the live workflow.

## Stage boundaries
M3 saved script + manual revision selection/approval
→ M4 director / storyboard LLM → storyboard.json + storyboard.md + report + attempts
→ M5 speech synthesis and actual word/segment timings
→ M6 original image assets and deterministic typography
→ M7 FFmpeg final render, alignment, QC.

M4 does **not** make images, voiceover, music, motion clips, perform new research, or publish video. Old architecture milestones listing multiple providers under M4 were broad first-draft milestones; the current agreed scope takes precedence. No Azure deployment/UI changes in M4.

## Copilot instruction
Implement this package in docs/Tao_M4/ and the corresponding backend/test/CI locations using existing conventions. Treat the spec and schema as the contract; keep the original runtime prompt. Implement all requirements, report deviations and their reason instead of silently simplifying. Retain schema validation, traceability, tests, actual manual LLM integration and downloadable artifacts. Do not execute paid workflows without explicit authorization. Do not change M3. Finish M4 alone and wait for owner review before M5.
