from __future__ import annotations

import json
import uuid
from pathlib import Path

from backend.agents.storyboard import (
    STORYBOARD_DRAFT_SCHEMA,
    STORYBOARD_SYSTEM,
    StoryboardDraft,
    StoryboardPlanner,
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


async def test_storyboard_accepts_over_180_warning_without_retry():
    context = _context("katha")
    payload = _valid_payload(context)
    for shot in payload["shots"][:8]:
        shot["extra_hold_seconds"] = 5.0
        shot["hold_reason"] = "Readability hold for contemplative pacing."
    planner = StoryboardPlanner(ScriptedLanguageModel([scripted_json(payload)]), max_attempts=3)
    result = await planner.create(context)
    warning_codes = {item.code for item in result.issues if item.severity == "warning"}
    assert result.attempts == 1
    assert "duration_requires_human_review" in warning_codes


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
    assert report_json["attempts"] == 1
    assert attempts_json["attempts"]
    assert keys["storyboard_markdown"] == revision_key(
        episode_id, 1, "attempts", "storyboard-01", "storyboard.md"
    )
