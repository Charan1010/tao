from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from backend.agents.storyboard import (
    STORYBOARD_DRAFT_SCHEMA,
    STORYBOARD_SYSTEM,
    StoryboardDraft,
    StoryboardFailed,
    StoryboardPlanner,
    _segment_separators,
    persist_storyboard_result,
    prepare_storyboard_context,
    validate_storyboard_draft,
)
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json
from backend.storage.interface import get_json, revision_key
from backend.storage.local import LocalArtifactStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "docs" / "Tao_M4" / "fixtures"


def _fixture(name: str) -> tuple[bytes, dict, dict]:
    base = FIXTURES / name
    return (
        (base / "script.json").read_bytes(),
        json.loads((base / "script_context.json").read_text(encoding="utf-8")),
        json.loads((base / "script_report.json").read_text(encoding="utf-8")),
    )


def _context(name: str, aspect_ratio: str = "9:16"):
    script_bytes, script_context, script_report = _fixture(name)
    return prepare_storyboard_context(
        script_json_bytes=script_bytes,
        script_context=script_context,
        script_report=script_report,
        source={
            "mode": "fixture",
            "m3_run_id": "51839237702",
            "m3_artifact_name": "fixtures",
            "m3_artifact_path": str(FIXTURES / name),
        },
        aspect_ratio=aspect_ratio,  # type: ignore[arg-type]
    )


def _valid_payload(context) -> dict:
    units_by_beat: dict[str, list[str]] = {}
    for unit in context.units:
        units_by_beat.setdefault(unit.beat_id, []).append(unit.unit_id)
    assets = []
    shots = []
    asset_idx = 1
    for idx, beat in enumerate(context.beats, start=1):
        unit_ids = units_by_beat[beat.beat_id]
        if beat.quote_reveal:
            asset_id = None
            overlay = {
                "evidence_id": beat.quote_reveal.evidence_id,
                "display_mode": beat.quote_reveal.display_mode,
                "layout": "sequential_cards"
                if beat.quote_reveal.display_mode == "sanskrit_then_english"
                else "dark_card",
                "reading_intent": "Keep exact verse payload and attribution readable.",
            }
        else:
            asset_id = f"A{asset_idx:03d}"
            overlay = None
            assets.append(
                {
                    "asset_id": asset_id,
                    "image_prompt": "Vertical still, calm composition, no text or logos.",
                    "continuity_note": "Reuse visual motif across related beats.",
                }
            )
            asset_idx += 1
        shots.append(
            {
                "shot_id": f"S{idx:03d}",
                "unit_ids": unit_ids,
                "visual_role": "verse_card" if beat.quote_reveal else "reflection",
                "asset_id": asset_id,
                "framing": "Portrait-safe center composition.",
                "motion": "static",
                "transition": "cut",
                "audio_intent": {
                    "delivery": "calm and clear",
                    "ambience": "light ambience",
                    "music": "optional sparse bed",
                },
                "verse_overlay": overlay,
                "extra_hold_seconds": 0.0,
                "hold_reason": None,
            }
        )
    return {
        "schema_version": "1",
        "aspect_ratio": context.profile.aspect_ratio,
        "treatment": {
            "concept": "Grounded reflective progression through one dilemma and one source turn.",
            "palette": "Muted earth and indigo.",
            "lighting": "Soft to warm natural progression.",
            "continuity": "Single recurring motif with restrained variation.",
            "mood": "Reflective and lucid.",
            "soundscape": "Narration-forward with gentle ambience.",
        },
        "assets": assets,
        "shots": shots,
        "editorial_notes": ["Fixture-valid deterministic board for tests."],
    }


def test_storyboard_prompt_and_schema_loaded_from_docs():
    assert "Approved narration is immutable." in STORYBOARD_SYSTEM
    assert "Output strict JSON only." in STORYBOARD_SYSTEM
    assert len(STORYBOARD_SYSTEM) > 2_500
    assert STORYBOARD_DRAFT_SCHEMA["title"] == "Tao M4 Director Storyboard Draft"


def test_prepare_storyboard_context_builds_deterministic_units():
    context = _context("gita")
    assert context.profile.aspect_ratio == "9:16"
    assert context.units[0].unit_id == "U001"
    assert context.units[-1].unit_id.startswith("U")
    canonical_segments = context.canonical_spoken_sequence["segments"]
    for idx, segment in enumerate(canonical_segments):
        units = [u for u in context.units if u.parent_segment_index == idx]
        reconstructed = "".join(u.text for u in units)
        assert reconstructed == segment["text"]
    assert context.source["source_script_sha256"]
    budget = context.source["advisory_shot_budget"]
    assert budget["min_shots"] <= budget["target_shots"] <= budget["max_shots"]


