# 1. Data-flow audit and exact joins

## Why M5 needs more than plain text
M3 writes story beats; M4 assigns exact fragments to shots. M5 turns that into an emotionally coherent performance, synchronized to the visual plan. A beat can cover several shots; one continuous narration must not restart at each picture. M4 omitted useful M3 beat function, purpose and narration_kind from its context. Recover those from the verified source M3 snapshot, without revising M4.

## Pinned inputs
Use M4 storyboard.json and storyboard_context.json, plus exact source M3 script.json and script_context.json. Include storyboard_report.json and script_report.json for validation/provenance. All must belong to the same episode/revision, not merely have similar names. Verify M4 source.source_script_sha256 against original M3 script.json bytes and m3_run_id, m3_episode_id and m3_revision against artifact provenance. Verify canonical sequence and units match across sources; do not silently mix runs. Include every input hash in audio_context.json. M5 must not fetch new research or rewrite M3's script. M3 already curated M2 verified evidence and research findings; raw M2 receipts are audit evidence, not new narration instructions. No additional M2 access needed unless a provenance problem is being investigated.

## Diagram with meaning of links

    M3 script_context.json                   M3 script.json
    evidence_candidates, findings           story_beats (B01 ...)
    episode, coverage, graph                 function / purpose / narration_kind
                |                            audio_intent / visual_intent / quote_reveal
                |                            canonical_spoken_sequence.segments
                |                                      |
      verified evidence IDs + provenance               | exact script SHA, beat_id
                |                                      v
                |                            M4 storyboard_context.json
                |                            beats + canonical_spoken_sequence
                |                            units (U001/U002), parent segment + offsets
                |                                      |
                |                                      | unit_ids -> ordered exact text
                |                                      v
                |                            M4 storyboard.json
                |                            shots S001... reference B01, U001/U002, A001
                |                            shot audio, visuals, motion, holds, treatment
                +------------------------------+-------+
                                               v
                                       M5 audio_context.json
                           join shot → beat → unit → exact source text
                           enrich beat with original M3 function/purpose/kind
                           separate speech vs future soundtrack directions
                                               |
                                               v
                                     audio_direction.json
                             expression controls, ordered IDs, reason/source
                                               |
                                   compile SSML, one voice
                                               v
                            narration.wav + SDK timing events
                                               |
                                        actual sample clock
                                               v
                                         audio_timeline.json
                                               |
                   M6 asset files by asset_id -> M7 uses shot_id/timing + assets

Example: Gita S001 has beat_id B01, unit_ids U001/U002 and asset_id A001. Look up B01 in storyboard_context.beats AND script.story_beats. Read U001/U002 in storyboard_context.units; reconstruct exact segment spans via parent_segment_index/start_char/end_char. The shot narration must match the ordered units. The riverbank picture, opening human dilemma, calm reflective audio, and M3 story function jointly guide emphasis and phrasing. The pause after B01 is applied once, not after each unit. Its eventual measured timeline tells M7 how long to hold that picture.

## Full field disposition — do not discard creatively useful context
Purpose codes: VOICE = shapes performance; TEXT = immutable spoken content; SYNC = timing or visual alignment; VERIFY = integrity/trace; FUTURE = preserve for later; NOT DIRECT = already incorporated upstream, retained by source reference; never inject raw research into SSML.

### M3 script_context.json
| Actual key | M5 disposition |
|---|---|
| claim_mappings | VERIFY; evidence-to-claim links, not a license to add narration |
| coverage | VERIFY; record missing research, don't assert unsupported content |
| episode | VOICE: audience, language, topic, question, angle, format, target_seconds; set global tone/voice locale and duration review |
| evidence_candidates | VERIFY: join selected quote_reveal.evidence_id to exact verified original/translation, IAST, attribution, license, receipt; pronunciation context only for words actually spoken |
| graph_context | NOT DIRECT: relationships already used by M3; optional named entity pronunciation context only if relevant and validated; don't dump graph into prompt |
| provenance | VERIFY: provenance and source hashes |
| research_findings | NOT DIRECT: meaning already distilled into M3; pass brief relevant verified context for difficult terms only if helpful, not added speech |
| supplementary_context | NOT DIRECT: retain source reference; do not add unselected quotes |

