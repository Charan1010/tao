from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

import pytest

from backend.agents.scriptwriter import (
    SCRIPTWRITER_SYSTEM,
    AudioIntent,
    BeatClaim,
    QuoteExcerptSpec,
    QuoteReveal,
    ScriptDraft,
    Scriptwriter,
    ScriptwriterFailed,
    StoryBeat,
    VisualIntent,
    hydrate_script_quotes,
    persist_scriptwriter_result,
    prepare_script_context,
    validate_script_draft,
)
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json
from backend.storage.interface import get_json, revision_key
from backend.storage.local import LocalArtifactStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "docs" / "Tao_M3" / "fixtures"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}_m2_curated.json").read_text(encoding="utf-8"))


def _base_draft(question: str, target_seconds: int, evidence_id: str) -> ScriptDraft:
    return ScriptDraft(
        title="Draft title",
        central_question=question,
        through_line="A through-line grounded in verified passages.",
        target_seconds=target_seconds,
        audience="curious beginners",
        readiness="draft_for_review",
        story_beats=[
            StoryBeat(
                beat_id="B01",
                function="hook",
                purpose="Open with a human tension.",
                narration=("What can we hold on to when the outcome is beyond our control?"),
                narration_kind="illustrative_example",
                support_evidence_ids=[],
                claims=[],
                quote_reveal=None,
                visual_intent=VisualIntent(
                    family="human_dilemma",
                    description="A person reflecting by a window.",
                    mood="quiet",
                    motif="window light",
                ),
                audio_intent=AudioIntent(delivery="calm", pause_after_ms=200),
                estimated_seconds=7,
            ),
            StoryBeat(
                beat_id="B02",
                function="verse_reveal",
                purpose="Reveal the primary supporting verse.",
                narration=(
                    "A grounded interpretation introduces the source verse and applies it to "
                    "the question."
                ),
                narration_kind="grounded_interpretation",
                support_evidence_ids=[evidence_id],
                claims=[
                    BeatClaim(
                        text="This claim is grounded in the selected evidence.",
                        support_evidence_ids=[evidence_id],
                        kind="grounded_interpretation",
                    )
                ],
                quote_reveal=QuoteReveal(
                    evidence_id=evidence_id,
                    display="english_only",
                    spoken_quote=False,
                    translation_excerpt_spec="full",
                    desired_hold_seconds=12,
                ),
                visual_intent=VisualIntent(
                    family="verse_card",
                    description="Dark quote card with attribution.",
                    mood="stillness",
                    motif="paper texture",
                ),
                audio_intent=AudioIntent(delivery="clear", pause_after_ms=650),
                estimated_seconds=22,
            ),
            StoryBeat(
                beat_id="B03",
                function="closing",
                purpose="Resolve the opening tension with practical perspective.",
                narration=(
                    "The ending returns to the opening dilemma and asks what "
                    "action is truly ours now."
                ),
                narration_kind="connective_tissue",
                support_evidence_ids=[evidence_id],
                claims=[],
                quote_reveal=None,
                visual_intent=VisualIntent(
                    family="quiet_reflection",
                    description="Calm path at dusk.",
                    mood="settled",
                    motif="path and light",
                ),
                audio_intent=AudioIntent(delivery="gentle", pause_after_ms=400),
                estimated_seconds=16,
            ),
        ],
        open_gaps=[],
        editorial_notes="",
    )


def _fake_get_verse_receipt(
    *,
    receipt_id: str,
    locus: str,
    mcp_message_id: int,
    title: str = "Bhagavad Gītā",
) -> tuple[dict, bytes]:
    structured = {
        "locus": locus,
        "url": f"https://visvarupa.pages.dev/explore/bhagavad-gita/read/2?v={locus}",
        "text": {"title": title},
        "sanskrit": {
            "devanagari": "कर्मण्येवाधिकारस्ते मा फलेषु कदाचन ।",
            "iast": "karmaṇyevādhikāraste mā phaleṣu kadācana |",
            "source": "The Gita Initiative: gita/gita",
            "licence": "Unlicense",
        },
        "english": {
            "text": "Thy right is to work only; but never to the fruits thereof.",
            "translator": "Swami Swarupananda",
            "licence": "Public domain (published 1909)",
            "alignment": "verse",
            "status": "auto",
        },
        "speaker": {"speaker": "Śrī Kṛṣṇa"},
    }
    raw = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": mcp_message_id,
            "result": {"isError": False, "structuredContent": structured},
        },
        ensure_ascii=False,
    ).encode("utf-8")
    row = {
        "receipt_id": receipt_id,
        "tool_name": "get_verse",
        "arguments": {"locus": locus},
        "mcp_message_id": mcp_message_id,
        "content_sha256": hashlib.sha256(raw).hexdigest(),
        "content_type": "application/json",
        "success": True,
        "is_tool_error": False,
    }
    return row, raw


