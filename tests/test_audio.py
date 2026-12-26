from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.agents.audio import (
    AudioFailed,
    build_ssml,
    prepare_audio_context,
    run_audio_pipeline,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "docs" / "Tao_M5" / "fixtures"


def _paths(family: str) -> dict[str, Path]:
    base = FIXTURES / family
    return {
        "script_json_path": base / "script.json",
        "script_context_path": base / "script_context.json",
        "script_report_path": base / "script_report.json",
        "storyboard_json_path": base / "storyboard.json",
        "storyboard_context_path": base / "storyboard_context.json",
        "storyboard_report_path": base / "storyboard_report.json",
    }


def _episode_and_revision(family: str) -> tuple[str, int]:
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
    row = manifest["episodes"][family]
    return str(row["episode_id"]), int(str(row["revision"]))


def test_prepare_audio_context_accepts_fixture_and_preserves_m3_context():
    episode_id, revision = _episode_and_revision("gita")
    context = prepare_audio_context(
        episode_id=episode_id,
        revision=revision,
        **_paths("gita"),
    )
    assert context.script["story_beats"]
    first_beat = context.script["story_beats"][0]
    assert first_beat["function"]
    assert first_beat["purpose"]
    assert first_beat["narration_kind"]
    assert context.shot_plans
    assert context.shot_plans[0]["speech_text"] == context.shot_plans[0]["speech_text"].strip()


def test_prepare_audio_context_rejects_source_script_sha_mismatch(tmp_path):
    episode_id, revision = _episode_and_revision("gita")
    paths = _paths("gita")
    storyboard_context = json.loads(paths["storyboard_context_path"].read_text(encoding="utf-8"))
    storyboard_context["source"]["source_script_sha256"] = "0" * 64
    fake_context = tmp_path / "storyboard_context.json"
    fake_context.write_text(json.dumps(storyboard_context), encoding="utf-8")
    with pytest.raises(AudioFailed, match="hash mismatch"):
        prepare_audio_context(
            episode_id=episode_id,
            revision=revision,
            script_json_path=paths["script_json_path"],
            script_context_path=paths["script_context_path"],
            script_report_path=paths["script_report_path"],
            storyboard_json_path=paths["storyboard_json_path"],
            storyboard_context_path=fake_context,
            storyboard_report_path=paths["storyboard_report_path"],
        )


def test_build_ssml_escapes_reserved_characters():
    episode_id, revision = _episode_and_revision("gita")
    context = prepare_audio_context(
        episode_id=episode_id,
        revision=revision,
        **_paths("gita"),
    )
    context.shot_plans[0]["speech_text"] = 'A & B < C > D "quote"'
    direction = {"shot_directions": [], "voice": "en-IN-NeerjaNeural"}
    ssml = build_ssml(context=context, direction=direction, voice="en-IN-NeerjaNeural")
    assert 'A &amp; B &lt; C &gt; D "quote"' in ssml


async def test_run_audio_pipeline_fixture_produces_measured_contiguous_timeline():
    episode_id, revision = _episode_and_revision("katha")
    result = await run_audio_pipeline(
        episode_id=episode_id,
        revision=revision,
        **_paths("katha"),
    )
    timeline = result["timeline"]
    assert timeline["status"] == "ready"
    assert timeline["synthetic"] is True
    shots = timeline["shots"]
    assert shots
    assert shots[0]["start_sample"] == 0
    assert shots[-1]["end_sample"] == timeline["audio"]["total_samples"]
    for left, right in zip(shots, shots[1:], strict=False):
        assert left["end_sample"] == right["start_sample"]


def test_repeated_quote_overlay_hold_counted_once_per_beat():
    episode_id, revision = _episode_and_revision("katha")
    context = prepare_audio_context(
        episode_id=episode_id,
        revision=revision,
        **_paths("katha"),
    )
    per_beat_positive_holds: dict[str, int] = {}
    for shot in context.shot_plans:
        if shot["quote_hold_seconds"] > 0:
            beat_id = shot["beat_id"]
            per_beat_positive_holds[beat_id] = per_beat_positive_holds.get(beat_id, 0) + 1
    assert all(count == 1 for count in per_beat_positive_holds.values())
