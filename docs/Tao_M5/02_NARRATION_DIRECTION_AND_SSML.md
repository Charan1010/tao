# 2. Narration direction, performance and Azure Speech

## Delivery goal
A single recognizable narrator throughout the episode. Reflective, natural, intelligible, inviting rather than theatrical or monotonous. Preserve emotion without arbitrary overacting. Draw attention to the opening dilemma, slow slightly for a sourced quotation, make explanatory passages conversational, lift a key contrast, and conclude with calm resolution. Match the actual visible beat. Never invent audible Sanskrit that isn't in the approved canonical spoken sequence; many spoken quotes are English translations. If Sanskrit genuinely occurs in canonical text, pronounce it correctly and test the actual locale/voice; don't fabricate phonetic spelling or masquerade as an authentic chant. 

## Two steps: direction then synthesis
1. Deterministically prepare audio_context.json from exact inputs using field map. One compact episode-wide direction call using the existing provider-neutral LLM is recommended when authorized, not one call per shot. This call is NOT a writer; it can return only expressive settings and reasons for existing beat/unit/shot IDs. See planned contract below. Offline deterministic fixture director covers all IDs without network. A deterministic conservative direction preset is an explicit fallback/option (mark report); never silently switch after a paid failure. 
2. Python validates settings and compiles SSML using canonical text only. Send one continuous request to Azure Speech for the entire short where service/voice limits permit. Capture callbacks before synthesis. This preserves phrasing and voice consistency while allowing modulation across meaningful spans. Avoid independent per-image TTS calls; only opt-in chunking at natural beat boundaries if necessary and log joins. 

### audio_direction.json proposed shape
schema_version, mode (llm / deterministic), source hashes, voice, locale, overall_delivery, base_rate_percent, beat_directions[], segment_directions[], shot_directions[], warnings. Each direction references real beat_id, unit_id or shot_id; use canonical segment kind, descriptive performance intent, rate_percent offset, pitch_percent offset, optional style and style_degree only if supported, optional emphasis spans by validated text offsets, reason, originating field paths. No new script text, no invented ID or arbitrary SSML. No silence duration invented by model: required holds/pause come from approved M3/M4; natural phrasing from text, limited optional micro-pause only within a sentence if it is explicitly represented and reported. Keep a compact plan, not one directive for every word. Beat settings provide baseline; segment kind gives a distinct quote treatment; shot delivery refines rather than resets; one global voice. Same beat across several images should retain continuity. Keep wider visual directions in context and use relevant moods, function/purpose and role when selecting performance. If ambiguous, prefer minimal changes. Store both requested and applied values plus unsupported capability warnings.

Suggested initial artistic presets, NOT hard constraints or universal truths:
- opening hook / question: clear, intimate, mildly curious; near baseline rate, slight intentional lift for question.
- illustrative example: natural conversational range, small tonal variation.
- spoken quote: measured, respectful, about 5–10% slower than neighboring narration if natural; restrained pitch, space after quotation only when specified. Display-only quotation remains silent.
- explanation/contrast: calm clear articulation, selective prominence on meaningful phrase, avoid monotonous recitation.
- ending: slightly relaxed rate and lower energy, no fake dramatics.
- default overall rate around -5%, small local offsets; audition and adjust. Suggested safe envelope roughly 0.85–1.10 of voice default, modest pitch variation, normal volume; clamp unusual outputs with warning, not story failure. No model-generated phoneme strings unless checked. Don't use rigid preset based solely on function label; incorporate exact beat purpose and shot/visual intent.