def test_system_prompt_uses_full_versioned_doc():
    assert "Write an essay, not a list." in SCRIPTWRITER_SYSTEM
    assert "Target duration." in SCRIPTWRITER_SYSTEM
    assert "165–195 words for 90 seconds" in SCRIPTWRITER_SYSTEM
    assert len(SCRIPTWRITER_SYSTEM) > 2_500


def test_prepare_script_context_applies_90_second_override():
    gita = prepare_script_context(_fixture("gita"))
    assert gita.episode.target_seconds == 90
    assert len(gita.evidence_candidates) >= 5
    assert len(gita.supplementary_context) == 1
    assert len(gita.graph_context) >= 1
    assert gita.coverage.readiness == "partial_budget_limited"


def test_prepare_script_context_removes_conversational_noise_from_findings():
    gita = prepare_script_context(_fixture("gita"))
    findings_text = "\n".join(row.finding for row in gita.research_findings)
    assert "Would you like" not in findings_text
    assert "If you want" not in findings_text


def test_prepare_script_context_preserves_claim_mappings_with_evidence_ids():
    gita = prepare_script_context(_fixture("gita"))
    assert gita.claim_mappings
    first = gita.claim_mappings[0]
    assert first.claim
    assert first.rationale
    assert first.source_receipt_ids
    assert first.support_evidence_ids


def test_prepare_script_context_promotes_verified_supplementary_receipts():
    r1, raw1 = _fake_get_verse_receipt(receipt_id="R01", locus="bg:2.47", mcp_message_id=101)
    r2, raw2 = _fake_get_verse_receipt(receipt_id="R02", locus="bg:12.11", mcp_message_id=102)
    evidence_doc = {
        "episode_id": str(uuid.uuid4()),
        "source_run": "https://example.test/run/1",
        "scriptwriter_handoff": {
            "original_question": "How can we act without attachment to results?",
            "topic": "How can we act without attachment to results?",
            "angle": "Karma Yoga for beginners",
            "target_seconds": 75,
            "readiness": "partial_budget_limited",
            "essential_missing_claims": ["equanimity practice details"],
            "nonessential_gaps": [],
            "questions": [
                {
                    "question_id": "rq01",
                    "objective": "Find support",
                    "findings": ["A grounded finding."],
                    "supports": [{"receipt_id": "R01"}, {"receipt_id": "R02"}],
                }
            ],
            "claim_to_evidence": [{"claim": "x", "receipt_ids": ["R01", "R02"], "rationale": "x"}],
        },
        "evidence": [
            {
                "evidence_id": "E01",
                "receipt_id": "R01",
                "locus": "bg:2.47",
                "work": "Bhagavad Gītā",
                "speaker": "Śrī Kṛṣṇa",
                "original_text": "कर्मण्येवाधिकारस्ते मा फलेषु कदाचन ।",
                "original_text_iast": "karmaṇyevādhikāraste mā phaleṣu kadācana |",
                "english_translation": (
                    "Thy right is to work only; but never to the fruits thereof."
                ),
                "translator": "Swami Swarupananda",
                "translation_alignment": "verse",
                "translation_status": "auto",
                "source_url": "https://visvarupa.pages.dev/explore/bhagavad-gita/read/2?v=bg:2.47",
                "original_text_source": "The Gita Initiative: gita/gita",
                "original_text_license": "Unlicense",
                "translation_license": "Public domain (published 1909)",
                "verification_status": "verified_quote",
                "narrative_role_hint": "central teaching",
            }
        ],
        "supplementary_retrieved_passages": [
            {
                "receipt_id": "R02",
                "locus": "bg:12.11",
                "book": "Bhagavad Gītā",
                "label": "Bhagavad Gītā 12.11",
                "translation": "If thou art unable to do even this...",
                "source_url": "https://visvarupa.pages.dev/explore/bhagavad-gita/read/12?v=bg:12.11",
                "status": "supplementary_successful_receipt_requires_canonical_evidence_validation",
            }
        ],
    }
    context = prepare_script_context(
        evidence_doc,
        receipts_index={"receipts": [r1, r2]},
        receipt_blobs={"R01": raw1, "R02": raw2},
        target_seconds_override=90,
    )
    ids = {e.evidence_id for e in context.evidence_candidates}
    loci = {e.locus for e in context.evidence_candidates}
    assert ids == {"E01", "E02"}
    assert loci == {"bg:2.47", "bg:12.11"}
    assert context.provenance["promoted_supplementary_evidence_ids"] == ["E02"]


