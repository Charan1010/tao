# Tao M6 — cinematic continuity and M7 handoff audit
**Review of actual resumed M6 run 52006836606, source M2 51771934367, M3 51839237702, M4 51860709263, M5 51999856065.**  
Compared against the original M6 Visual Generation Implementation Package, runtime source, final applied direction, actual provider prompts, selected images, reference dependencies, and image reviews. No new images or paid calls made.

## Verdict
M6 is technically successful: 13/13 selected stills, 19 ordered shots, exact episode/source identities and measured M5 timing, 9 cached candidates reused and 5 newly generated. Individual artwork is generally promising. **The sequence is not yet fully optimized for cinema.** The strongest opportunity is not a new image model or a bigger generic prompt: enforce shared visual anchors, review transitions across actual images, and make selected long shots richer. Preserve the current successful baseline and do not reopen M2–M5.

### What worked and what remains
| Requirement in original M6 design | Actual result | Verdict |
|---|---|---|
| Exact upstream identities and canonical content | Both M6 outputs ready, 8 Gita and 11 Katha shots; links and selected bytes hash-verified | Pass |
| Use rich M2/M3 research and M4 creative direction | Context contains full curated research, claims, graph, gaps, beat purposes, visual intents, canonical segments, units, shot roles, framing, motion, overlays and treatment. M5 measured shot ranges and delivery directions included | Pass; no upstream schema redesign needed |
| Global visual identity and motif | Both episodes produce episode look, palette, lighting and continuity labels | Pass in direction; actual enforcement incomplete |
| Reference-image identity continuity | Gita 4 reference requests, Katha 0 despite shared person/location anchors | Partial |
| Text-free verse artwork | Verse cards kept as programmatic null assets; Katha manuscript corrected to blurred, non-legible lines on resumed run | Pass for verse contract; check at final display size |
| Meaningful composition and camera-safe framing | Requested focal points, safe rectangles, blank regions and motion margins present; actual image location not measured and structured for M7 | Partial |
| Review quality using actual images, not text only | Per-image review sees candidate and reference images. Some major semantic/continuity findings accepted; no full sequence review with actual neighboring frames | Partial |
| Targeted repair and no unnecessary regeneration | Resumed workflow successfully reused Gita 2 and Katha 7 candidates; generated Gita 4 missing and Katha 1 manuscript repair | Pass |
| Future timing, no new unapproved shot generation | All IDs and holds preserved. Non-verse shots much longer than the M4 creative pacing aspiration | Technically pass; creative gap |

## 1. Shared anchors need actual conditioning, not just labels

**Gita** does have references: A003 references A001; A004 references A003; A006 references A004; A007 references A001. The painterly palette and similar person are promising. But the chain propagates pose and scene details. The third human image (A004) carries the pottery/interior pose and a magical-looking jar/effect into a reflective beat; the forest meditation (A006) retains a similar pose and attire. The reviewer explicitly reported a major semantic problem in A004 and major semantic/continuity problems in A006. A007 returns to the river with a familiar-looking figure, an effective bookend.

**Katha** declares a recurring young protagonist anchored by riverside A004, applied to A006 (marketplace) and A009 (hilltop), plus a common river location A004→A008. Yet every reference array is empty. The faces look broadly consistent, but real identity and location continuity are not verified against a reference. A001 also lacks the person-at-crossroads shot framing that M4 requested; the asset's original landscape prompt won over the shot's human framing.

### Precise improvement
- For recurring person, specific object, or location anchors, require conditioning from an appropriate earlier canonical anchor for every dependent asset unless a specific shot truly does not need it (e.g. isolated hand insert). Check this before generation. For Katha this means at minimum A004→A006/A009 identity and A004→A008 location. Keep the opening crossroads shot's human/back-view intent explicit if adding coverage.
- Avoid repeated chaining for identity alone. For Gita A004/A006/A007, use the original A001 face/identity anchor rather than carrying incidental pottery room or fantastical effects across each step. Use an additional reference only when its role truly benefits the target. A005 is a hand insert, not obliged to copy face.
- Key code gap: FLUX receives ordered reference image bytes, but the reference's structured `role/preserve/change` are not directly compiled into the image prompt. Current A003 prompt begins "An Indian artisan" even though its reference is A001. Add explicit conditioning directives after the core visual prompt, with numbered reference index. E.g. **"Reference image 1: preserve the same person's face, hair and physical identity. Use the newly described scene, action, wardrobe and camera framing; do not copy the reference's pose, pottery, objects, or background."** For location reference preserve geography, not the people or pose.
- Record stable appearance (hair, age band, clothing palette, visual identity) and reference purpose explicitly. No hallucinated cultural details. A common palette alone does not require an image reference at every shot; text direction is adequate if style consistency passes.

