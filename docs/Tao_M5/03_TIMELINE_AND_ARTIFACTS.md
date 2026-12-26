# 3. Artifacts, timeline and failure behavior

## Where to persist
Follow current storage abstraction and immutable episode/revision/attempt convention: artifacts/<episode>/revisions/<NNNN>/attempts/audio-01/. Do not overwrite M3/M4. Each input artifact is explicit and hashed; every successful audio artifact belongs to the same approved revision. Never promote incomplete output as ready.

| Filename | Use |
|---|---|
| audio_context.json | exact joined M3/M4 context, original field paths, source hashes, selected voice/capability snapshot, canonical text hash, all shot/beat/unit directions and future music/ambience instructions; audit |
| audio_direction.json | expressive settings plan with requested/applied controls and reasons; LLM tokens/attempts |
| narration.ssml | compiled XML used by synthesis, text fidelity check |
| narration.wav | clean 24kHz 16-bit mono PCM, no background music, no SFX |
| speech_events.json | raw timestamp event records with bookmarks, word offsets/durations, event type and timing |
| audio_timeline.json | authoritative measured shot/unit/word timing, source and output hashes, M7 input |
| audio_report.json | success/incomplete/failed, provider calls, timing estimates vs measured, warnings, capability omissions, budget, source, duration and QC |
| audio.md | human-readable sequence, delivery and pause notes, actual durations, listen instructions |
| audio_attempts.json | bounded attempts, safe diagnostics, no API keys |
Preserve completed and failed attempt diagnostics; artifact links for both episodes independently.

## Timeline contract
Use samples, not float accumulation, as the source of truth. Azure offsets are 100-nanosecond ticks; convert to sample index with consistent nearest rounding and retain original ticks. WAV frame count is authoritative duration; assert sample rate/channels/sample width match expected. Use half-open ranges [start_sample, end_sample). Timeline covers the entire WAV exactly, ordered by original shot order, no holes or overlaps. First starts at sample 0 (leading silence attached to first shot), last ends at total_samples. If bookmarks missing/out of order/outside audio, mark incomplete; do not distribute estimated seconds and call them measured.

Proposed schema:
- schema_version "1"; mode live/offline-fixture; synthetic flag; status ready/incomplete/failed.
- source: M3 and M4 run/artifact IDs, episode_id, revision, file SHA256s, canonical text SHA256; voice, synthesis provider, SSML hash.
- audio: relative_path, sha256, sample_rate_hz, channels, sample_width_bytes, total_samples, duration_seconds.
- shots[]: shot_id, beat_id, unit_ids, asset_id (nullable), start_sample, end_sample, speech_end_sample (nullable if not observed), duration_seconds, requested_pause_ms, requested_quote_hold_ms, requested_extra_hold_ms, applied/measured hold data where verified, source of boundary, verse_overlay reference (immutable).
- units[]: unit_id, beat_id, parent_segment_index, start_char, end_char, text, start_sample/end_sample when observed, timing_source. Unobserved optional unit timing is null with warning.
- words[]: raw text, raw text_offset/length, offset_ticks, duration_ticks if available, start_sample/end_sample, mapped unit_id/shot_id nullable, boundary_type, end_source. Azure text offsets may refer to SSML or differently encoded text; preserve raw, map only verified. If an end is inferred from next event mark it inferred, not measured. No fabricated word timestamps. captions_available boolean. Captions can later use exact shot text and shot timing when detailed word events unsupported, but disclose loss of word timing.
- warnings and deferred_soundscape: original global soundscape/editorial notes + all shot music/ambience directions keyed shot_id, no generated assets.

Illustrative synthetic example (not claimed real duration): S001 start_sample=0, speech_end_sample=144000, end_sample=153600 at 24000Hz; 6 seconds spoken + 0.4 seconds silence; next shot starts 153600. Gita real S001 group and IDs come from fixture. M6 uses assets only; M7 joins storyboard shots to measured timeline by shot_id, and generated images by asset_id. Programmatic verse card has null asset_id; M7 renders it with correct verified original text and translation. Transitions and image motion must fit measured shot intervals. If duration exceeds profile cap, report and review, not truncate the story. 

## Engineering boundaries
- Required inputs missing/mismatched, text changed or duplicated, invalid audio, missing required timing markers, service cancellation or no sound: fail or incomplete with precise diagnostics. Stop before paid calls when input preflight fails.
- Unsupported style/pitch nuance, missing optional word events, natural timing differences, lengthy valid shot, repeated visual quote: warnings; preserve audio where valid. No excessive model retries.
- Budget: explicit paid authorization even when F0; one episode direction call when enabled + one synthesis request for ordinary successful episode. Allow max 2 attempts for transient provider errors only; bounded exponential backoff/retry-after, no uncontrolled repair loop; no paid calls for offline mode. Voice style fallback only from capability-based deterministic compile, not multiple calls to try random styles. 
- Reuse cached matching result by source hash + voice + plan + SSML + provider parameters only if explicitly designed; never reuse from different revision/voice. Do not silently substitute another provider or synthetic audio in live mode.
- Keep source and sample timeline immutable. No audio mixing, volume automation for soundtrack, video generation, or final MP4 in M5. 
