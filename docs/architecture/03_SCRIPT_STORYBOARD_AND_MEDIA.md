# 03 — Script, storyboard, audio/video timing and rendering

## 1. Separate responsibilities, not one huge prompt

```mermaid
flowchart TD
  E["Research plan + evidence records"]
  S["Scriptwriter<br/>GPT-5.6 Luna"]
  R["Fact checker<br/>LLM + Python"]
  A["Approved immutable script"]
  B["Storyboard planner<br/>GPT-5.6 Luna"]
  T["TTS adapter<br/>scene narration → WAV + word timing"]
  I["FLUX.2 Pro adapter<br/>visual prompt → image"]
  CH{"Media type?"}
  F["FFmpeg pan/zoom<br/>static asset"]
  V["MiniMax optional<br/>image + animation prompt"]
  TL["Python timeline builder<br/>measure real audio duration"]
  RN["FFmpeg renderer<br/>video aligned to narration"]
  O["Final MP4, captions, thumbnail, attribution"]
  E --> S --> R --> A --> B
  B --> T --> TL
  B --> I --> CH
  CH -->|"image"| F --> RN
  CH -->|"animated_clip"| V --> RN
  TL --> RN --> O
```

- Scriptwriter decides **what is said**.
- Storyboard planner decides **what is shown while that text is spoken**.
- TTS determines **how long the spoken text actually takes**.
- Timeline builder decides **exact start/end times** from measured audio.
- FFmpeg executes **what to display and when**, and renders MP4.

No LLM provides the authoritative timeline. The scriptwriter may estimate total runtime or assign target seconds/word budget. That is planning, not a timestamp constraint. A narrator's actual speed, pauses and pronunciation affect duration.

## 2. Script contract and approval

Scriptwriter input = research plan and verified evidence, target duration/style. Output:

```json
{
  "script_revision": 1,
  "title": "Act without being controlled by the outcome",
  "target_seconds": 75,
  "segments": [
    {
      "id": "seg01",
      "kind": "hook",
      "narration": "Have you ever worked hard and still felt anxious about the result?",
      "evidence_ids": []
    },
    {
      "id": "seg02",
      "kind": "explanation",
      "narration": "<source-grounded text approved by the editor>",
      "evidence_ids": ["E01"]
    }
  ]
}
```

Use estimated word count, e.g. 120–150 spoken words/minute, for a rough length target. Segment lengths should be suitable visual beats (initial default ~5–12 seconds depending on actual narration). Split very long paragraphs at sentence or clause boundaries during script planning. No exact `start_ms` or `end_ms` in the scriptwriter contract. Store exact text, stable IDs, sources. Fact-check and human approve this exact revision. Prevent the visual planner from silently rewriting approved narration.

## 3. What exactly is the storyboard?

Storyboard planner takes the reviewed approved script plus the channel's art-direction config (palette, aspect ratio, illustration style, respectful depictions, consistent recurring motifs), optional animation/scene budget and evidence citation display policy. It outputs a structured **production manifest**. It does not render anything.

```json
{
  "schema_version": 1,
  "approved_script_revision": 1,
  "style": "Cinematic Indian painting, indigo and restrained gold, 16:9, no printed text",
  "scenes": [
    {
      "scene_id": "scene01",
      "script_segment_id": "seg01",
      "narration": "Have you ever worked hard and still felt anxious about the result?",
      "image_prompt": "A solitary figure facing a distant mountain at dusk, symbolic Indian-inspired painting",
      "media_type": "image",
      "motion": {"type": "slow_zoom_in", "start_zoom": 1.0, "end_zoom": 1.08},
      "animation_prompt": null,
      "overlay": null,
      "evidence_ids": []
    },
    {
      "scene_id": "scene02",
      "script_segment_id": "seg02",
      "narration": "<verbatim approved narration of seg02>",
      "image_prompt": "Illustration of Krishna counselling Arjuna on a chariot, respectful and coherent with preceding image",
      "media_type": "animated_clip",
      "motion": {"type": "static"},
      "animation_prompt": "Slow dolly-in and subtle cloth movement; preserve characters and composition",
      "overlay": {"label": "Bhagavad Gita 2.47", "evidence_id": "E01"},
      "evidence_ids": ["E01"]
    }
  ]
}
```