def test_prepare_script_context_records_revalidation_failure_on_hash_mismatch():
    r1, raw1 = _fake_get_verse_receipt(receipt_id="R01", locus="bg:2.47", mcp_message_id=101)
    bad = dict(r1)
    bad["content_sha256"] = "0" * 64
    evidence_doc = _fixture("gita")
    context = prepare_script_context(
        evidence_doc,
        receipts_index={"receipts": [bad]},
        receipt_blobs={"R01": raw1},
        target_seconds_override=90,
    )
    failures = context.provenance["revalidation_failures"]
    assert any("raw bytes do not match receipt hash" in item for item in failures)


def test_prepare_script_context_excludes_failed_revalidated_evidence():
    r1, raw1 = _fake_get_verse_receipt(receipt_id="R01", locus="bg:2.47", mcp_message_id=101)
    r2, raw2 = _fake_get_verse_receipt(receipt_id="R02", locus="bg:12.11", mcp_message_id=102)
    bad_hash = dict(r1)
    bad_hash["content_sha256"] = "0" * 64
    evidence_doc = {
        "episode_id": str(uuid.uuid4()),
        "scriptwriter_handoff": {
            "original_question": "How can we act without attachment to results?",
            "topic": "How can we act without attachment to results?",
            "angle": "Karma Yoga for beginners",
            "target_seconds": 75,
            "readiness": "partial_budget_limited",
            "essential_missing_claims": [],
            "nonessential_gaps": [],
            "questions": [],
            "claim_to_evidence": [],
        },
        "evidence": [
            {
                "evidence_id": "E01",
                "receipt_id": "R01",
                "locus": "bg:2.47",
                "work": "Bhagavad Gītā",
                "speaker": "Śrī Kṛṣṇa",
                "original_text": "कर्मण्येवाधिकारस्ते मा फलेषु कदाचन ।",
                "original_text_iast": "karmaṇyevādhikāraste mā phaleṣu kadācana |",
                "english_translation": (
                    "Thy right is to work only; but never to the fruits thereof."
                ),
                "translator": "Swami Swarupananda",
                "translation_alignment": "verse",
                "translation_status": "auto",
                "source_url": "https://visvarupa.pages.dev/explore/bhagavad-gita/read/2?v=bg:2.47",
                "original_text_source": "The Gita Initiative: gita/gita",
                "original_text_license": "Unlicense",
                "translation_license": "Public domain (published 1909)",
                "verification_status": "verified_quote",
                "narrative_role_hint": "central teaching",
            }
        ],
        "supplementary_retrieved_passages": [
            {
                "receipt_id": "R02",
                "locus": "bg:12.11",
                "book": "Bhagavad Gītā",
                "label": "Bhagavad Gītā 12.11",
                "translation": "If thou art unable to do even this...",
                "source_url": "https://visvarupa.pages.dev/explore/bhagavad-gita/read/12?v=bg:12.11",
                "status": "supplementary_successful_receipt_requires_canonical_evidence_validation",
            }
        ],
    }
    context = prepare_script_context(
        evidence_doc,
        receipts_index={"receipts": [bad_hash, r2]},
        receipt_blobs={"R01": raw1, "R02": raw2},
        target_seconds_override=90,
    )
    loci = {row.locus for row in context.evidence_candidates}
    assert "bg:2.47" not in loci
    assert "bg:12.11" in loci
    rejected = context.provenance["revalidation_rejected_evidence"]
    assert rejected and rejected[0]["evidence_id"] == "E01"
    assert rejected[0]["locus"] == "bg:2.47"