def test_prepare_storyboard_context_rejects_quote_evidence_mismatch():
    script_bytes, script_context, script_report = _fixture("gita")
    script_doc = json.loads(script_bytes)
    for beat in script_doc["story_beats"]:
        if beat.get("quote_reveal"):
            beat["hydrated_quote"]["translator"] = "Wrong Translator"
            break
    with pytest.raises(StoryboardFailed, match="hydrated translator mismatch"):
        prepare_storyboard_context(
            script_json_bytes=json.dumps(script_doc, ensure_ascii=False).encode("utf-8"),
            script_context=script_context,
            script_report=script_report,
            source={
                "mode": "fixture",
                "m3_run_id": "51839237702",
                "m3_artifact_name": "fixtures",
                "m3_artifact_path": str(FIXTURES / "gita"),
            },
            aspect_ratio="9:16",
        )


def test_prepare_storyboard_context_splits_long_narration_clause_level():
    script_bytes, script_context, script_report = _fixture("gita")
    script_doc = json.loads(script_bytes)
    long_line = (
        "When outcomes feel uncertain, we keep acting with care, and we steady our attention, "
        "because reflective discipline can sustain effort, while fear and excitement pass, "
        "and the work itself remains the right place for our focus."
    )
    target_beat = script_doc["story_beats"][0]["beat_id"]
    script_doc["story_beats"][0]["narration"] = long_line
    for segment in script_doc["canonical_spoken_sequence"]["segments"]:
        if segment["beat_id"] == target_beat and segment["kind"] == "narration":
            segment["text"] = long_line
            break
    context = prepare_storyboard_context(
        script_json_bytes=json.dumps(script_doc, ensure_ascii=False).encode("utf-8"),
        script_context=script_context,
        script_report=script_report,
        source={
            "mode": "fixture",
            "m3_run_id": "51839237702",
            "m3_artifact_name": "fixtures",
            "m3_artifact_path": str(FIXTURES / "gita"),
        },
        aspect_ratio="9:16",
    )
    beat_units = [u for u in context.units if u.beat_id == target_beat and u.kind == "narration"]
    assert len(beat_units) >= 2
    assert "".join(u.text for u in beat_units) == long_line


def test_validate_storyboard_rejects_out_of_order_units():
    context = _context("gita")
    payload = _valid_payload(context)
    payload["shots"][0]["unit_ids"] = list(reversed(payload["shots"][0]["unit_ids"]))
    draft = StoryboardDraft.model_validate(payload)
    issues = validate_storyboard_draft(draft, context)
    fatal_codes = {item.code for item in issues if item.severity == "fatal"}
    assert "non_contiguous_units_in_shot" in fatal_codes
    assert "unit_coverage_mismatch" in fatal_codes


def test_validate_storyboard_rejects_wrong_quote_display_mode():
    context = _context("gita")
    payload = _valid_payload(context)
    for shot in payload["shots"]:
        if shot["verse_overlay"] is not None:
            shot["verse_overlay"]["display_mode"] = "english_only"
            break
    draft = StoryboardDraft.model_validate(payload)
    issues = validate_storyboard_draft(draft, context)
    assert any(
        item.code == "verse_overlay_wrong_display_mode" and item.severity == "fatal"
        for item in issues
    )


def test_validate_storyboard_rejects_asset_prompt_legible_text():
    context = _context("gita")
    payload = _valid_payload(context)
    payload["assets"][0]["image_prompt"] = "Ancient manuscript with legible Sanskrit calligraphy."
    draft = StoryboardDraft.model_validate(payload)
    issues = validate_storyboard_draft(draft, context)
    assert any(
        item.code == "asset_prompt_requests_legible_text" and item.severity == "warning"
        for item in issues
    )


def test_validate_storyboard_allows_text_prohibition_prompt():
    context = _context("gita")
    payload = _valid_payload(context)
    payload["assets"][0]["image_prompt"] = (
        "Temple backdrop with text-free stone texture, no legible text or lettering."
    )
    draft = StoryboardDraft.model_validate(payload)
    issues = validate_storyboard_draft(draft, context)
    assert not any(item.code == "asset_prompt_requests_legible_text" for item in issues)


