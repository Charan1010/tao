# M7 deterministic Remotion review

This first milestone is intentionally deterministic and local/self-hosted.
No GPT, FLUX, TTS, new music or external publishing. The later cinematic
editor will supply a validated motion plan to the same renderer.

## Entry point

From repository root:
```bash
cd renderer/remotion && npm ci && cd ../..
uv sync --locked
uv run python scripts/demo_video.py \
  --m5-artifact /path/accepted-m5.zip \
  --m6-artifact /path/accepted-m6.zip \
  --out-dir runs/video --episode-selection both --scale 0.5
```
Directory snapshots are also accepted. Each source run ID can be overridden
only by explicitly pinning the correct provenance. Mode 1 current accepted
pins: M2 51771934367, M3 51839237702, M4 51860709263, M5 51999856065,
M6 52104854600. Use `--compile-only` to validate and materialize without
launching the browser. Use `--scale 1` for 1080×1920; scale 0.5 is a private
540×960 review with exact same timing. Output always 30 fps. Set
`TAO_CHROMIUM` to an actual installed Chrome/Chromium executable if needed;
otherwise Remotion installs its compatible headless browser. Confirm free
license eligibility (solo owner, as currently understood) before use; the
local server renderer qualifies for Free License and omits the optional telemetry/license key. Official [licensing FAQ](https://www.remotion.dev/docs/license/faq) says server-side telemetry is voluntary for Free License users. No paid account/key or usage event.
ffprobe and decoded PCM audio-envelope inspection are used for output validation only, not assembly. Use --verify-only to independently recheck existing output after validating the pinned source again.

The **M7 Remotion video review** GitHub workflow downloads the owner-pinned
M5/M6 Actions artifacts without Azure keys. M2–M4 exact source JSON already
travels within M6 and its hashes are validated. Review outputs are uploaded
as private workflow artifacts. The production renderer is Remotion with
trusted React components and local Noto font assets, not an FFmpeg filter
pipeline.

## Guarantees and limits

- Validate original hash/provenance, immutable M5 sample-based shot bounds,
  M6 selected image bytes and cue boundaries, verified source Sanskrit and
  translation, and exact master WAV. No resynthesis, trimming, or time stretch.
- Frame boundaries from cumulative absolute sample positions, final ceil;
  picture-only dissolves, exact audio at zero, conservative camera fallback
  without invented geometry.
- Exact text from approved M4 narration, word highlighting aligned to actual
  M5 events; aliases normalized for matching only. Unmatched tokens static,
  not false timestamps. Verse source card respects measured quiet window;
  Katha second verse has no long reading hold.
- The strict compiler verifies that technically usable M6 assets are present
  and retains unresolved publication warnings. A successful render is only
  private review-ready, not publication approval or proof of creative quality.
- Current compiler supports the two approved pinned episodes; future arbitrary
  episode selection should be handled via the production orchestrator's exact
  manifest rather than scanning latest files.
- Still-image camera movement is intentionally modest. No fake moving limbs,
  new illustrations, generated music, arbitrary JS or creative model calls.
  The next approved milestone is an LLM-driven template editor; creative graph
  mode is separate and not implemented here.

Review files per episode: `review.mp4`, `render_plan.json`,
`render_report.json`, `credits.json`, diagnostic boundary/midpoint frames.
Also includes motion_plan.json and captions.vtt; original media is kept only in the local prepared render directory.

Encoded AAC may pad up to two silent 1024-sample packets after the final visual frame. QC verifies decoded pad is silent, no original WAV samples lost, frame duration within one frame of source, and measured envelope synchronization.
