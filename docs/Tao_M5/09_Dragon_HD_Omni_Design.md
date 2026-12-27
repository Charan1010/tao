# M5 alternate speech model: Dragon HD Omni

## Goal
Keep classic Neural as the unchanged default, and add an opt-in expressive narration path. M3 owns words. M4 owns ordered shots and explicit reading holds. M5 owns performance and measured timing. No soundtrack, music, subscription changes, or paid calls in this implementation.

## Verified control matrix (Microsoft Learn, 27 December 2026)
Sources: [HD voices](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/high-definition-voices), [SSML](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-synthesis-markup-voice), [voice catalog](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-support), [regions](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/regions), [quotas](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-services-quotas-and-limits), [pricing](https://azure.microsoft.com/en-us/pricing/details/cognitive-services/speech-services/).

- Separate Omni model family, using the same Speech SDK and existing resource credentials. Paid Standard (S0) service/tier and region offering the selected HD voice are prerequisites; no automatic tier upgrade. East US is a known HD region; verify actual voice availability in the resource before live synthesis. F0 standard neural allowance does not include HD.
- Documented natural-language express-as control is explicitly available for Ava and Andrew; use these known personas, default exact catalog identifier `en-us-ava:DragonHDOmniLatestNeural`, optional `en-US-Andrew:DragonHDOmniLatestNeural`. The general language catalog lists Neerja DragonHD (different model); the separate Microsoft Omni-specific catalog confirms Indian Omni names. See the Indian audition section below; never synthesize an unlisted name by guessing a suffix.
- All Omni voices offer English preset styles and multilingual auto-detection; the <lang> tag can specify language/accent. Sanskrit recitation quality and exact language availability are not established. Do not insert Sanskrit where M3 only provides a reading pause.
- Four explicit tuning controls: temperature 0.3–1.0 (default .7, stochastic expressivity); top_p 0.3–1 (default .7, diversity; align with temperature where appropriate); top_k 1–50 integer (default 22, candidate diversity); cfg_scale 1–2 (default 1.4, context relevance/speed). They are voice-level settings, not timeline estimates.
- Express-as style descriptions; no arbitrary SSML from GPT. Supported tags include voice, express-as, lang, p, s, say-as, sub and alias-only lexicon. Do not emit unsupported pitch, rate, contour, emphasis, phoneme, break, silence, bookmark, audio duration, audio, or background audio. No evidence that legacy styledegree is effective; do not emit it. Prefer natural style over unnecessary paralinguistic effects or pronunciation substitutions; exact script cannot be changed. Word events are supported.
- Per-request service limits: 64 KiB SSML websocket input and up to 10 minutes of audio. Split at the actual storyboard shot (not individual words); do not force estimated duration.

## Exact upstream audit and field disposition
The existing M5 fixture manifest pins M3 51839237702 and M4 51860709263, byte-exact source files and SHA-256. Its Gita and Katha snapshots contain 8 and 11 shots and 16 and 20 units respectively. M2 51771934367 is represented through M3 script_context's curated evidence, findings, provenance and claim mappings. Use the existing full source-join contract and verify hashes; no new research or speech content.
- M3 script.json: audience, language, title, central_question, through_line, editorial_notes; story_beats[].function, purpose, narration_kind, audio_intent.delivery/pronunciation_notes/pause_after_ms, visual_intent; approved exact canonical_spoken_sequence segments. All are useful to casting, emotional contour and pacing. Never rewrite text or speak on-screen-only material.
- M3 script_context.json: episode, evidence_candidates, research_findings, claim_mappings, graph_context, supplementary_context. Context for difficult terms and why a passage matters, not an invitation to add dialogue. Provenance and coverage audit integrity.
- M4 storyboard_context.json: units with parent_segment_index and start_char/end_char, beat IDs, canonical sequence, timing estimates and profile. Exact unit joins ensure sequence and speech boundaries.
- M4 storyboard.json: treatment concept/mood/palette/lighting/continuity, shot visual_role, audio_intent.delivery, motion, transitions, asset information, verse_overlay, extra_hold_seconds, hold_reason. Use whole-episode arc and visual context for delivery; preserve every shot's explicit quote/extra/beat pause. Future soundtrack intent retained only.

## Steps
1. Register supported model / voice / knob bounds and forbidden controls in one capability profile. Separate explicit model selection from legacy environment voice.
2. Read upstream artifacts via existing prepare_audio_context. Give director the joined context, actual immutable span IDs and exact text, and capability profile. GPT selects a bounded, concrete human performance per span and tuning per shot. Do not feed incompatible classic knobs. Retry structured validation with exact errors no more than once; fail before synthesis rather than silently changing unsupported controls.
3. Compile valid XML with per-shot voice parameters and express-as blocks. Use XML escaping. Verify text equals canonical reconstruction. No unsupported tags. No synthesized extra dialogue or SSML.
4. Synthesize each shot once with actual SDK word events; concatenate measured PCM at 24 kHz, sample-exact zero padding for explicit M4 holds. Derive shot boundaries from actual bytes, not estimated durations or unsupported bookmarks. Remap word offsets to the global sample clock; distinguish assembly-generated boundary markers from SDK bookmarks. Unit/span timing unavailable unless truly measured; do not fabricate it. No expensive regeneration or automatic provider retry.
5. Preserve narration.wav, audio_context.json, audio_direction.json, audio_timeline.json, narration.ssml and existing M6/M7 fields. Persist selected model, controls, prompt provenance and warnings. Classic path remains unchanged.
6. Exercise both source fixture episodes through CLI, including both applied models, malformed/unsupported settings, provider mock timing, exact text, reading holds and no paid calls. Run full CI then open PR; a user-authorized live audition is the only way to verify actual expressive quality and Sanskrit pronunciation.

## Actual research artifact audit
Downloaded M2's pinned artifact 17843316190 for run 51771934367 and verified its GitHub SHA-256 digest `45a132dcdd3245a2008f4afd280144fd3e5b9c9f4f5e942f59aa44f5688f0b28`. Both evidence.json files contain evidence, assessments, budget, llm_usage, notes, package_assessment, rejected_selections, research_archive, scriptwriter_handoff, sufficient. The handoff has original_question, topic, angle, target_seconds, readiness, questions[].findings/objective/status/supports, claim_to_evidence, verified_evidence_ids and gaps. Gita's M2 selected five evidence items; M3 contains six candidates (one verified supplementary promotion), two research findings and a claim mapping. Katha's M2 selected two evidence items; M3 contains five candidates (three verified supplementary promotions), one research finding and two claim mappings. Both M3 provenance.source_run values identify the exact M2 run; the selected locus/receipt pairs from M2 are retained. Use the curated M3 context at runtime: raw budget, rejected selections, tools and transcript records would distract narration and are audit material, not a performance direction. These raw snapshots need not be committed again.

## Manual audition after PR merges
Use the existing M5 audio integration workflow with `input_mode=m4_artifact`, M4 run `51860709263`, episode selection `both`, `speech_model=dragon_omni`, voice blank (Ava default) or exact Andrew identifier from the matrix, director `llm`, provider `azure`, performance detail `sentence` for coherent delivery, and paid authorization YES only when ready. Existing Speech key and region stay unchanged if the same resource is upgraded to S0; verify region is supported for the selected voice. The paid smoke request tests actual SSML style and real word callbacks before episodes. Offline mode always uses scripted LLM and fake audio. No claim is made that fixture silence is generated narration. The new voice must be auditioned for naturalness, intelligibility, accurate spoken content and Sanskrit-name pronunciation; alternate versions require explicit voice catalog verification. Future model additions should have a new capability profile, not a silent substitution.

The output timeline source records `timing_boundary_source=measured_pcm_assembly`; speech_events uses assembly_boundary for locally measured shot boundaries and word_boundary for provider callbacks. Because no true span/unit bookmarks exist, those optional fields remain null rather than estimated. Word event input text offsets are request-local SSML positions, not canonical-global offsets, and intentionally omitted from the aggregate. If one word duration is unavailable, any inferred timing is bounded by the measured speech end and cannot extend across the reading silence.

## Indian-English Omni audition

Microsoft's [Omni-specific voice JSON catalog](https://github.com/Azure-Samples/Cognitive-Speech-TTS/blob/master/Blog-Samples/Introducing-Dragon-HD-Omni/dragonhdomni_voice_list.json) lists the exact female IDs below. Each requires the existing paid workflow's SDK preflight in the user's resource and region. Catalog presence is not proof of resource-specific availability or pronunciation quality.

| Voice override | Catalog delivery profile |
|---|---|
| `en-in-neerja:DragonHDOmniLatestNeural` | Smooth, formal educational narration |
| `en-in-ananya:DragonHDOmniLatestNeural` | Conversational, smooth explainer |
| `en-in-aarti:DragonHDOmniLatestNeural` | Confident professional delivery |
| `en-in-aashi:DragonHDOmniLatestNeural` | Articulate professional delivery |
| `en-in-kavya:DragonHDOmniLatestNeural` | Pleasant, engaging explainer |

Select `dragon_omni` and enter one exact voice ID (case-insensitive matching). Locale is en-IN; the four documented tuning bounds stay unchanged. Ava/Andrew use natural-language descriptions; the Indian voices receive a restricted set of documented Omni English preset styles (calm, reflective, curious, serious, reassuring, encouraging, sympathetic, concerned, quiet, slow, confident, optimistic). The director receives the same upstream fields and chooses the preset appropriate to each span. Python rejects free-form style text for these voices. The preflight uses the actual selected voice, locale, a preset and real word callbacks. It stops on cancellation, with no classic or Ava fallback. Blank voice remains Ava; classic stays default. No Sanskrit generation is added.

## Indian style contract correction (live Ananya failure, run 52151487608)

The live Speech preflight succeeded, but both episodes failed before narration synthesis because the prior Indian response type exposed `style_description: string`. GPT generated unsupported synonyms: Gita `thoughtful`; Katha `gentle` and `steady`. A whole-response correction did not eliminate them. This was a response-schema design defect, not an Ananya voice or Speech service failure.

Indian Omni now has its own strict response schema: each span returns immutable `span_id`, `style` as a JSON enum containing exactly the 12 registered preset values, and a brief `reason` for audit only. The Azure OpenAI Chat Completions adapter sends `response_format.type=json_schema`, `strict=true`, and that enum. The same enum drives Python validation, capability advertisement, and SSML compilation. Ava/Andrew retain their natural-language `style_description`. There is no arbitrary descriptive style field in the Indian model's response, no synonym coercion at runtime, and no voice fallback. If a provider nevertheless returns invalid structured data, one correction using the same strict enum is allowed; if the provider rejects the schema itself, do not repeat an unchanged API call. No synthesis is attempted for an invalid plan.

Regression fixture `tests/fixtures/m5_ananya_omni_failed_run.json` contains the four exact raw failed responses from artifact 17992673486 and their SHA-256 values. Tests reject these historic responses and reject their same invalid style values even if only the key is changed. A simulated schema-constrained response using allowed enum values and original knobs/IDs succeeds for both pinned episodes, including one corrective attempt replay and a first-pass valid response. No paid calls are used for these tests.

### Fixed-key direction coverage after live Neerja audition

The live Neerja Katha run 52156364845 retained all 11 shot-control rows, but its
first GPT response returned only V001–V010 (10 of 20 sentence spans). The old
generic order error prompted a second response with V001–V009 and V020, still
only 10 rows. No Katha synthesis was attempted. This is a coverage contract
defect, not a style enumeration or speech-provider failure.

Both Indian preset and Ava/Andrew freeform Omni directions now use strict
JSON-schema objects keyed by the actual immutable IDs. Python constructs
required keys from validated context and uses shared definitions for the
control objects. All keys must be present and no extra keys are allowed.
Ava/Andrew retain free-text descriptions; Indian style remains an enum.
The decoder rejects duplicate JSON keys, missing/extra keys and shadow ID
fields, binds by the named source and emits the existing downstream list
contract in canonical order. It does not fill missing creative decisions or
assign compacted beat-level directions to sentence IDs. The bounded repair
provides missing/extra IDs and counts explicitly alongside full prior context.
Local Pydantic range and style validations remain unchanged.

Azure documents strict schemas with required properties, additionalProperties
false, shared definitions, at most 100 object properties and five nesting
levels ([Microsoft Learn](https://learn.microsoft.com/en-us/azure/ai-services/openai/how-to/structured-outputs)).
Shared definitions avoid duplicating shot/span controls. Oversize direction
schemas fail before any request and ask to reduce span detail; no silent
fallback. Gita (8 shots, 16 spans) and Katha (11 shots, 20 spans) are below
the limit. Classic Neural is unchanged.

Recorded regressions in tests/fixtures/m5_neerja_coverage_live_run.json contain
the exact failed outputs and successful Neerja Gita and Ananya Gita/Katha
outputs, with SHA256 for each raw response. The successful values survive
conversion to fixed keyed format unchanged. Offline replay does not establish
new live voice quality or incur synthesis charges.

### Free-form voice actor editorial pass (Ava and Andrew)

Listening to Ava run 52148396687, the owner preferred its liveliness over
the Indian preset voices but found it sometimes too prominent or announcer-like.
The saved directions show why a more precise creative brief is worth testing:
many span descriptions relied on repeated "warm", "gentle", "steady", and
"reverent" labels, without consistently directing how the phrase lands as a
conversation or leads into neighboring thoughts. One Gita style explicitly
asked for an announcement; a Katha English-translation line referred to
Sanskrit recitation even though the approved canonical spoken text is English.
The old range of shot temperatures was 0.4–0.6 and cfg_scale 1.4–1.7.
These are observations about directions, not proof that any particular
setting caused the perceived delivery.

The new dedicated [free-form actor prompt](11_Omni_Freeform_Voice_Actor_Prompt.md)
asks for intimate, vivid, conversational performance; sentence/phrase-specific
subtext, continuity and context-sensitive contrast; precise but natural
express-as descriptions rather than generic labels; and restrained handling of
quoted passages. It explicitly distinguishes approved spoken translation from
display-only Sanskrit. It does not force calmness, an accent, pitch, a speech
rate, or duration. The four documented tuning controls are explained together
using [Microsoft's Omni tuning guide](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/high-definition-voices#advanced-parameter-tuning-for-dragon-hd-omni),
including coordinated temperature/top_p/top_k and cfg_scale speed/context
tradeoff. All actual parameter values remain creative GPT decisions within
the existing local bounds.

The prior M2 curated research (evidence, claims, findings, graph), M3 episode
arc/beat/narration/visual intent and M4 motion/framing/transition/hold context
remain intact. Added free-form-only actor_context includes explicit shot-to-beat,
unit and span associations, neighboring shots, planned speech estimates and
future_soundscape as atmosphere context only. The actor uses those fields as
editorial cues, not additional speech or instructions to create music. Existing
span context already identifies neighbors and phrase group when applicable.
There is no new upstream model call, raw M2 archive duplication, workflow
parameter, or change to the immutable fixed-ID schema.

The Indian enum prompt and payload, Classic Neural, SSML rendering, SDK, PCM
assembly, reading holds, and downstream artifact shapes remain unchanged.
Regression fixture tests/fixtures/m5_ava_live_direction_run.json records the
exact successful old Ava GPT responses (artifact 17991338835) with raw-response
checksums. Tests replay those approved decisions through the new contract and
confirm the prompt and actual source context on Ava and Andrew; this is a
compatibility test, not a listening test of newly generated actor direction.
Both episodes pass the offline workflow entrypoint. The next owner-authorized
live Ava/Andrew run must establish whether the creative brief sounds better,
with naturalness, listener connection, exact words, pronunciation and timings
assessed against the previous Ava recording.
