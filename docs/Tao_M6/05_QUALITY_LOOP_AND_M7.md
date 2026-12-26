# Visual quality loop and downstream integration

## Quality is not merely successful API calls
The M5 lesson was that real speech bytes could still sound robotic; M6 must avoid the visual version of that mistake. Objective technical success is necessary and not sufficient. First review one image at full resolution, then phone-size crop, then an ordered contact sheet per episode. Compare baseline direct-M4 prompt and LLM-directed version on representative difficult same-input cases, same provider/settings, record human preferences. No claim views increase until real audience results; clicks, retention, completion and viewer preference are delayed measures and need controlled comparisons.

### Stage 1: hard checks
Decode image, format and dimensions, no corrupted bytes, correct orientation/aspect, crop coverage, source/hash and identity valid, no missing assets, no unintended visible text/logos, no unsafe/unapproved content, no contrary fact depiction, references accepted, every shot can use image, overlay legibility feasible. Some semantic failures require image-aware reviewer/human rather than regex alone. Never label a candidate visually approved solely because Python passed technical checks.

### Stage 2: visual critic
Use a verified vision-capable model only after operator authorization for its billed calls; pass actual candidate bitmap (thumbnail plus relevant crop if supported), target asset intent, exact consuming shot descriptions, source-grounded claim context, global look, approved identity references and previous/next images when available. Use same evaluator rubric for comparison; no textual-only scoring of unseen images. Human reviewer is final early gate.
Score each 0–4 anchored to concrete observations:
- semantic fit: depicts the exact beat, useful at that moment, no unrelated spectacle
- continuity: recognizable same character/place/prop where required; palette and lighting progress naturally
- technical aesthetics: composition, anatomy, believable pose, focus, lighting, coherent texture
- vertical framing/crop safety: subject visible through motion, negative space for actual overlays
- emotional storytelling: clear visual hook, distinct yet coherent beats, purposeful resolution
- cultural/source integrity: respectful illustration, no unsupported depiction, no legible fake script
Return issue codes, severity, region/visual evidence, rationale, proposed minimal change. A 0 or critical source/text/crop conflict is reject/review, regardless of other scores. Suggested pilot acceptance mean 3/4 and no critical; calibrate with human preference, not promise of objective quality. Do not maximize score by avoiding all humans/context. Save critic/version/settings and human accept/reject separately. No blind self-grading loop by same text-generation prompt.

### Stage 3: targeted repair
If technically valid but visually weak, retain original approved global direction and all good assets. Assign cause: wrong subject/framing -> revise prompt; character drift -> stronger relevant reference; mismatch colors -> refine style/ref; clutter -> simpler scene; insufficient pan margin -> reframe. One proposed repair per failing asset, bounded total image count and input MP; no loop beyond budget. Reserve capacity before calling. If shared anchor fails, regenerate anchor first and invalidate descendants with changed SHA; do not regenerate all unrelated visuals. User can review/select best attempt. Maintain original and rejected images. If paid critic unavailable, contact sheet + manual feedback is valid. Store structured experiment history (input/context/model, prompt/reference hashes, settings, actual output, judgment and reason), retrieve relevant examples next run, hold-out episodes test generalization. No automatic fine-tune or self-deployment. Numeric hyperparameter search later only after rubric calibrated, use budgeted trials not indiscriminate generations.

## M6 versus M7: image and motion controls
M6 prepares framing; M7 renders actual motion with a deterministic template and real audio samples. Keep same frozen shots and assets. Proposed normalized coordinates in visual plan (focal x/y; safe rectangle; crop margin; desired blank regions) are artistic targets, must be verified on image. If motion would crop essential details, M7 conservatively shrinks pan or uses static and logs fallback; never show black empty edges. Trim nothing in approved narration. 
| Motion | Actual controllable renderer quantities | Initial policy |
|---|---|---|
| static | x/y crop, aspect, scale, hold duration | verse card or calm reflection |
| slow_push/pull | initial/final zoom, focal center, easing, duration, per-frame change | e.g. 1.0→1.08 normalized zoom, bounded; no jerky or rapid zoom |
| slow_pan_* | initial/end crop centers, zoom needed to cover, direction, easing | choose small travel, validate coverage and keep subject inside |
| cut/dissolve/fade | start/end frames, overlap duration, easing | begin with cuts and short fade; compensate dissolves so total duration unchanged |
| typography | font, size, line wrapping, safe margins, contrast, background dim, text phases | accurate Sanskrit + translation from verified M3 overlay; shape Devanagari with Pillow/HarfBuzz, not image model |
| actual video generation later | provider-specific prompt, start reference/optional end ref, subject movement, duration, resolution, FPS where supported, seed where supported | separate adapter, flag default OFF, explicitly capped authorized clips; no native audio replace narration |

Use 1080×1920, 24 or 30 FPS chosen explicitly; sample-based cumulative boundaries, round once differences, final frame ceil, avoid drift and truncate-free mux. Exact timestamps from M5 real shot intervals, not AI. Unit bookmarks missing in accepted run; use measured word events when necessary, label uncertainty; no interpolated fake word-level timings. M5 full WAV preserved as master, avoid resynth. M6 snapshot includes M5 direction/timing for optional design; actual WAV in separate archived run. Reading holds remain: eight seconds in S002 Gita and S003 Katha intended for shloka reading. Correctly assign pre-next-word silence to prior verse visual if measured bookmark occurs before hold; use actual words/audio evidence, not blindly new-shot marker or arbitrary shortening. English overlay shown during spoken quote. User will evaluate awkwardness with assembled video. No unapproved recitation, lyrics, music or soundtrack. 
Future real image-to-video introduces new knobs: character movement, camera motion, scene motion, prompt, reference/start/end frame, requested duration, resolution and FPS (provider-dependent); capture actual clip length and fps. Azure's fal docs list MiniMax H3 Max Turbo and alternative LTX/Kling routes and differing duration/FPS limits. Example 5s clip inside longer narration → controlled last-frame hold or still-motion continuation; do not alter voice timing. Record generated clip hash, measured frames/duration, request ID, trim/hold plan. Discard generated audio unless separately authorized and permitted; no full video generation until image still baseline accepted.

References: [FFmpeg filters](https://ffmpeg.org/ffmpeg-filters.html), [Azure fal models](https://learn.microsoft.com/en-us/azure/foundry/how-to/fal-ai-models/enable-fal-models), and original M4 style guide in reference/.
