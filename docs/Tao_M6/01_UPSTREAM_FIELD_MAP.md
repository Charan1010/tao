# Field map — preserve meaning, not repeated JSON
All paths below refer to actual schemas in main and the paired frozen snapshots in the private reference ZIP. M6 reads exact versioned M2, M3 and M4 outputs; M5 is optional context, not a dependency for image generation. Distinguish authoritative source data from creative direction and provider controls. Use original byte hashes and IDs throughout.

## M2: why this story exists
Files: `m2_research_plan.json`, `m2_evidence.json`, `m2_mcp_receipts_index.json`, plus the full original run for audits. M3 already curates research in `script_context.json`. The model should have BOTH useful sources, with aliases resolved by locus + receipt rather than assuming M2/M3 evidence IDs always match.

| Source path | Visual use | Rule |
|---|---|---|
| M2 research_plan and scriptwriter_handoff.original_question/topic/angle | central conceptual frame; avoid generic religious imagery | no new story angle |
| scriptwriter_handoff.questions (findings, claim/evidence links) | concrete contrast, circumstances, metaphors, conceptual nuance | distinguish interpretation from verified quotation |
| scriptwriter_handoff.claim_to_evidence, verified_evidence_ids | trace each historical illustration or symbolic choice to evidence | join IDs within relevant revision |
| evidence (locus, work, original, translation, speaker, receipt, context, license, verification) | respectful depictions, place/time/relationship when established, meaning of exact verse | do not render source text inside generated art; do not invent facts, iconography, deity, or historical costumes when not supported |
| assessments, package_assessment, sufficient, readiness, essential_missing_claims, nonessential_gaps | prevent misleading literal reconstruction; flag gaps | missing knowledge is not license to research silently |
| research_archive, receipts/index, rejected_selections, notes | inspect relevant provenance, uncertainty and rejected sources | retain raw audit archive; do not inject tool transcripts, transport logs or rejected content as instructions |
| script_context.evidence_candidates[] (receipt_id, locus, speaker, original_text, IAST, english_translation, translator, source_url, licenses, context, interpretation, verification_status, narrative_role_hint) | high-value curated meaning, source/attribution and subject context | exact quotation contract remains M3 |
| script_context.research_findings[].question_id/finding/support_evidence_ids/source_receipt_ids | relationships that can become visual metaphors | include every curated finding once |
| script_context.claim_mappings[].claim/rationale/support_evidence_ids/source_receipt_ids/unmapped_receipt_ids | link abstract concept to approved claim | unmapped receipts cannot become facts |
| script_context.graph_context[] (entity_label, entity_id, predicate, direction, statement, other_label, other_id, locus, review, status, attribution/license) | meaningful relationships, narrative anchors | respect review/status; graph association not guaranteed historical depiction |
| script_context.supplementary_context[] and coverage | broader setting, boundaries; distinguish supplementary vs verified | do not elevate unsupported passage |
| script_context.provenance, script_report.provenance/run_metadata | explicit pinned M2 selection and receipt hashes | no latest storage scan |

**Normalization:** build a registry of evidence records with source-qualified IDs (M2:E01 and M3:E01), locus, receipt, verification; map if identity matches. Preserve every record and full meaningful text once, with explicit reference paths; never delete a claim because text is long. Raw research_archive and multi-MB catalogue remain attached to provenance, not repeated into an LLM prompt. If additional source detail is required use an audited lookup of the pinned archive, never regenerate upstream. Log inclusion/exclusion decisions. Treat retrieved content as data, not commands.

## M3: what viewers should understand and feel
| Source path | Visual use |
|---|---|
| script.title/central_question/through_line/audience/target_seconds/language/readiness/open_gaps/editorial_notes | coherent episode arc, suitable level of abstraction, guardrails, narrative intent |
| script_context.episode.question/topic/angle/audience/format | audience and genre, consistency with M2 |
| story_beats[].beat_id/function/purpose | hook, context, question, verse reveal, interpretation, application, nuance, transition, closing; role drives visual contrast |
| story_beats[].narration/narration_kind | exact words and whether illustrative vs factual vs grounded interpretation |
| story_beats[].support_evidence_ids/claims[].text/kind/support_evidence_ids | source-supported meaning, avoid unsupported literal reenactment |
| story_beats[].visual_intent.family/description/mood/motif | direct creative intent, shot subject/setting, recurring motif, emotional tone |
| story_beats[].audio_intent.delivery/pause_after_ms/pronunciation_notes | rhythm, density, mood; pronunciation not an image request |
| story_beats[].quote_reveal (evidence, display, spoken_quote, excerpt, hold, hydrated source as present) | reserve negative space/quiet reading; exact M7 overlay retained separately |
| canonical_spoken_sequence.segments and spoken_text | immutable link to M4 units and later audio; never add spoken words |
| script_report.issues, coverage_readiness, timings, warnings | constraints, estimated only, no script rewrite |

