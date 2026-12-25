# Tao M3 — Copilot handoff: original Indian-philosophy video essays

**From ChatGPT / Jarvis and Charan's design discussions.** This package translates the reference videos into an actionable creative and engineering specification. Copilot does not need to watch the videos or load their full transcripts. We have already analyzed their structure and sampled the uploaded visual reference.

## What we are building now

M3 is the **scriptwriter**. The validated M2 research pipeline already returns verified verses, source attribution, grounded findings, claim mapping, graph relationships and audit receipts. Turn those into a compelling narration and an ordered set of semantic story beats, ready for human review.

We are not building the final video, generating audio, rendering art, or rewriting M2 in this milestone. The script should nevertheless carry enough semantic direction for the later storyboard, TTS, artwork and FFmpeg stages.

## Read in this order

| File | Purpose | Who reads it |
|---|---|---|
| `01_Reference_Breakdown.md` | What the reference essays actually do; visual findings and timestamp examples | Copilot and human, once during design |
| `02_Tao_Creative_Style_Guide.md` | Our original Indian-philosophy editorial, visual and audio direction | Copilot and human, design reference for all milestones |
| `03_M3_Scriptwriter_Spec.md` | Input curation, output contract, flow, evidence rules, tests and two pilot examples | Implementer, primarily M3 |
| `04_Scriptwriter_Prompt.md` | Compact candidate prompt to adapt to existing model/schema framework | Runtime LLM, versioned |
| `Tao_Reference_Visual_Contact_Sheet.jpg` | Optional visual contact sheet of the user-supplied reference, for design study only | Human and Copilot if needed; not runtime |
| `fixtures/gita_m2_curated.json`, `fixtures/katha_m2_curated.json` | Real M2 data reduced to useful fields with links to actual run | Offline tests, one episode at a time |

Do not send this whole documentation package to the runtime LLM. Use one versioned compact prompt, one episode's curated evidence and the structured output schema. Preserve the full archive in storage, not in every model invocation. Read the longer creative guide once to implement that runtime prompt and reviewer checks.

## Implementation scope

- Inspect existing Tao code, schemas and architecture before adding a new component; use the existing provider abstraction, artifact storage, revision workflow and human approval boundary.
- Keep M2 intact. Reuse its receipt validation and evidence package. Do not hardcode these test scriptures or modify the retrieval loop.
- Build and test the input curation, narrative generation, deterministic quote hydration, validation, draft persistence and inspectable report.
- Use the Gita and Katha fixtures first with the M3 pilot target configured to 90 seconds. Make a real judgment of the draft's storytelling quality, not just a green schema test. Review before enabling downstream production.
- Implement only M3 now. The next stage receives structured story beats; actual voice selection, image generation, camera effects, music and timing assembly are future stages.

**One sentence creative brief:** A thoughtful, visually restrained Indian-philosophy essay that lets a real human dilemma unfold through authenticated ancient words and their present-day meaning, without preaching or fabricating evidence.