def test_validate_script_draft_rejects_unknown_evidence():
    katha = prepare_script_context(_fixture("katha"))
    draft = _base_draft(
        question=katha.episode.question,
        target_seconds=katha.episode.target_seconds,
        evidence_id="E99",
    )
    issues = validate_script_draft(draft, katha)
    assert any(i.severity == "fatal" and i.code == "unknown_support_evidence" for i in issues)


def test_validate_script_draft_rejects_non_exact_quote_excerpt():
    katha = prepare_script_context(_fixture("katha"))
    evidence_id = katha.evidence_candidates[0].evidence_id
    draft = _base_draft(katha.episode.question, katha.episode.target_seconds, evidence_id)
    beat = draft.story_beats[1]
    beat.quote_reveal = QuoteReveal(
        evidence_id=evidence_id,
        display="english_only",
        spoken_quote=True,
        translation_excerpt_spec=QuoteExcerptSpec(exact_substring="not in translation"),
        desired_hold_seconds=8,
    )
    issues = validate_script_draft(draft, katha)
    assert any(i.code == "excerpt_not_exact_substring" and i.severity == "fatal" for i in issues)


def test_validate_script_draft_warns_when_timing_window_is_missed():
    katha = prepare_script_context(_fixture("katha"), target_seconds_override=240)
    evidence_id = katha.evidence_candidates[0].evidence_id
    draft = _base_draft(katha.episode.question, katha.episode.target_seconds, evidence_id)
    issues = validate_script_draft(draft, katha)
    codes = {i.code for i in issues if i.severity == "warning"}
    assert "duration_outside_target_window" in codes
    assert "spoken_words_outside_target_window" in codes


def test_validate_script_draft_flags_over_180s_for_review():
    gita = prepare_script_context(_fixture("gita"))
    evidence_id = gita.evidence_candidates[0].evidence_id
    draft = _base_draft(gita.episode.question, gita.episode.target_seconds, evidence_id)
    long_narration = " ".join(["calm"] * 200)
    draft.story_beats[1].narration = long_narration
    draft.story_beats[2].narration = long_narration
    issues = validate_script_draft(draft, gita)
    codes = {i.code for i in issues if i.severity == "warning"}
    assert "duration_requires_human_review" in codes


def test_validate_script_draft_requires_question_and_target_consistency():
    gita = prepare_script_context(_fixture("gita"))
    evidence_id = gita.evidence_candidates[0].evidence_id
    draft = _base_draft("Different question", gita.episode.target_seconds + 5, evidence_id)
    issues = validate_script_draft(draft, gita)
    codes = {i.code for i in issues if i.severity == "fatal"}
    assert "central_question_mismatch" in codes
    assert "target_seconds_mismatch" in codes


def test_validate_allows_uncited_connective_tissue():
    katha = prepare_script_context(_fixture("katha"))
    evidence_id = katha.evidence_candidates[0].evidence_id
    draft = _base_draft(katha.episode.question, katha.episode.target_seconds, evidence_id)
    draft.story_beats[2].support_evidence_ids = []
    issues = validate_script_draft(draft, katha)
    assert not any(
        i.code == "narration_missing_support" and i.message.startswith("B03") for i in issues
    )


async def test_scriptwriter_generates_hydrated_gita_draft():
    gita = prepare_script_context(_fixture("gita"))
    evidence_id = gita.evidence_candidates[0].evidence_id
    scripted = _base_draft(gita.episode.question, gita.episode.target_seconds, evidence_id)
    scripted = scripted.model_copy(
        update={"open_gaps": list(gita.coverage.essential_missing_claims)}
    )
    writer = Scriptwriter(ScriptedLanguageModel([scripted_json(scripted.model_dump(mode="json"))]))
    result = await writer.write(gita)
    assert result.draft.readiness == "draft_for_review"
    assert result.draft.open_gaps == gita.coverage.essential_missing_claims
    hydrated = hydrate_script_quotes(result.draft, gita)
    beat = hydrated["story_beats"][1]
    assert beat["hydrated_quote"]["evidence_id"] == evidence_id
    assert beat["hydrated_quote"]["receipt_id"]
    assert beat["hydrated_quote"]["translation_alignment"] == "verse"
    assert result.hydrated_script["canonical_spoken_sequence"]["spoken_words_estimate"] > 0