def test_validate_storyboard_rejects_gold_lettering_request():
    context = _context("gita")
    payload = _valid_payload(context)
    payload["assets"][0]["image_prompt"] = "Sanskrit verse in gold lettering over parchment."
    draft = StoryboardDraft.model_validate(payload)
    issues = validate_storyboard_draft(draft, context)
    assert any(
        item.code == "asset_prompt_requests_legible_text" and item.severity == "warning"
        for item in issues
    )


def test_validate_storyboard_warns_on_live_run_script_translation_prompt():
    context = _context("katha")
    payload = _valid_payload(context)
    payload["assets"][0]["image_prompt"] = (
        "Closeup of an ancient Indian manuscript page showing delicate Sanskrit script "
        "and faint English translation side by side"
    )
    draft = StoryboardDraft.model_validate(payload)
    issues = validate_storyboard_draft(draft, context)
    assert any(
        item.code == "asset_prompt_requests_legible_text" and item.severity == "warning"
        for item in issues
    )


def test_validate_storyboard_allows_blank_verse_card_background_phrase():
    context = _context("katha")
    payload = _valid_payload(context)
    payload["assets"][0]["image_prompt"] = (
        "The card is blank of any legible writing or text, allowing for clear Sanskrit "
        "and English verse overlays."
    )
    draft = StoryboardDraft.model_validate(payload)
    issues = validate_storyboard_draft(draft, context)
    assert not any(item.code == "asset_prompt_requests_legible_text" for item in issues)


async def test_storyboard_planner_repairs_structural_failure_once():
    context = _context("katha")
    broken = _valid_payload(context)
    broken["shots"][0]["unit_ids"] = ["U999"]
    valid = _valid_payload(context)
    planner = StoryboardPlanner(
        ScriptedLanguageModel([scripted_json(broken), scripted_json(valid)]),
        max_attempts=3,
    )
    result = await planner.create(context)
    assert result.attempts == 2
    assert result.attempt_records[0]["fatal_issues"]
    assert result.storyboard["profile"]["aspect_ratio"] == "9:16"


async def test_storyboard_failure_message_not_stale_when_fatal():
    context = _context("gita")
    payload = _valid_payload(context)
    for shot in payload["shots"]:
        if shot["verse_overlay"] is not None:
            shot["verse_overlay"]["display_mode"] = "english_only"
            break
    planner = StoryboardPlanner(ScriptedLanguageModel([scripted_json(payload)]), max_attempts=1)
    with pytest.raises(StoryboardFailed, match="requires sanskrit_then_english"):
        await planner.create(context)


async def test_storyboard_accepts_over_180_warning_without_retry():
    context = _context("katha")
    payload = _valid_payload(context)
    for shot in payload["shots"][:8]:
        shot["extra_hold_seconds"] = 8.0
        shot["hold_reason"] = "Readability hold for contemplative pacing."
    planner = StoryboardPlanner(ScriptedLanguageModel([scripted_json(payload)]), max_attempts=3)
    result = await planner.create(context)
    warning_codes = {item.code for item in result.issues if item.severity == "warning"}
    assert result.attempts == 1
    assert "duration_requires_human_review" in warning_codes
    assert "extra_hold_exceeds_advisory" in warning_codes


async def test_storyboard_text_request_warning_does_not_trigger_retry():
    context = _context("katha")
    payload = _valid_payload(context)
    payload["assets"][0]["image_prompt"] = (
        "Closeup of an ancient Indian manuscript page showing delicate Sanskrit script "
        "and faint English translation side by side"
    )
    planner = StoryboardPlanner(ScriptedLanguageModel([scripted_json(payload)]), max_attempts=3)
    result = await planner.create(context)
    warning_codes = {item.code for item in result.issues if item.severity == "warning"}
    assert result.attempts == 1
    assert "asset_prompt_requests_legible_text" in warning_codes


async def test_storyboard_accepts_empty_hold_reason_when_extra_hold_zero():
    context = _context("gita")
    payload = _valid_payload(context)
    payload["shots"][0]["extra_hold_seconds"] = 0.0
    payload["shots"][0]["hold_reason"] = ""
    planner = StoryboardPlanner(ScriptedLanguageModel([scripted_json(payload)]), max_attempts=3)
    result = await planner.create(context)
    assert result.attempts == 1
    assert result.storyboard["shots"][0]["hold_reason"] is None