### M3 script.json
| Actual key | M5 disposition |
|---|---|
| audience, language, title, central_question, through_line | VOICE: overall story arc, delivery and pronunciation locale; no new text |
| target_seconds | SYNC advisory; actual length measured later, no truncation or forced speed |
| canonical_spoken_sequence.segments[].beat_id/kind/text | TEXT + VOICE + SYNC; distinguish narration vs spoken_quote, immutable words in canonical order |
| canonical_spoken_sequence.spoken_text | TEXT: exact full concatenation; validate reconstruction and original separators |
| canonical_spoken_sequence.speech_seconds_estimate / pause_seconds_estimate / quote_hold_seconds_estimate / total_seconds_estimate / spoken_words_estimate | SYNC estimates only; comparison and cue validation, not timestamps |
| editorial_notes | VOICE: general delivery/editorial directions; pass relevant notes; no text rewrite |
| readiness, open_gaps, schema_version | VERIFY / advisory; preserve warnings, no fake claims |
| story_beats[].beat_id | JOIN to M4 beat and shot |
| .audio_intent.delivery | VOICE: beat-level emotional intent |
| .audio_intent.pause_after_ms | SYNC: one explicit beat-end pause |
| .audio_intent.pronunciation_notes | VOICE: tag verified terms where applicable |
| .function | VOICE: hook, exposition, verse reveal, interpretation, resolution etc.; carry original label, infer gently if unusual |
| .purpose | VOICE: what the spoken moment should achieve |
| .narration | TEXT: verify identical to M4 beats/canonical narration, do not concatenate it again |
| .narration_kind | VOICE: illustrative example vs grounded interpretation, etc.; not identical to canonical segment.kind |
| .estimated_seconds | SYNC advisory only; use actual speech timing |
| .quote_reveal + hydrated_quote when present | VERIFY + VOICE + SYNC: evidence_id, display, spoken_quote, desired hold and exact selected quote; distinguish spoken and on-screen-only |
| .support_evidence_ids, .claims | VERIFY: retain supporting IDs and claims in context, not additional spoken material |
| .visual_intent | VOICE + SYNC: visual family, description, mood, motif guide performance and visual timing |

### M4 storyboard_context.json
| Actual key | M5 disposition |
|---|---|
| beats[] | Join original M3 beats by beat_id; retain narration, visual_intent, audio_intent, quote_reveal; cross-check shared fields |
| canonical_spoken_sequence | TEXT exact and SYNC estimated; must equal M3's sequence |
| units[].unit_id, beat_id, kind, parent_segment_index, start_char, end_char, text, word_count, speech_seconds_estimate | TEXT+SYNC; exact ordered slices, canonical segment references, beat membership, narration-vs-quote, estimated timing. Preserve whitespace between slices; use existing exact-offset reconstruction rules |
| profile | SYNC: target dimensions, aspect ratio and maximum duration; carry to M7 and report actual overrun |
| timing | SYNC: global estimates; not actual audio length |
| source | VERIFY + VOICE: source_script_sha256, M3 run/episode/revision, title, question, editorial notes, gaps, readiness, advisory shot budget, source provenance and report metadata |
| schema_version | VERIFY: compatible version |

### M4 storyboard.json
| Actual key | M5 disposition |
|---|---|
| treatment.concept / palette / lighting / continuity / mood | VOICE: whole-film dramatic arc and visual emotional context; palette/lighting/continuity only where relevant to performance, preserve all for M6 |
| treatment.soundscape | FUTURE: retain global music/ambience intent; no audio asset generation now |
| editorial_notes | VOICE when narration-relevant; FUTURE when about score, sound design or mix |
| shots[].shot_id | primary M5 measured timeline join key |
| .beat_id / .unit_ids | join beat direction + exact unit spans; order verified |
| .narration_text_exact | TEXT: verify against exact ordered slices, never duplicate or paraphrase |
| .audio_intent.delivery | VOICE: shot-level refinement of beat style, not a separate voice |
| .audio_intent.music / .audio_intent.ambience | FUTURE: preserve exact values per shot |
| .extra_hold_seconds / .hold_reason | SYNC: planned additional silence once; retain reason; do not reject long valid creative holds |
| .verse_overlay | SYNC: preserve verified overlay timing/identity; repeated visual reveal is valid, never duplicate spoken quote |
| .timing_estimate | SYNC: compare measured times; not duration authority |
| .asset_id, .framing, .motion, .transition, .visual_role | VOICE and SYNC: shot's visual role and flow guide delivery; retain ID/visual plan for downstream M6/M7, null asset for programmatic card is valid |
| assets[].asset_id / continuity_note / image_prompt | VOICE contextual only when image explains emotional moment; asset definitions travel unchanged to M6, not speech API |
| profile, prompt_version, schema_version, source, summary, timing_is_estimated, units | VERIFY/SYNC: source version and estimates, units equal context; summary/editorial context informs whole performance |
| storyboard_report.json | VERIFY: warning/status/trace and estimates only. actual_shot_durations_seconds is misleadingly named: these are still estimates in M4. |

No new hard constraints on length or creative repetition. Hard errors only for unsafe/corrupt data, provenance mismatch, text loss/duplication, impossible timing, or failed required media generation. Record which fields influenced the direction, which were retained for later, and which were not needed directly. 