async def test_scriptwriter_normalizes_noncanonical_beat_ids_without_retry():
    gita = prepare_script_context(_fixture("gita"))
    evidence_id = gita.evidence_candidates[0].evidence_id
    payload = _base_draft(
        gita.episode.question,
        gita.episode.target_seconds,
        evidence_id,
    ).model_dump(mode="json")
    payload["open_gaps"] = list(gita.coverage.essential_missing_claims)
    payload["story_beats"][0]["beat_id"] = "hook1"
    payload["story_beats"][1]["beat_id"] = "beat1"
    payload["story_beats"][2]["beat_id"] = "end"
    writer = Scriptwriter(ScriptedLanguageModel([scripted_json(payload)]), max_attempts=1)
    result = await writer.write(gita)
    assert [b.beat_id for b in result.draft.story_beats] == ["B01", "B02", "B03"]
    assert result.attempt_records[0]["beat_ids_normalized"] is True


async def test_scriptwriter_keeps_valid_long_draft_without_retry():
    gita = prepare_script_context(_fixture("gita"))
    evidence_id = gita.evidence_candidates[0].evidence_id
    draft = _base_draft(gita.episode.question, gita.episode.target_seconds, evidence_id)
    long_narration = " ".join(["calm"] * 200)
    draft.story_beats[1].narration = long_narration
    draft.story_beats[2].narration = long_narration
    draft = draft.model_copy(update={"open_gaps": list(gita.coverage.essential_missing_claims)})
    writer = Scriptwriter(
        ScriptedLanguageModel([scripted_json(draft.model_dump(mode="json"))]),
        max_attempts=3,
    )
    result = await writer.write(gita)
    codes = {issue.code for issue in result.issues if issue.severity == "warning"}
    assert result.attempts == 1
    assert "duration_requires_human_review" in codes


def test_hydration_deduplicates_spoken_quotes_in_canonical_sequence():
    katha = prepare_script_context(_fixture("katha"))
    evidence_id = katha.evidence_candidates[0].evidence_id
    draft = _base_draft(katha.episode.question, katha.episode.target_seconds, evidence_id)
    draft.story_beats[1].quote_reveal = QuoteReveal(
        evidence_id=evidence_id,
        display="english_only",
        spoken_quote=True,
        translation_excerpt_spec="full",
        desired_hold_seconds=12,
    )
    draft.story_beats[2].quote_reveal = QuoteReveal(
        evidence_id=evidence_id,
        display="english_only",
        spoken_quote=True,
        translation_excerpt_spec="full",
        desired_hold_seconds=8,
    )
    issues = validate_script_draft(draft, katha)
    assert any(i.code == "duplicate_spoken_quote_removed" for i in issues)
    hydrated = hydrate_script_quotes(draft, katha)
    quote_segments = [
        row
        for row in hydrated["canonical_spoken_sequence"]["segments"]
        if row.get("kind") == "spoken_quote"
    ]
    assert len(quote_segments) == 1
    assert hydrated["story_beats"][2]["hydrated_quote"]["spoken_quote_deduplicated"] is True


def test_hydration_avoids_same_beat_narration_quote_duplication():
    katha = prepare_script_context(_fixture("katha"))
    evidence_id = katha.evidence_candidates[0].evidence_id
    quote_text = katha.evidence_candidates[0].english_translation or ""
    draft = _base_draft(katha.episode.question, katha.episode.target_seconds, evidence_id)
    draft.story_beats[
        1
    ].narration = f'Nachiketas hears it directly: "{quote_text}" and sits with that challenge.'
    draft.story_beats[1].quote_reveal = QuoteReveal(
        evidence_id=evidence_id,
        display="english_only",
        spoken_quote=True,
        translation_excerpt_spec="full",
        desired_hold_seconds=12,
    )
    hydrated = hydrate_script_quotes(draft, katha)
    quote_segments = [
        row
        for row in hydrated["canonical_spoken_sequence"]["segments"]
        if row.get("kind") == "spoken_quote"
    ]
    assert not quote_segments
    assert hydrated["story_beats"][1]["hydrated_quote"]["spoken_quote_deduplicated"] is True


async def test_scriptwriter_requires_essential_gaps_from_context():
    gita = prepare_script_context(_fixture("gita"))
    evidence_id = gita.evidence_candidates[0].evidence_id
    scripted = _base_draft(gita.episode.question, gita.episode.target_seconds, evidence_id)
    writer = Scriptwriter(
        ScriptedLanguageModel([scripted_json(scripted.model_dump(mode="json"))]), max_attempts=1
    )
    with pytest.raises(ScriptwriterFailed):
        await writer.write(gita)