MVP uses exactly one scene per approved segment. Validate order, uniqueness, exact narration match, evidence links, scene cap, allowed enums/ranges, and approved animation count. If we later split a segment into shorter visual beats, use explicit character ranges or narration word indices that cover original text exactly, then align those via TTS timestamps. No overlapping or missing words. Avoid complex intra-sentence transitions until basic synchronization is reliable.

## 4. Which fields are passed to which model?

No, all storyboard fields do **not** go to the image generator. The storyboard is a routing contract for our orchestrator.

| Field | Consumer | Why |
|---|---|---|
| narration | Azure Speech Neural TTS | Generate voice WAV and word timing |
| style + image_prompt | FLUX.2 Pro | Create one still image; framing/style/subject |
| media_type | Python workflow router | Decide image-only versus optional image-to-video |
| motion | Python FFmpeg editor | Pan/zoom/hold transformations on still image; deterministic |
| animation_prompt | MiniMax H3 Max Turbo, only if allowed | Describe actual movement inside image/scene |
| overlay / evidence_ids | Python editor + packaging | Caption or citation overlay and source credit |
| scene_id | all components | Link audio, visuals, timestamps, files and progress |

FLUX receives text prompt, target dimensions, optional model-specific seed/reference assets and requested output format. It creates a **single image**, not time-dependent motion. A prompt can suggest a camera angle or action pose, but pan/zoom over time happens later. The animation provider receives completed still image, motion prompt, requested duration/resolution (subject to provider constraints). The Python router decides whether to use it, bounded by user-approved budget.

### 4.1 Image-only scene — motion without video generation

Think of moving a camera over an oversized painting: crop a window, change the crop's position/scale for each output frame. FFmpeg zoompan/scale/crop filters generate frames from the still image, no new visual content or AI model call. This is a low-cost camera movement effect, not characters walking or rivers really flowing.

Motion types to implement:
- static: frame holds unchanged.
- slow_zoom_in: zoom increases 1.0 → 1.08, centered or selected focal point.
- slow_zoom_out: zoom decreases from 1.08 → 1.0.
- slow_pan_left/right: modest horizontal crop movement over image, ensure enough margins.
- Optionally slow vertical pan; defer other effects.

Max zoom/rate and crop region are constrained numbers. Motion data is a validated struct, never raw FFmpeg code from LLM. Editor maps enum to whitelist filter templates. If still lacks crop margin, use zoom or static fallback instead of revealing empty edges. Illustrations should be generated high enough resolution for the target 1080p output.

Conceptual center zoom for N frames:
```text
progress = frame_index / max(N - 1, 1)
zoom = start_zoom + (end_zoom - start_zoom) * progress
crop_x = frame_width/2 - frame_width/(2*zoom)
crop_y = frame_height/2 - frame_height/(2*zoom)
```
Each frame samples the crop and scales it to 1920×1080. The FFmpeg implementation should use zoompan on a sufficiently high-resolution intermediate to avoid visible judder. Use 24 fps for v1. If 8 seconds, ~192 frames; no 192 AI image calls.

### 4.2 Animated scene — actual AI-generated movement (optional)

1. Generate and store still image with FLUX.
2. Inspect storyboard `media_type` and explicit animation budget/flag.
3. If enabled, use MiniMax's image-to-video endpoint with a short-lived URL/ref and `animation_prompt`. Determine requested clip duration after measuring narration if useful; provider may quantize durations.
4. Persist provider request ID and poll status. Download actual clip, probe duration and verify content. Drop embedded AI-generated audio.
5. If clip longer than narration, trim. If shorter, append shot hold or still-motion extension; don't speed up/slow down voice merely to fit. Example: a 5s clip + 1.8s controlled still/last-frame hold for 6.8s narration.
6. If disabled or unavailable, use illustrated FFmpeg motion, label fallback in scene metadata. Never create additional expensive clips without approval.