## 2. Evaluate adjacent images, not just isolated images
The existing text director receives full episode treatment and neighbor shot IDs, and the vision reviewer sees one candidate plus conditioning refs. But it does **not** see the complete actual ordered episode or the real preceding and following image for a transition. Katha's "continuity=4" is often ungrounded in an actual visual identity comparison because no reference bytes were sent.

Add an optional one-pass **sequence review** after initial candidates, before M7 (one vision-capable LLM call per episode if feasible, split by visual blocks only if context bounds require). Provide ordered actual images, shot IDs, M3 beat purpose and claims, M4 framing/motion/transition, M5 measured duration and actual visual anchors. Include verse card placeholders and intended reading phases; compare preceding/following **real** images across a card. The review must evaluate:
- visual story progression and meaningful shot contrast (not sameness for its own sake);
- face/place/prop continuity when promised; whether scene change is intentional;
- foreground action and graphic match: shape, color, gaze/screen direction, horizon and focal point;
- relative palette, contrast, light progression, medium, repeated motifs, blank areas;
- motion feasibility and crop safety; distinguish still-image camera movement from actual subject animation;
- problematic visual repetition, unsupported imagery, excessive magical symbolism, awkward M4-to-prompt omissions, and long shots needing inserts.
Return structured `transition_reviews[]` for adjacent IDs (cut/dissolve/fade candidate; rationale, visual bridge and risk), `asset_issues[]` with actual visual observations, and a targeted repair list. Preserve approved cuts/shot order unless proposing an explicitly separate, reviewed option. Only regenerate if there is a meaningful mismatch, not because the model suggests generic polish.

**Rubric refinement:** the present critic hard-rejects critical issues and major text/source/safety violations but may pass material semantic problems. A004's magical jar is a concrete example. Add a material semantic/identity violation gate; judge against requested change, not against copying the old scene. A006's critic objected to missing philosophical light motifs from its A004 reference even though the desired scene is natural meditation: this is NOT automatically a defect. Role-aware criticism must distinguish intentional changes from drift. Require a specific observed divergence, not just a low aesthetic score. Keep immutable accepted candidates; let human select.

## 3. Measured shot length is the biggest pacing constraint
The original M4 guide targeted about **5–8s per ordinary visual shot**, with flexible longer verse/reflection holds. The accepted M5 timing changes that materially:

| Episode | Non-verse stills | Actual ordinary shot durations | Average |
|---|---:|---|---:|
| Gita | 6 | 13.55–17.50s | 15.61s |
| Katha | 7 | 11.69–17.23s | 14.95s |

A generic 16-second pan over each image will feel like a slideshow regardless of FLUX quality. However, do not mechanically cut every 5 seconds or split sacred quotes. Preserve M4's 19 source shots and M5's exact approved narration. There are two ways to enrich the edit:

1. **No new image calls**: use a restrained, purposeful change of crop or focus when a measured thought changes within a long shot. E.g. Gita pottery A003 starts with overall artisan, then shifts focus towards hands at work at a meaningful sentence boundary. Avoid crashing zooms, repeated zoom in/out or artificial parallax. Image resolution and actual crop bounds determine whether the reframe is safe.
2. **Optional targeted insert images**: where existing crop cannot add meaning, allow at most one additional visual angle within selected long shots (wide→hands/detail, or detail→wide). Define a child visual cue linked to parent shot; no change to approved text or M4 shot IDs. Use the M3 beat purpose/visual motif and the *actual* M5 sentence/phrase boundary (span/word timing), choose a clear before/after subject action, use anchor image(s) to hold identity & art style. No need to generate an entirely new video. Limit extra asset count and expense; choose high-impact 2–3 inserts per episode first. Do not add images for verse holds. 
   - Gita: pottery wide/detail; an action→growth cut from working hands to gardening; forest stillness can be intentionally long. Remove magical jar if it contradicts the beat.
   - Katha: crossroads person/back view plus path divergence; reflection face→river detail; marketplace choice→tempting object insert; reserve later landscape for release. Symbolic illustration A007 is intentionally a different medium, so use a related color/shape transition instead of forcing photography.

M6 context currently passes actual M5 shot ranges and performance settings, but not the fine **measured span and word boundaries** in the director payload. Audio timeline source already has both. Supply only a compact registry of candidate sentence/phrase cuts, linked to exact source IDs, text offsets and actual start samples; no invented timestamps. Python enforces parent-shot coverage, no overlapping/missing frames, min duration, protected quote, and budget. That will let the model choose meaningful visual beats rather than guessing duration. M3/M4 remain unchanged.