## Neural Speech capability matrix
| Control | Azure mechanism | Usage and limits |
|---|---|---|
| Voice, language | voice name and xml:lang | configurable voice; single persona, use valid locale; select based on actual gallery audition |
| Natural intonation | punctuation; p/s boundaries | preserve original text/punctuation; don't split every shot as a sentence |
| Pace and pitch | prosody rate, pitch (+ optional contour/range) | use gentle variation by beat or natural phrase; test chosen voice; avoid frequent arbitrary changes |
| Expressive style, intensity | mstts:express-as style / styledegree | only when selected voice supports exact style; query voice capability metadata / reviewed allowlist; no assumption that all neural voices support all styles |
| Role | mstts:express-as role | generally off, preserve same narrator; only capability-tested if later requested |
| Emphasis | emphasis level | optional and only supported voices; official docs note specific voices; do not assume Indian voices support this. Fallback rate/pitch, natural phrasing |
| Pronunciation | phoneme / sub / say-as / lexicon / lang | map reviewed exact terms from pronunciation_notes and verified source context; validate locale and supported alphabets, preserve underlying text. Uncertain pronunciation reported for audition, no arbitrary replacement |
| Pauses | break time | explicit beat-end pause and M4 hold, with no double counting. Azure documented max and behavior; measure realized result |
| Exact cue points | bookmark and word-boundary events | collect real offsets; require shot boundaries for sync, optional word/unit spans only if observed |
| Sound/music | not part of M5 narration | do not use SSML audio or backgroundaudio; preserve intent for future layer |

Use standard neural voice first for predictable SSML and event support. Voice gallery: https://speech.microsoft.com/portal?projecttype=voicegallery. Candidate voices may include en-IN-NeerjaNeural, en-IN-PrabhatNeural, en-IN-ArjunNeural, en-IN-AaravNeural, en-IN-KunalNeural, en-GB-RyanNeural, en-US-GuyNeural. Check current availability and real supports before applying styles. Existing repo default en-IN-NeerjaNeural unless selected by owner. Workflow can override voice via input or AZURE_SPEECH_VOICE variable; no automatic voice switching. Audition the same opening and quote passage, review actual voice and pronunciation. Do not claim style worked just because SSML was accepted.

## SSML compilation and timing
Use XML construction and escaping, no raw LLM XML. Include official namespaces, voice and legal nested tags. Markers are stable unique IDs. Use shot boundary bookmarks outside prosody/style wrappers where nesting restrictions require it; units/segments optional markers when safely placed without hurting fluency. Preserve source text exactly as XML text nodes (including original separators); strip markup to compare with canonical text. Pronunciation alias/phoneme must retain original text as node content and log applied pronunciation. Do not alter quote text. Handle SSML tags supported by actual voice, never embed arbitrary URI. 
- At each shot start record bookmark. At natural phrase boundaries apply supported prosody/express-as; don't create additional pause solely because image changes.
- At last shot of each beat apply approved M3 pause_after_ms once. M3 visual-only verse hold desired_hold_seconds applies once for that beat, never duplicate because two shots share overlay. Spoken quote desired hold is display guidance, not necessarily silence. M4 extra_hold_seconds is additive once per shot. Follow existing M4 timing attribution semantics; verify against fixture reports. Use SSML breaks for planned pauses/holds or deterministic PCM silence insertion with adjusted offsets (one strategy per interval, not both). Place beat-end pause after its final spoken content; report request and measured actual.
- A zero hold with null/empty reason is valid. Never regenerate on cosmetic warnings. Do not trim silence when it is intentionally planned.
- Maintain markers for speech end before explicit breaks and next shot start after them; last shot end based on actual WAV sample count. Keep original silent card duration.
- SDK speak_ssml_async(...).get() runs in a job/thread, not FastAPI event loop. Configure SpeechConfig(subscription,region), Riff24Khz16BitMonoPcm, SpeechSynthesizer(audio_config=None) or explicit file output. Connect bookmark_reached and synthesis_word_boundary callbacks before call. Check completed result, cancellation details sanitized, write raw event metadata and validated WAV. Use exact output sample clock. Missing required bookmarks is a real blocker for automatic M7; report incomplete rather than inventing times. See 03.

Official docs (refer at implementation):
- https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-synthesis-markup-voice
- https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-synthesis-markup-structure
- https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-synthesis-markup-pronunciation
- https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-support
- https://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-speech-synthesis?pivots=programming-language-python
- https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-services-quotas-and-limits
