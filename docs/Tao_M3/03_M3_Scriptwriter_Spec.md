# 3. M3 implementation specification — evidence to story

## Goal and scope

Create an original, flowing and accessible Indian-philosophy narration with well-timed authenticated verse reveals. The input is the saved M2 research revision. The output is a structured, human-readable draft and a machine-readable story-beat contract for later production. The development milestone ends with reviewing this draft; do not render audio or video yet.

## 1. The actual input from M2

Latest accepted research baseline: GitHub [run #51771934367](https://github.com/Charan1010/tao/actions/runs/51771934367). See `fixtures/` for compact, provenance-preserving examples extracted from this artifact, one episode per file. These fixtures are offline examples, not a second production schema.

Actual `evidence.json` fields:

| M2 field | M3 handling |
|---|---|
| `scriptwriter_handoff.original_question`, `topic`, `angle`, `target_seconds` | Identity of story, scope and duration; combine with episode audience/language from brief or research plan |
| `scriptwriter_handoff.questions[]` | Objective, grounded findings, supporting receipt IDs, question status and gaps; preserve substantive explanations |
| `scriptwriter_handoff.claim_to_evidence[]` | Proposed claims, reasons and supporting receipt IDs; check actual passage support |
| `scriptwriter_handoff.verified_evidence_ids` / `evidence[]` | Canonical verified records: evidence ID, receipt ID, exact locus, original text, IAST, translation, translator, work, speaker (when known), source URL, alignment, translation status, licenses and source attribution |
| `scriptwriter_handoff.readiness` and `essential_missing_claims` / `nonessential_gaps` | Honest coverage and uncertainty; do not pretend an unresolved essential claim was answered |
| `assessments`, `package_assessment`, `sufficient` | Audit and readiness signals; not scripture |
| `research_archive.question_reports` | Research findings/references sometimes found here; retain useful prose that actually adds value, not every repeated tool call |
| `mcp_receipts_index.json` and saved `receipts/Rxx.json` | Actual retrieval outputs and provenance; primary source for relevant supplementary verse material and graph context |
| `budget`, `llm_usage`, tool attempts, refusals, duplicated cache results, unused lookup metadata, rejected selections | Keep in archive; omit from LLM's normal script context unless needed for a specific review |

Actual Katha retrieved Katha 1.2.1 and 1.2.2, plus three useful narrative-context verses 1.1.23/26/27. The first two were selected as primary evidence; do not lose the earlier narrative simply because it was not selected. Gita retrieved six verses, five selected; Gita 1.15 describes conches and is likely irrelevant to the original question. Keep it in the archive but not the narration prompt. Gita 3.1 is Arjuna's question, useful as context, not as Krishna's own direct teaching. Gita 2.47/12.11 are direct support. These distinctions are why we curate, rather than blindly use all records or discard everything outside the selected list.

### Preserve value; remove noise, not evidence

Create a deterministic `prepare_script_context` adapter at the M2→M3 boundary. Do not mutate the original evidence file, drop citations or make the archive smaller to save prompt tokens. Work from the saved revision:

1. Preserve the original question, angle, audience, target and the complete set of relevant verified passages, each with the original source and ID. Deduplicate by canonical passage/locus plus translation edition; do not erase a genuinely different translation or context if it matters.
2. Retain the substantive per-question explanations, relationships, definitions, character/story context, contrasting claims and practical examples. Merge repeated identical or substantially repetitive facts rather than copying all repeated prose. Preserve each material unique point, its source reference and its level of certainty.
3. Read successful get_verse receipts not selected by M2 when their contextual or narrative value is relevant. Verify receipt identity, tool kind, success/error, raw bytes/hash, locus and translation alignment using the existing Python canonical evidence extractor. Promote only verifiable supplementary records to the approved candidate pool and assign stable episode-scoped evidence IDs without collision (e.g. append E06). A successful raw receipt is a contextual lead until canonical verification passes. Never automatically elevate a graph receipt to a scripture quote.
4. Extract relevant graph relationships from successful network receipts as compact structured context: connected labels, predicate/statement, exact cited locus, review status and receipt ID. This may tell the writer what human dilemma or narrative thread matters. It does not establish that a verse explicitly says the graph's modern interpretation. Check the cited passage before asserting the interpretation; if the supporting verse has not been verified, treat it as a lead, not an authoritative quote/claim.
5. Preserve interpretation labels. M2 prose may contain incorrect quotations, overly broad doctrinal claims, speculative interpretations or chat-style questions (“Would you like me to…”). Remove the conversational fluff; do not promote its paraphrases into scripture. Quotes must be hydrated from verified passage records, not copied from freeform findings. Record important uncertainties.
6. Drop duplicate queries, prompt/tool transcripts, IDs with no relevant content, logs, refusals, debugging data, boilerplate tool text and repeated passages. Retain traceability outside the prompt. Keep relevant source metadata in the final artifact, even if some verbose provenance fields are not passed to the LLM.
7. Bound the model-facing context using relevance and coverage rather than a fixed number of verses or first-N truncation. Rank passages by directness, complementary role, context and story value, then ensure each essential supported idea has a source. For the current 75-second fixtures the entire useful curated set comfortably fits; avoid arbitrary aggressive filtering. If a new large episode exceeds its intended context budget, group/deduplicate findings while keeping evidence references and all relevant source records in storage; retain all direct support required for the chosen central narrative. A separate optional second-pass selector is only warranted if needed; do not add a paid model call to process small inputs.

Suggested serialized input contract (adapt names to existing project models, preserve source compatibility):

```json
{
  "episode": {
    "question": "...",
    "angle": "...",
    "audience": "curious beginners",
    "language": "en",
    "target_seconds": 75,
    "format": "reflective_indian_philosophy_essay"
  },
  "evidence_candidates": [
    {
      "evidence_id": "E01",
      "receipt_id": "R06",
      "locus": "bg:2.47",
      "work": "Bhagavad Gita",
      "speaker": "Śrī Kṛṣṇa",
      "original_text": "[exact from source]",
      "original_text_iast": "[exact if available]",
      "english_translation": "[exact verified translation]",
      "translator": "Swami Swarupananda",
      "translation_alignment": "verse",
      "translation_status": "auto",
      "source_url": "[actual source URL]",
      "translation_license": "Public domain (published 1909)",
      "verification_status": "verified_quote",
      "narrative_role_hint": "central teaching"
    }
  ],
  "research_findings": [
    {"question_id": "rq01", "finding": "[grounded explanation]", "support_evidence_ids": ["E01"], "source_receipt_ids": ["R06"]}
  ],
  "graph_context": [
    {"receipt_id": "R05", "relationship": "[discovered graph relationship]", "locus": "bg:2.47", "kind": "context_not_quotation"}
  ],
  "coverage": {
    "readiness": "partial_budget_limited",
    "essential_missing_claims": ["..."],
    "known_nonessential_gaps": ["..."]
  }
}
```

IDs are scoped to the episode/revision. Map Rxx to Exx with the actual verified receipt index; don't assume E01=R01. Do not print raw source logs in the model prompt. Keep the created curated input version in the M3 attempt for audit and reproducibility. The fixture files carry all selected verses, all additionally retrieved successful verses (marked supplementary pending canonical verification), compact graph relationships, findings/coverage and receipt provenance. They intentionally omit raw debug noise.

## 2. Readiness decision

- If the evidence supports the central question for the intended pilot, even with redundant or nonessential planned RQs unfinished, prepare a draft marked appropriately for human review. Do not mark the original M2 result as passed or overwrite its judgment.
- If an essential premise truly lacks support, return a structured gap with the missing claim and stop or request additional research later. Never invent a verse or factual assertion to fill it.
- If there are zero verified passages, no documentary scripture-centered draft should be approved.
- For the current Gita run, the direct verses support detached action for a short pilot, but do not claim full coverage of equanimity practices. For Katha, 1.2.1 and 1.2.2 directly support the distinction, with extra contextual receipts available. Both are appropriate **pilot drafts for human review**.
- Do not make the LLM's word “sufficient” the only gate. Evaluate actual grounded claim support and narrative scope, and keep the existing human approval boundary.

## 3. Generation flow

```text
Approved episode brief + saved M2 revision
                  |
                  v
Load research archive and receipt index (Python)
                  |
                  v
Verify, deduplicate, curate useful evidence + context
                  |
                  v
Compact ScriptContext + versioned creative prompt
                  |
                  v
One primary LLM generation:
  central tension, through-line, ordered story beats,
  original narration, evidence and visual/audio intent
                  |
                  v
Parse strict structured output
                  |
                  v
Validate schema, IDs, quote references, claim mappings,
duration estimates, gaps and narrative continuity
                  |
          invalid |                 | valid
                   v                 v
        bounded targeted repair   Hydrate quote text
        (max one or two passes)   from canonical evidence
                   |                 |
                   +-----------------+
                                     v
                Persist draft + readable script + report
                                     |
                                     v
                  Human editorial and evidence review
                                     |
                                     v
                Approved revision -> M4 storyboard
```

Use the existing LLM provider interface (currently Azure GPT-4.1-mini has served M2). One good structured writer call can do both outline and narration together for a 75-second draft. Permit at most one or two targeted repair calls only for meaningful schema, grounding or editorial issues. A second independent LLM assessment may be valuable when developing M3, but don't make unbounded automatic rewriting a production requirement. Estimate token usage before repair and keep a separate modest stage budget; log actual input/output usage by M3 invocation. Start with existing infrastructure and measure before switching to a more expensive model.

## 4. Output contract (adapt to existing models)

The LLM outputs a single structured draft. It does not render pixels, generate the audio, or set exact FFmpeg timestamps. Stable beat IDs link the later storyboard and narration chunks. Keep chronological order and use desired duration estimates, not false precise final timing.

```json
{
  "schema_version": "1",
  "title": "What part of an action belongs to us?",
  "central_question": "How can we act without attachment to results?",
  "through_line": "We can give our attention to the work without making our peace depend entirely on the result.",
  "target_seconds": 75,
  "language": "en",
  "audience": "curious beginners",
  "readiness": "draft_for_review",
  "story_beats": [
    {
      "beat_id": "B01",
      "function": "hook",
      "purpose": "Recognisable anxiety while waiting for a decision",
      "narration": "You finish preparing for an interview. Hours later, you are still trying to control what the interviewer might decide.",
      "narration_kind": "illustrative_example",
      "support_evidence_ids": [],
      "claims": [],
      "quote_reveal": null,
      "visual_intent": {
        "family": "human_dilemma",
        "description": "Quiet desk at dusk, closed notebook, a phone face down",
        "mood": "contemplative tension",
        "motif": "notebook and window light"
      },
      "audio_intent": {
        "delivery": "quiet, conversational",
        "pause_after_ms": 300,
        "pronunciation_notes": []
      },
      "estimated_seconds": 10
    },
    {
      "beat_id": "B02",
      "function": "verse_reveal",
      "purpose": "Introduce the distinction between action and its fruits",
      "narration": "In the Bhagavad Gita, Krishna directs our attention back to the work itself.",
      "narration_kind": "interpretation",
      "support_evidence_ids": ["E01"],
      "claims": [{"text":"The passage distinguishes work from attachment to its fruits.","support_evidence_ids":["E01"],"kind":"grounded_interpretation"}],
      "quote_reveal": {
        "evidence_id": "E01",
        "display": "sanskrit_then_english",
        "spoken_quote": false,
        "translation_excerpt_spec": "full",
        "desired_hold_seconds": 10
      },
      "visual_intent": {
        "family": "verse_card",
        "description": "Darkened warm paper, exact Sanskrit then English translation; source label",
        "mood": "stillness",
        "motif": "quiet lamp light"
      },
      "audio_intent": {
        "delivery": "unhurried, attentive",
        "pause_after_ms": 800,
        "pronunciation_notes": ["Bhagavad Gita", "Krishna"]
      },
      "estimated_seconds": 14
    }
  ],
  "open_gaps": [],
  "editorial_notes": "Illustrative excerpt of two beats, not a complete 75-second episode. Remaining beats develop the meaning and close the opening dilemma."
}
```

Required aspects:
- `function`: hook, context, question, verse_reveal, interpretation, example, nuance, transition, takeaway etc. Not every function must appear; the essay should flow naturally, with 1–2 primary reveals in a short episode. Allow a verse-led or story-led opening.
- `narration_kind` or equivalent distinguishes verified quote, grounded interpretation/factual statement, illustrative example and connective tissue. Illustrative examples are explicitly hypothetical; factual or scriptural claims need support. One beat can contain several claim mappings.
- `quote_reveal` references canonical evidence. Writer chooses full or exact excerpt using an unambiguous contiguous substring/offset spec. No generated quote text may be trusted. Allow bilingual overlay timing requests and silence cues. Narration can paraphrase a passage, clearly labeled, while the card reproduces its exact text. If a quote is spoken, Python injects exact approved translation or exact excerpt into the spoken chunk rather than treating generated text as source.
- `visual_intent` is semantic guidance, not final image prompts. It helps M4 create cohesive visuals based on the meaning of each beat, with an optional recurring motif and continuity notes.
- `audio_intent` is delivery, pauses and pronunciation hints, not an audio file or SSML finalized for a provider. Later stage determines actual speech duration.
- `open_gaps` carries the unresolved claims that are relevant to the intended narrative. Do not force all planned questions into a short script; use the original question and angle as boundaries.

## 5. Deterministic post-processing and validation

Python should own quote hydration and provenance. Join each `quote_reveal.evidence_id` to the approved canonical record and attach the exact Devanagari, IAST if appropriate, English text or checked exact excerpt, work/locus, translator, translation alignment/status, source URL, attribution and license. Never ask the model to reproduce exact Sanskrit or source URLs. Use code-native quote cards later. If an under-review rendering is used (Katha study rendering in fixture), retain that status for editorial review and visible attribution. Never use a section-aligned English passage as a verbatim translation of an individual verse. If a verse-aligned rendering appears to include neighboring material, as some Gita translations do, use a supported excerpt or flag it for editorial review rather than assigning every sentence to that locus.

Validate before saving a reviewable draft:
- Structured schema, known stable unique beat IDs, ordered nonempty beats and coherent central question.
- Every source claim links to nonempty valid evidence IDs; all quote reveals resolve and exact displayed/spoken excerpts match. Reject unknown IDs, mismatched episode IDs, graph-only receipts used as scripture, unverified supplementary passages, malformed ranges, missing essential provenance. Keep the M2 evidence immutable.
- Source support is semantic, not just ID membership. A grounded claim must follow from the passage(s); a question from Arjuna is not a teaching spoken by Krishna. A graph annotation about outcome anxiety can inspire an example but doesn't by itself prove a psychological claim. Validate using reviewer/editorial checks; deterministic checks catch dangling IDs, not all interpretive mistakes.
- Count spoken words **after** quote hydration and estimate narration duration + planned pauses. Fit approximate target, ideally within 10–15% for draft; preserve readable quote holds. In M5, measure actual TTS duration and adjust timing rather than trusting draft seconds.
- Does the opening raise one tension? Does each beat connect to previous one? Does each verse contribute meaning? Does the practical example illuminate instead of repeat? Does the ending resolve the opening? No redundant researcher answers, fake personal stories or generic video-script fluff.
- If invalid, make a bounded repair focusing only on specific issues; reuse canonical context and requested fixes, not the entire audit history. Stop with explicit issues if not repairable. Approval is a human decision.

## 6. Outputs and interfaces

Follow Tao's existing revisioned storage and draft-mode workflow. Proposed outputs, align naming with actual repository conventions:

- `script_context.json`: curated auditable input and mapping to M2 revision/receipts.
- `script.json`: structured story beats plus hydrated verified quote metadata, central through-line, target and gaps.
- `script.md`: clear human-readable time estimates, spoken narration, verse cards with sources, and short visual directions; easy to approve independently.
- `script_report.md` or equivalent: claims and supporting passages, rejected claims, word/duration estimates, assessment, usage, timing, prompt/schema version and revision references.
- Persistence of actual TTS/image-generation outputs is later. M4 consumes story beat IDs, narration, visual intent, continuity and exact quote overlay data. M5 consumes approved narration chunks, pronunciation and pauses; actual timings then drive M7 assembly. Preserve source/license metadata through every stage. Do not call MCP again from M3 if the existing saved research suffices.

User approves the script/revision before producing images, audio or video. Do not trigger a paid live model run or production just because code is merged; follow the project's existing manual testing and approval workflow.

## 7. Original pilot narration samples (for style and evaluation, not hardcoded templates)

These use the latest actual M2 evidence in the two fixtures. Scriptwriter generates original drafts each time. The timing ranges are approximate design examples; words in quote cards are **on screen only** unless chosen for narration.

### Gita — What part of an action belongs to us? (~75 sec)

| Beat | Spoken text | Visual and source intent |
|---|---|---|
| 0–11 s | You finish preparing for an interview. But even after the work is done, your mind is still rehearsing what might happen. What if the result is not what you hoped for? | Close notebook, quiet window, phone resting beside papers. Hypothetical, no citation needed. |
| 11–28 s | The Bhagavad Gita asks us to look at that anxiety differently. In chapter two, verse forty-seven, Krishna separates the work itself from its fruits. | Slow Sanskrit reveal, then exact English from selected E01 / bg:2.47. The verse also warns against attachment to inaction. Attribution to Swami Swarupananda, 1909. |
| 28–42 s | This is not a reason to stop caring about your work. In fact, the verse warns against inaction. The point is to act wholeheartedly without demanding that the world give you a particular answer. | Return to preparation: attentive hands, notes, conversation. E01 grounded interpretation. |
| 42–58 s | Later, in chapter twelve, he connects the relinquishing of the fruits of action to self-control. The discipline is not only what you do, but what you learn to let go of after doing it. | Show E03 / bg:12.11 exact verse and translation; acknowledge its devotional context in longer versions if used beyond this narrow claim. |
| 58–75 s | So when you are waiting for that result, ask yourself something quieter. Is there any useful action left for me to take? If there is, take it. If not, perhaps you can put the notebook down. | Return to same notebook and window light; example/application, not attributed as scripture. |

159 spoken words (excluding displayed quotes). The exact E01 translation is relatively long; if the draft cannot show it readably, use an exact excerpt or split the card and leave full translation accessible. Avoid falsely saying the speaker's modern advice is a quotation. E03 specifically mentions taking refuge and self-control, so a broader account of bhakti needs to preserve that context.

### Katha — The difference between the good and the pleasant (~75 sec)

| Beat | Spoken text | Visual and source intent |
|---|---|---|
| 0–12 s | Imagine being given everything you could desire: wealth, comfort, even a longer life. Would you accept it without asking what you might be giving up? | Subtle human dilemma; visual of a choice between two paths or material objects. |
| 12–27 s | An ancient dialogue in the Katha Upanishad explores just that distinction. It calls one choice shreyas, the good, and the other preyas, the pleasant. The two do not necessarily lead to the same place. | E01 / up:katha.1.2.1 exact Sanskrit and English, Study rendering · Viśvarūpa, CC BY 4.0, under review. |
| 27–43 s | The next verse makes the difference sharper. Wisdom is not merely knowing that something feels pleasant. It is being able to discern what each choice leads towards, and choose accordingly. | E02 / up:katha.1.2.2 exact source reveal. |
| 43–60 s | A familiar example is the moment you want to avoid a difficult conversation. Putting it off might feel comfortable now. Having it with care might be harder, but bring something better in the long run. | Modern setting, restrained human gesture. Clearly illustrative, not a literal claim about this example in the Upanishad. |
| 60–75 s | This does not make every enjoyable thing bad. The question worth asking is what we are choosing, and why. Sometimes what is pleasant and what is good coincide. When they do not, can we tell them apart? | Return to calm natural path at dusk. E01/E02 supported interpretation; thoughtful closure. |

161 spoken words. A longer version could open with Nachiketas's refusal of offered possessions/longevity using contextual Katha 1.1.23, 1.1.26, 1.1.27 after canonical verification. That would retain valuable M2 narrative context rather than simply extending a modern example.

## 8. Tests and acceptance criteria

Use the actual curated fixtures for offline regression, then one manual live script generation per episode once existing tests pass. Check text quality manually or with a bounded independent evaluator. Include a report rather than relying on schema pass.

| Test | Expected result |
|---|---|
| Katha real fixture | Uses central E01/E02 accurately; can use contextual narrative verses after verifying supplemental receipts; no fabricated speaker, no false translation |
| Gita real partial fixture | Draft central answer supported by E01/E03; does not falsely claim full equanimity coverage; doesn't use conch verse as detachment evidence or treat 3.1 question as Krishna's teaching |
| Useful supplementary material | Relevant actual unselected successful receipts survive curation, hash/provenance retained; validate before quotation |
| Duplicate researcher findings | Unique valuable context retained; duplicates trimmed; no “would you like me to…” in narration |
| Invented evidence ID / fake verse / graph-only quote | Rejected before draft approval; exact reference validation required |
| Exact Sanskrit/translation mutation | Hydration resolves exact source, incorrect generated quote rejected; excerpt matching deterministic; attribution present |
| Incomplete or zero evidence | Draft scope honestly restricted or blocked; no invented material |
| Flow and clarity | Reviewer can summarize the central idea after watching/reading once; transitions answer prior question; examples connect naturally |
| Timing | Word and pause estimate fits requested duration approximately; card reading time plausible; no false final timestamp precision |
| Output persistence | Stable revision, readable script, JSON, claim map and report saved; no audio/image generation before approval |
| Token efficiency | Prompt includes one compact context, no raw full transcript/video/logs, actual usage logged, only bounded targeted repairs |

### Editorial scoring rubric

Rate 1–5 for each of: opening relevance, through-line and transitions, accuracy/grounding, beginner clarity, quality of interpretation and example, verse integration, original reflective voice, length/pacing. A draft with fabricated evidence fails regardless of total score. A strong draft should score at least 4 on the central clarity/flow/grounding dimensions. A scriptwriter's job is not just to create a technically valid output but to make the listener want to stay through the conclusion and understand the thought.

Take a sample draft to the user before adding production features or optimizing the model.