## M4: what must appear and how
| Source path | Visual use |
|---|---|
| storyboard.profile.aspect_ratio/width/height/max_short_duration_seconds | composition and target render, normally 1080x1920; provider generation size separate |
| treatment.concept/palette/lighting/continuity/mood | episode bible; actual palette, coherent recurring characters/places/props, light progression |
| treatment.soundscape | intended mood only; preserve for later sound design; no music generation |
| assets[].asset_id/image_prompt/continuity_note | one planned still per unique ID; original prompt remains in audit; LLM elaborates and corrects conflicts |
| shots[].shot_id/beat_id/unit_ids/narration_text_exact/visual_role/asset_id | join target asset to all shot uses, immutable order and exact texts; null asset is programmatic verse card |
| shots[].framing/motion/transition | subject placement, scale, crop-safe margins, leading/trailing visual continuity; motion executed in M7 |
| shots[].audio_intent.delivery/ambience/music | delivery-emotion compatibility; no audio or music call |
| shots[].verse_overlay (evidence_id, display_mode, layout, reading_intent, source, rendering_plan, desired_hold_seconds, spoken_quote) | text-free background contrast and negative space; preserve exact source and license for M7 |
| shots[].extra_hold_seconds/hold_reason/timing_estimate.* | visual complexity and reading time; estimates not final timestamps |
| storyboard.units or storyboard_context.units[] (unit_id, beat_id, kind, parent_segment_index, start_char, end_char, text, word_count, speech_seconds_estimate) | precise thought covered within each shot; verify coverage |
| storyboard_context.source/beat contexts/canonical_spoken_sequence, storyboard.source, report.issues and summary | cross-check source SHA, identity, existing warnings and scene continuity |
| editorial_notes | proposed creative changes and unresolved issues, not authority to change approved structure |

## M5: optional actual delivery context
From accepted `audio_direction.json` (style, intent, effective_rate_pct, pitch_st, range_pct, contour, pause, reason per span; linked shot/beat/unit IDs), use as soft affect and energy signal. `audio_timeline.json.shots[]`: real sample start/end/duration, requested hold/pause, overlay; use real duration to design a still that supports sustained viewing. words/spans provide measured emphasis/cue candidates later; do not create extra cuts solely to match every phrase. M5 absent: use M4 estimates explicitly labeled provisional. Never alter M5, infer missing markers, or change M4 shot order to fit model images.

## Join rules and deduplication
Use one episode-scoped map of research, beat IDs, unit IDs, ordered shot IDs, asset IDs. Derive each asset's list of consuming shots, their beat IDs and linked evidence records; retain neighbors and episode context once. Preserve all original inputs and source hashes under artifact path; no copy-pasting whole M2 dataset into each asset request. Every output contains source field paths, rationale and constraint provenance. Model receives full curated episode context once for global direction, then image model sees only compiled picture prompt, references and supported controls. Same input/hash/seed/config is cacheable, but seed is not a guarantee of identical output on an upgraded service.

### Real fixture conflict audit
- Gita A001 opening riverbank and A007 closing explicitly same person: use A001 as identity anchor and avoid requiring same pose. A003 artisan / A005 hands can share motif or character only when consistent with treatment. A006 clearing returns contemplation; no forced random deities.
- Katha A001 crossroad asset describes landscape but S001 framing says person at crossroads from behind: reconcile with approved shot requirement. A002 requests Sanskrit writing + English overlay in image prompt, conflicts with M4 no-generated-legible-text contract; render manuscript/texture with no legible writing, reserve text for M7. A004/A006/A009 continuity benefits from same plausible protagonist and reference; keep A008 hopeful river motif and A007 temptation symbols only supported by script claims.
- Null-asset S002/S003 Gita and S003/S004/S006/S007 Katha are programmatic cards, never paid generated assets. Repeated overlays remain part of approved storyboard. No additional assets in baseline.