## 4. Turn requested geometry into verified geometry for M7
M6 produces focal_x/y, requested safe rectangle and blank regions and a free-text motion_margin. The output images sometimes land off those coordinates. E.g. Katha A009 has focal_x=0.55 but actually subject left of requested center; A006 market portrait leans left; Katha A007 direction says static margin while M4 requests slow push. A user-visible pan cannot safely use wishful coordinates.

Add structured per-selected-image review fields: actual focal point (approximate from visual reviewer), actual subject bounding rectangle, verified blank/caption areas, crop-safe normalized envelope, screen/gaze direction, transition bridge (e.g. water, round pottery, horizon, hands), confidence/needs-human-review. Give M7 the original M4 motion direction and selected image's valid geometry; if mismatch, use safe smaller movement or static fallback with a report. Do not invent precision: image-aware estimates are advisory and should be checked by deterministic crop/preview validation.

## 5. FFmpeg: concrete cinematic controls, no paid video generation
M7 will create movement with **crop center + zoom**, not a video-model prompt. `zoompan` enables per-frame scale and crop position; `xfade` enables timed blend of equal-resolution/timebase clips. (Official [FFmpeg filters](https://ffmpeg.org/ffmpeg-filters.html#zoompan), [xfade](https://ffmpeg.org/ffmpeg-filters.html#xfade).)

Use M4 planned movement as intent, M6 actual geometry as constraints, and M5 narration as authority for timing:
- Native artwork 1152×2048 is close to final 1080×1920; a large zoom only crops/upscales, not creates real detail. Start restrained e.g. 1.00→1.06–1.10 with eased progress; small bounded pan displacement; adjust for image crop safety and use native full-res image. For dramatic closeups prefer paid **selective still insert** at native resolution, not endless digital enlargement.
- For slow push/pull interpolate scale and camera center using ease-in/ease-out. For pan make actual frame travel in meaningful screen direction while preserving subject. No visible empty edges. Wide→close or action→reaction cuts at narrative contrast; avoid gratuitous moving camera on scripture text.
- For the Gita river bookend, a calm opening lateral drift and restrained closing movement can reinforce narrative shift; match the shared river/horizon and character orientation. For hand imagery, match the pottery hand gesture to gardening rather than generic random dissolve. In Katha, maintain shared protagonist/gaze and color across reflection and marketplace; use a brief considered dissolve where the tone changes, a direct cut for a new idea.
- Avoid pixel-noise "dissolve" preset for cinematic crossfade; use conventional alpha crossfade `xfade transition=fade`, typical 0.25–0.5s. The renderer must extend/overlap clips within a fixed frame budget rather than shortening the episode. Use hard cuts for conceptual contrast and verse language switches as appropriate, soft fades only where M4 requests them.
- Sanskrit and English quote overlays use the exact hydrated source, shaped Devanagari font, generous readability and high contrast. No synthetic verse words inside generated art. Measured first English word starts Gita 29.67s, Katha 44.82s; previous planned 8s holds precede these words but were reported at beginning of following shot. Keep Sanskrit visible until actual quote begins, then display English. M5 audio unchanged. Katha second verse English speech begins 83.95s. Record effective display boundaries separately from original measured marker intervals.
- Mix no music unless separately approved and provided/generated through an authorized method. Keep current Neerja narration unchanged for first video. M7 artifact must include exact sample→frame math, safe crop/transition audit and playable MP4, not just a green test.

## What I recommend doing next
**One focused optional M6 cinematic-refinement pass** before full M7 implementation:
1. Enforce canonical reference anchors and compile reference roles/preserve/change into the actual FLUX prompt. Fix Katha omission; prevent Gita chain drift and magic-jar contamination.
2. Add actual whole-sequence review and structured transition/crop safety output, with previous generated assets and plan available. Reuse valid images; propose only meaningful targeted replacements. Test synthetic offline and replay actual artifacts. No paid calls until Charan chooses.
3. Add bounded optional timed still inserts for chosen long shots, or use safe existing-image reframing first. Preserve baseline M4/M5, explicit new image allowance, and prior M6 run. This is the only feature that should increase planned asset count. If desired, compare baseline rather than regenerate both full sequences.
4. Implement M7 actual FFmpeg render and assess motion/hold/caption quality on both episodes. Then decide where future real image-to-video generation earns its expense. M5 LLM-based TTS and selected video clips remain subsequent experiments, not blockers to first end-to-end film.

**Bottom line:** the relevant upstream content is already mostly there. The main improvement is making declared creative intent actually affect reference conditioning, sequence-level visual judgment, and measured editing decisions.
