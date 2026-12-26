# Tao M6 — visual generation implementation package
Prepared 26 December 2026 · design and real upstream reference kit · not an implementation or authorization for paid calls.

## Decision
M6 is the visual-production milestone. M4 decided what each shot means; M6 designs and generates high-quality, consistent media assets; M7 executes camera motion, verse typography and exact synchronization. Treat M6 as a creative director plus media adapter, not "send image_prompt to a diffusion model."

**First provider:** FLUX.2 [pro] through Azure Foundry, using its provider-specific API. It fits the already-approved architecture, supports reference-aware image generation and portrait dimensions. Select it for a controlled trial, not on a claim it is universally best. FLUX.2 [flex] is the deliberate comparison if extra numerical control improves quality. GPT Image is another candidate if continuity/editing or adherence is materially better. No paid deployment or generation has been done.

```mermaid
flowchart TD
  M2[Verified research & interpretations] --> C[Join by episode, revision, evidence IDs]
  M3[Immutable narration, beat purpose, visual intent] --> C
  M4[Storyboard treatment, assets, shots, motion, verse layout] --> C
  M5[Optional measured shot durations & delivery] --> C
  C --> D[LLM visual director: episode look + asset decisions]
  D --> V[Python schema, provenance, reference DAG, budget validation]
  V --> G[FLUX still-image adapter]
  G --> Q[Technical checks + visual review]
  Q -->|bounded targeted repair| G
  Q -->|accepted assets| H[Image manifest + shot link/motion manifest]
  H --> M7[M7 measured timeline + FFmpeg + exact overlays]
  M5 --> M7
```

## Package order
1. **01_UPSTREAM_FIELD_MAP.md**: actual sources and what every useful field means.
2. **02_PROVIDER_AND_CONTROLS.md**: model choices, real API parameters, provider setup and costs.
3. **03_VISUAL_DIRECTOR_PROMPT.md**: runtime instructions and creative decisions to make.
4. **04_IMPLEMENTATION_CONTRACT.md**: data model, workflow, persistence, failure handling and integration.
5. **05_QUALITY_LOOP_AND_M7.md**: quality evaluation, targeted repairs, future motion and assembly.
6. **06_ACCEPTANCE_TESTS.md**: exact offline and human evaluation gates.
7. `visual_direction.schema.json`: proposed strict response schema. Adapt to repo Pydantic models; never weaken cross-artifact validation.
8. The private design ZIP contains byte-exact accepted sources. Repository offline fixtures reuse existing public M3/M4 files and synthesize a clearly labeled M2 envelope; live mode loads original pinned run artifacts. No new private source snapshots or WAVs are committed. See M4_Director_Style_Guide.md.
9. The private ZIP contains an illustrative director output, not live image generation.

## Frozen workload
| Episode | M4 shots | Unique assets | M5 accepted runtime |
|---|---:|---:|---:|
| Gita | 8 | 6 | 120.936s |
| Katha | 11 | 7 | 155.612s |
| Total | 19 | 13 | 276.548s |

M2 run 51771934367; M3 run 51839237702; M4 run 51860709263; M5 phrase run 51999856065. Source SHA256 values checked against each other. M5 embeds a null M4 run ID in timeline source; the actual six input-file hashes and shot IDs match exactly, so use the workflow artifact and hashes as identity rather than guessing. M5 warnings about absent optional end/unit markers remain; real shot ranges are valid. Do not recreate audio or rewrite script. Preserve the eight-second verse holds pending visual review.

## Build order
- A. Implement and validate the visual context compiler (no provider).
- B. Implement the visual director on existing LLM adapter, scripted offline fixture + real optional LLM.
- C. Add one FLUX adapter, fixture-based transport and still validation. Explicit manual paid smoke separately.
- D. Add reference DAG, reuse, quality review and per-asset repair, report.
- E. Manual live asset audition and side-by-side review. Human decides acceptance.
- F. M7 takes the final manifest. No fully generated video yet; no new music, audio, or automatic publishing.

Do not duplicate M4 director or add a new database. Preserve main; fresh branch; Conventional Commit; offline CI first. The user triggers paid workflows.