In MVP, no multiple connected animated shots or lip-sync. The narrator is faceless. Visuals illustrate ideas, not photorealistic reenactment claims.

## 5. How audio and video align exactly

### 5.1 Generate narrations per scene

Request Azure Speech per scene using a stable voice/config and exact approved narration. Use the provider's word boundary events, save actual audio in WAV (e.g. 24 kHz PCM, mono).
```text
scene01/narration.wav
scene01/words.json
scene02/narration.wav
scene02/words.json
```

Word events are **relative to that synthesized audio file**. Convert audio offsets in 100-nanosecond ticks to seconds using offset_ticks / 10,000,000 or ms / 10,000 ticks per ms. For Python Speech SDK duration values, normalize according to actual SDK type (e.g. timedelta to total_seconds); do not assume identical type to offset. Measure actual WAV frame count / sample rate (or ffprobe audio-stream duration), including pauses and any leading/trailing silence. Validate successful synthesis status and nonempty file before proceeding.

Example word event (illustrative):
```json
{"word": "Have", "offset_ticks": 1200000, "start_ms": 120, "end_ms": 360}
```

No artificial timestamps created by the LLM. If word timing event unavailable, generate approximate grouped scene-level subtitles, label as estimated; do not pretend frame-perfect alignment.

### 5.2 Timeline builder: cumulative timings after TTS

For exact timing, normalize narration PCM to a common sample rate (e.g. 48 kHz for final render; measure normalized WAV actual samples). Keep all duration math in integer samples or rational types. For scene i:

- duration_i = audio_samples_i / sample_rate
- start_i = sum(prev_audio_samples + approved gap samples) / sample_rate
- end_i = start_i + duration_i
- video frame boundaries = rounded cumulative sample time × FPS; compute differences between consecutive frame boundaries, rather than rounding each duration independently. Avoid cumulative drift.
- final visual length must cover the full narration; use ceil for final total frame count or pad final frame if needed. Allow small frame/AAC encoder timestamp tolerance when probing MP4.

For illustration, assume no inter-scene gaps and exactly measured durations:

| Scene | Audio duration | Start | End |
|---|---:|---:|---:|
| scene01 | 4.2 s | 0.0 s | 4.2 s |
| scene02 | 6.8 s | 4.2 s | 11.0 s |
| scene03 | 5.5 s | 11.0 s | 16.5 s |

```text
time         0s          4.2s               11s       16.5s
visual       [still zoom] [AI clip + hold    ] [still   ]
voice        [ WAV 01   ] [ WAV 02           ] [ WAV 03 ]
captions     [local +0  ] [local +4.2        ] [local+11 ]
```

If a word begins 900ms into scene02 narration, it appears at 4,200 + 900 = 5,100ms within the final episode. Group words into readable captions without overlapping time segments. Save exact timeline JSON and SRT/VTT. If user requests optional pauses, explicitly add silent PCM samples and include those in the timeline; don't insert an unmapped transition.

Example scene timeline entry:
```json
{
  "scene_id": "scene02",
  "audio": "scenes/scene02/narration.wav",
  "visual": "scenes/scene02/animation.mp4",
  "audio_sample_rate_hz": 48000,
  "audio_samples": 326400,
  "start_sample": 201600,
  "end_sample": 528000,
  "start_ms": 4200,
  "duration_ms": 6800,
  "visual_strategy": "5 second clip + freeze/controlled still",
  "caption_source": "tts_word_boundaries"
}
```

## 6. What code runs in FFmpeg?

FFmpeg is a conventional video tool invoked by our Python program through subprocesses. It does not receive instructions as natural language. Python computes fixed flags/filter graphs from validated timeline and motion rules.

### Recommended rendering implementation for MVP (simple cuts)