async def test_storyboard_preserves_long_treatment_concept_without_retry():
    context = _context("katha")
    payload = _valid_payload(context)
    long_concept = " ".join(["philosophical continuity through lived practice"] * 60)
    payload["treatment"]["concept"] = long_concept
    planner = StoryboardPlanner(ScriptedLanguageModel([scripted_json(payload)]), max_attempts=3)
    result = await planner.create(context)
    assert result.attempts == 1
    assert result.storyboard["treatment"]["concept"] == long_concept


def test_validate_storyboard_requires_at_least_one_quote_overlay_per_quote_beat():
    context = _context("gita")
    payload = _valid_payload(context)
    for shot in payload["shots"]:
        if shot["verse_overlay"] is not None:
            shot["verse_overlay"] = None
            break
    draft = StoryboardDraft.model_validate(payload)
    issues = validate_storyboard_draft(draft, context)
    assert any(
        item.code == "quote_overlay_count_mismatch" and item.severity == "fatal" for item in issues
    )


async def test_storyboard_allows_repeated_quote_overlay_and_counts_hold_once():
    context = _context("gita")
    payload = _valid_payload(context)
    quote_index = next(
        i for i, shot in enumerate(payload["shots"]) if shot["verse_overlay"] is not None
    )
    quote_shot = payload["shots"][quote_index]
    unit_ids = quote_shot["unit_ids"]
    if len(unit_ids) < 2:
        pytest.skip("fixture quote shot has fewer than two timing units")
    split_at = max(1, len(unit_ids) // 2)
    first_units = unit_ids[:split_at]
    second_units = unit_ids[split_at:]
    if not second_units:
        second_units = first_units[-1:]
        first_units = first_units[:-1]
    first_shot = dict(quote_shot)
    second_shot = dict(quote_shot)
    first_shot["unit_ids"] = first_units
    second_shot["unit_ids"] = second_units
    payload["shots"][quote_index : quote_index + 1] = [first_shot, second_shot]
    for idx, shot in enumerate(payload["shots"], start=1):
        shot["shot_id"] = f"S{idx:03d}"
    planner = StoryboardPlanner(ScriptedLanguageModel([scripted_json(payload)]), max_attempts=3)
    result = await planner.create(context)
    assert result.attempts == 1
    warning_codes = {item.code for item in result.issues if item.severity == "warning"}
    assert "quote_overlay_repeated" in warning_codes
    quote_beat_id = first_shot["unit_ids"][0]
    beat_for_unit = {unit.unit_id: unit.beat_id for unit in context.units}
    quote_beat = beat_for_unit[quote_beat_id]
    quote_hold_sum = sum(
        shot["timing_estimate"]["quote_hold_seconds"]
        for shot in result.storyboard["shots"]
        if shot["beat_id"] == quote_beat
    )
    quote_context = next(
        beat.quote_reveal
        for beat in context.beats
        if beat.beat_id == quote_beat and beat.quote_reveal is not None
    )
    expected_hold = 0.0 if quote_context.spoken_quote else float(quote_context.desired_hold_seconds)
    assert quote_hold_sum == pytest.approx(float(expected_hold), rel=0, abs=1e-6)


async def test_storyboard_planner_normalizes_short_asset_ids_without_retry():
    context = _context("gita")
    payload = _valid_payload(context)
    for idx, asset in enumerate(payload["assets"], start=1):
        short_id = f"A{idx:02d}"
        asset["asset_id"] = short_id
    for shot in payload["shots"]:
        if shot["asset_id"]:
            shot["asset_id"] = shot["asset_id"].replace("A0", "A", 1)
    planner = StoryboardPlanner(ScriptedLanguageModel([scripted_json(payload)]), max_attempts=3)
    result = await planner.create(context)
    assert result.attempts == 1
    assert all(asset["asset_id"].startswith("A0") for asset in result.storyboard["assets"])


async def test_storyboard_narration_join_preserves_segment_boundaries_in_both_examples():
    for fixture_name in ("gita", "katha"):
        context = _context(fixture_name)
        payload = _valid_payload(context)
        planner = StoryboardPlanner(ScriptedLanguageModel([scripted_json(payload)]), max_attempts=1)
        result = await planner.create(context)
        units_by_id = {row.unit_id: row for row in context.units}
        segment_texts = [row["text"] for row in context.canonical_spoken_sequence["segments"]]
        separators = _segment_separators(
            segment_texts, context.canonical_spoken_sequence["spoken_text"]
        )
        unit_order = {row.unit_id: idx for idx, row in enumerate(context.units)}
        for shot in result.storyboard["shots"]:
            ordered_unit_ids = sorted(shot["unit_ids"], key=lambda uid: unit_order[uid])
            expected_parts: list[str] = []
            prev_segment_index: int | None = None
            for unit_id in ordered_unit_ids:
                unit = units_by_id[unit_id]
                if (
                    prev_segment_index is not None
                    and unit.parent_segment_index != prev_segment_index
                ):
                    for gap_idx in range(prev_segment_index, unit.parent_segment_index):
                        expected_parts.append(separators.get(gap_idx, ""))
                expected_parts.append(
                    segment_texts[unit.parent_segment_index][unit.start_char : unit.end_char]
                )
                prev_segment_index = unit.parent_segment_index
            assert shot["narration_text_exact"] == "".join(expected_parts)


async def test_persist_storyboard_outputs(tmp_path):
    context = _context("gita")
    payload = _valid_payload(context)
    planner = StoryboardPlanner(ScriptedLanguageModel([scripted_json(payload)]), max_attempts=1)
    result = await planner.create(context)
    store = LocalArtifactStore(tmp_path)
    episode_id = str(uuid.uuid4())
    keys = await persist_storyboard_result(
        store,
        episode_id,
        1,
        1,
        result,
        run_metadata={"mode": "offline-fixture"},
    )
    storyboard_json = await get_json(store, keys["storyboard_json"])
    report_json = await get_json(store, keys["storyboard_report"])
    attempts_json = await get_json(store, keys["storyboard_attempts"])
    assert storyboard_json["profile"]["aspect_ratio"] == "9:16"
    assert storyboard_json["shots"][0]["narration_text_exact"]
    assert storyboard_json["source"]["script_readiness"]
    assert "script_open_gaps" in storyboard_json["source"]
    assert "Thy right is to work only;" in storyboard_json["shots"][1]["narration_text_exact"]
    quote_shot = next(
        shot for shot in storyboard_json["shots"] if shot["verse_overlay"] is not None
    )
    assert quote_shot["asset_id"] is None
    assert (
        quote_shot["verse_overlay"]["rendering_plan"]["compositor"] == "FFmpeg overlay composition"
    )
    assert quote_shot["verse_overlay"]["rendering_plan"]["stage"] == "m7_assembly"
    assert report_json["attempts"] == 1
    assert report_json["script_readiness"]
    assert "script_open_gaps" in report_json
    assert report_json["shot_count"] == len(storyboard_json["shots"])
    assert len(report_json["actual_shot_durations_seconds"]) == len(storyboard_json["shots"])
    assert attempts_json["attempts"]
    assert keys["storyboard_markdown"] == revision_key(
        episode_id, 1, "attempts", "storyboard-01", "storyboard.md"
    )


@pytest.mark.parametrize("fixture_name", ["gita", "katha"])
async def test_new_hook_keeps_first_approved_narration_in_storyboard(fixture_name):
    from backend.agents.scriptwriter import (
        ScriptDraft,
        hydrate_script_quotes,
        prepare_script_context,
    )
    from scripts.demo_scriptwriter import _fixture_path, _scripted_draft

    evidence = json.loads(_fixture_path(fixture_name).read_text(encoding="utf-8"))
    script_context = prepare_script_context(evidence)
    draft = ScriptDraft.model_validate(_scripted_draft(script_context))
    hydrated = hydrate_script_quotes(draft, script_context)
    context = prepare_storyboard_context(
        script_json_bytes=json.dumps(hydrated).encode(),
        script_context=script_context.model_dump(mode="json"),
        script_report={},
        source={},
    )
    assert context.beats[0].function == "hook"
    assert context.beats[0].purpose == draft.story_beats[0].purpose
    payload = _valid_payload(context)
    result = await StoryboardPlanner(
        ScriptedLanguageModel([scripted_json(payload)]), max_attempts=1
    ).create(context)
    assert result.storyboard["shots"][0]["narration_text_exact"] == draft.story_beats[0].narration
    assert result.storyboard["shots"][0]["unit_ids"][0] == context.units[0].unit_id
