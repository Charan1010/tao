from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from backend.agents.scriptwriter import (
    AudioIntent,
    BeatClaim,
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
                narration="A recognisable situation starts the question.",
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
                estimated_seconds=10,
            ),
            StoryBeat(
                beat_id="B02",
                function="verse_reveal",
                purpose="Reveal the primary supporting verse.",
                narration="A grounded interpretation introduces the source verse.",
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
                    desired_hold_seconds=8,
                ),
                visual_intent=VisualIntent(
                    family="verse_card",
                    description="Dark quote card with attribution.",
                    mood="stillness",
                    motif="paper texture",
                ),
                audio_intent=AudioIntent(delivery="clear", pause_after_ms=600),
                estimated_seconds=14,
            ),
        ],
        open_gaps=[],
        editorial_notes="",
    )


def test_prepare_script_context_preserves_fixture_content():
    gita = prepare_script_context(_fixture("gita"))
    assert gita.episode.target_seconds == 75
    assert len(gita.evidence_candidates) == 5
    assert len(gita.supplementary_context) == 1
    assert len(gita.graph_context) >= 1
    assert gita.coverage.readiness == "partial_budget_limited"
    assert gita.coverage.essential_missing_claims
    assert all(row.evidence_id.startswith("E") for row in gita.evidence_candidates)


def test_validate_script_draft_rejects_unknown_evidence():
    katha = prepare_script_context(_fixture("katha"))
    draft = _base_draft(
        question=katha.episode.question,
        target_seconds=katha.episode.target_seconds,
        evidence_id="E99",
    )
    issues = validate_script_draft(draft, katha)
    assert any(i.severity == "fatal" and i.code == "unknown_support_evidence" for i in issues)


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
    assert beat["hydrated_quote"]["english_translation"]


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
    keys = await persist_scriptwriter_result(store, episode_id, 1, 1, result)

    script_json = await get_json(store, keys["script_json"])
    report_json = await get_json(store, keys["script_report"])
    assert script_json["title"] == "Draft title"
    assert report_json["attempts"] == 1
    assert keys["script_markdown"] == revision_key(
        episode_id, 1, "attempts", "script-01", "script.md"
    )