async def test_persist_scriptwriter_outputs(tmp_path):
    katha = prepare_script_context(_fixture("katha"))
    evidence_id = katha.evidence_candidates[0].evidence_id
    draft = _base_draft(katha.episode.question, katha.episode.target_seconds, evidence_id)
    writer = Scriptwriter(ScriptedLanguageModel([scripted_json(draft.model_dump(mode="json"))]))
    result = await writer.write(katha)

    store = LocalArtifactStore(tmp_path)
    episode_id = str(uuid.uuid4())
    keys = await persist_scriptwriter_result(
        store,
        episode_id,
        1,
        1,
        result,
        run_metadata={"mode": "offline-scripted"},
    )

    script_json = await get_json(store, keys["script_json"])
    report_json = await get_json(store, keys["script_report"])
    attempts_json = await get_json(store, keys["script_attempts"])
    assert script_json["title"] == "Draft title"
    assert report_json["attempts"] == 1
    assert report_json["spoken_words_estimate"] > 0
    assert attempts_json["attempts"]
    assert keys["script_markdown"] == revision_key(
        episode_id, 1, "attempts", "script-01", "script.md"
    )


@pytest.mark.parametrize("fixture", ["gita", "katha"])
def test_anticipation_hook_and_payoff_are_valid_on_current_fixtures(fixture):
    context = prepare_script_context(_fixture(fixture))
    draft = _base_draft(
        context.episode.question,
        context.episode.target_seconds,
        context.evidence_candidates[0].evidence_id,
    )
    draft.open_gaps = list(context.coverage.essential_missing_claims)
    assert not [i for i in validate_script_draft(draft, context) if i.severity == "fatal"]
    hydrated = hydrate_script_quotes(draft, context)
    assert hydrated["canonical_spoken_sequence"]["segments"][0] == {
        "beat_id": "B01",
        "kind": "narration",
        "text": draft.story_beats[0].narration,
    }


@pytest.mark.parametrize(
    "mutation,code",
    [
        ("context_first", "anticipation_hook_missing"),
        ("long_words", "anticipation_hook_too_long"),
        ("long_duration", "anticipation_hook_too_long"),
        ("long_pause", "anticipation_hook_too_long"),
        ("quote_reveal", "anticipation_hook_quote"),
        ("fake_quote", "anticipation_hook_quote"),
        ("no_payoff", "anticipation_payoff_missing"),
    ],
)
def test_anticipation_contract_rejects_invalid_draft(mutation, code):
    context = prepare_script_context(_fixture("gita"))
    draft = _base_draft(
        context.episode.question,
        context.episode.target_seconds,
        context.evidence_candidates[0].evidence_id,
    )
    opening = draft.story_beats[0]
    if mutation == "context_first":
        opening.function = "context"
    elif mutation == "long_words":
        opening.narration = " ".join(["word"] * 19)
    elif mutation == "long_duration":
        opening.estimated_seconds = 10
    elif mutation == "long_pause":
        opening.audio_intent.pause_after_ms = 501
    elif mutation == "quote_reveal":
        opening.quote_reveal = draft.story_beats[1].quote_reveal
    elif mutation == "fake_quote":
        opening.narration = 'The scripture says "a made up quote".'
    elif mutation == "no_payoff":
        draft.story_beats[1].narration_kind = "connective_tissue"
    assert any(
        i.code == code and i.severity == "fatal" for i in validate_script_draft(draft, context)
    )


async def test_invalid_opening_is_repaired_before_review():
    context = prepare_script_context(_fixture("katha"))
    draft = _base_draft(
        context.episode.question,
        context.episode.target_seconds,
        context.evidence_candidates[0].evidence_id,
    )
    draft.open_gaps = list(context.coverage.essential_missing_claims)
    bad = draft.model_copy(deep=True)
    bad.story_beats[0].function = "context"
    writer = Scriptwriter(
        ScriptedLanguageModel(
            [
                scripted_json(bad.model_dump(mode="json")),
                scripted_json(draft.model_dump(mode="json")),
            ]
        ),
        max_attempts=2,
    )
    result = await writer.write(context)
    assert result.attempts == 2
    assert result.attempt_records[0]["fatal_issues"][0]["code"] == "anticipation_hook_missing"
    assert result.draft.story_beats[0].function == "hook"