1. Normalize scene WAVs to same PCM format. Produce a single concatenated narration WAV with exact sample count and optional planned silence. Use that as **the master audio timeline**. This avoids per-segment AAC priming drift.
2. For each scene, produce a silent 1080p/24fps video segment with the required number of frames. Normalize aspect ratio, crop/pad, FPS, SAR, yuv420p, same codec parameters. Apply validated static/pan/zoom/trim/hold. Strip original clip audio. Measure actual output.
3. Concatenate videos in given order (concat demuxer if matching codec/timing, or re-encode/filter as necessary). Verify total frame count covers master narration.
4. Write captions from TTS events mapped to master offset. Optionally burn captions into final output via subtitles filter; also provide separate .srt. Use a known font with appropriate Unicode support.
5. Mix optional licensed background asset provided by owner, lower volume and fade as appropriate. No music is required in v1. Preserve clarity and avoid clipping. If music absent, master narration only.
6. Mux video and audio once using H.264/AAC, yuv420p, faststart, target 1920x1080. Ensure no speech is truncated (don't blindly use -shortest when video is too short).
7. ffprobe confirms video/audio streams, duration, dimensions, frame rate, valid codecs. Inspect playback and caption alignment; compare expected versus measured duration with tolerances (e.g. one frame plus codec padding).
8. Save final file, timeline, exact cue data, render manifest, content hash, logs and output bundle.

Illustrative command (not a verified production command; implement and test with sample frames and platform-specific font/path):
```bash
ffmpeg -i joined_silent.mp4 -i narration_master.wav \
  -map 0:v:0 -map 1:a:0 -c:v libx264 -pix_fmt yuv420p \
  -c:a aac -movflags +faststart final.mp4
```

Use `asyncio.create_subprocess_exec(*args)` or dedicated blocking process wrapper; no shell interpolation from model text. Limit encoding threads and timeout. Capture error output without secrets. Crossfades reduce video timeline duration unless compensated; defer them in v1. Simple cuts + pan/zoom deliver a functional first version.

## 7. Quality controls and cost boundaries

- Voice consistency: same neural voice, locale, pronunciation dictionary for names; avoid generic unnatural pronunciation. Review pronunciation before committing channel look/sound.
- Visual consistency: shared art style config reused for all prompts, no unlicensed imagery/music. Represent quotations/citations using deterministic overlays rather than hallucinated AI typography.
- Caption readability: max line length, sane duration, not overlapping, check special characters.
- Motion: slow and subtle; avoid dizzy movement/loop glitches. Clip selection optional and bounded.
- Output review: preview entire episode; human manually uploads. Source credits and AI artwork disclosure included as appropriate.
- Animation default off, only user-approved count/duration. Store usage events per request; never blindly repeat failed-looking media calls when billing outcome unknown.

## Tests

1. Storyboard cannot modify script text; IDs/order/citations match; media type/motion validated.
2. Mock TTS output with deliberately uneven 4.2s and 6.8s audio files. Timeline must be 11.0s, not storyboard's estimate.
3. Scene02 is only 5s visually, test extension; other test uses clip 10s, trim. Check speech intact.
4. Generate static and pan/zoom scenes from offline fixtures; test frame counts, expected crop and final duration.
5. Offset local word at 0.9s of scene02 to 5.1s global; ensure SRT parseable and non-overlapping.
6. No music provided -> no music added. Video clip audio never replaces narration.
7. Retry after image generation uses saved still; no unnecessary paid generation. Verify output at 1920×1080 and played in browser/standard video player.

## References

- [Azure Speech synthesis word-boundary event arguments](https://learn.microsoft.com/en-us/python/api/azure-cognitiveservices-speech/azure.cognitiveservices.speech.speechsynthesiswordboundaryeventargs)
- [Azure FLUX models](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/use-foundry-models-flux)
- [Azure fal image-to-video models](https://learn.microsoft.com/en-us/azure/foundry/how-to/fal-ai-models/enable-fal-models)
- [FFmpeg filters (zoompan, scale, crop, tpad, subtitles)](https://ffmpeg.org/ffmpeg-filters.html)
- [FFprobe](https://ffmpeg.org/ffprobe.html)
