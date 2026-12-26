from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from backend.agents.audio import (
    AudioFailed,
    build_audio_direction,
    build_audio_timeline,
    compile_audio_ssml,
    persist_audio_result,
    prepare_audio_context,
)
from backend.storage.interface import get_json, revision_key
from backend.storage.local import LocalArtifactStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "docs" / "Tao_M5" / "fixtures"


def _fixture(name: str) -> dict[str, object]:
    base = FIXTURES / name
    script_bytes = (base / "script.json").read_bytes()
    return {
        "script_bytes": script_bytes,
        "script_context": json.loads((base / "script_context.json").read_text(encoding="utf-8")),
        "script_report": json.loads((base / "script_report.json").read_text(encoding="utf-8")),
        "storyboard_context": json.loads(
            (base / "storyboard_context.json").read_text(encoding="utf-8")
        ),
        "storyboard": json.loads((base / "storyboard.json").read_text(encoding="utf-8")),
        "storyboard_report": json.loads(
            (base / "storyboard_report.json").read_text(encoding="utf-8")
        ),
        "source": {
            "mode": "fixture",
            "m3_run_id": "51839237702",
            "m4_run_id": "51860709263",
            "m3_artifact_path": str(base),
            "m4_artifact_path": str(base),
        },
    }


def _context(name: str):
    row = _fixture(name)
    return prepare_audio_context(
        script_json_bytes=row["script_bytes"],
        script_context=row["script_context"],
        script_report=row["script_report"],
        storyboard_context=row["storyboard_context"],
        storyboard=row["storyboard"],
        storyboard_report=row["storyboard_report"],
        source=row["source"],
    )


def test_prepare_audio_context_preserves_links_and_exact_text():
    context = _context("gita")
    assert context.voice == "en-IN-NeerjaNeural"
    assert context.shots[0].shot_id == "S001"
    assert context.shots[1].requested_extra_hold_ms == 8000
    assert context.beats[0].function == "hook"
    assert context.beats[1].narration_kind == "connective_tissue"
    assert context.shots[0].narration_text_exact.startswith("Imagine dedicating yourself")


def test_prepare_audio_context_rejects_mismatched_sha():
    row = _fixture("gita")
    broken = dict(row["storyboard_context"])
    broken_source = dict(broken["source"])
    broken_source["source_script_sha256"] = "0" * 64
    broken["source"] = broken_source
    with pytest.raises(AudioFailed, match="source_script_sha256"):
        prepare_audio_context(
            script_json_bytes=row["script_bytes"],
            script_context=row["script_context"],
            script_report=row["script_report"],
            storyboard_context=broken,
            storyboard=row["storyboard"],
            storyboard_report=row["storyboard_report"],
            source=row["source"],
        )


def test_build_audio_direction_applies_meaningful_variation_and_pronunciation():
    context = _context("katha")
    direction = build_audio_direction(context)
    intents = {row.intent for row in direction.performance_spans}
    assert "hook" in intents
    assert "spoken_quote" in intents
    assert "closing" in intents
    quote_spans = [row for row in direction.performance_spans if row.intent == "spoken_quote"]
    assert quote_spans
    assert all(row.effective_rate_pct == -8 for row in quote_spans)
    pronunciation_spans = [row for row in direction.performance_spans if row.pronunciation]
    assert any("Śreyas" in row.text for row in pronunciation_spans)
    assert any(
        note.term.lower() == "śreyas" for row in pronunciation_spans for note in row.pronunciation
    )


def test_compile_audio_ssml_preserves_exact_text_and_handles_unsupported_style():
    context = _context("gita")
    direction = build_audio_direction(
        context,
        voice_capabilities={"voice": context.voice, "locale": "en-IN", "styles": []},
    )
    ssml, warnings = compile_audio_ssml(context=context, direction=direction)
    assert "<mstts:express-as" not in ssml
    assert "shot:S001:start" in ssml
    assert "Imagine dedicating yourself fully to a task" in ssml
    assert any("style dropped" in row for row in direction.warnings)
    assert warnings == []
    assert ssml.count('time="8000ms"') == 1


def test_build_audio_timeline_reports_missing_required_bookmarks():
    context = _context("gita")
    direction = build_audio_direction(context)
    ssml, _ = compile_audio_ssml(context=context, direction=direction)
    timeline = build_audio_timeline(
        context=context,
        ssml_text=ssml,
        wav_relative_path="attempts/audio-01/narration.wav",
        wav_sha256="a" * 64,
        sample_rate_hz=24_000,
        channels=1,
        sample_width_bytes=2,
        total_samples=240_000,
        bookmark_events=[],
        word_events=[],
    )
    assert timeline["status"] == "incomplete"
    assert any("Missing required bookmark" in row for row in timeline["warnings"])


def test_build_audio_timeline_measured_ranges_are_contiguous():
    context = _context("gita")
    direction = build_audio_direction(context)
    ssml, _ = compile_audio_ssml(context=context, direction=direction)
    start_samples = [0, 60_000, 84_000, 132_000, 168_000, 192_000, 216_000, 228_000]
    events = []
    for shot, sample in zip(context.shots, start_samples, strict=True):
        events.append(
            {
                "mark": f"shot:{shot.shot_id}:start",
                "audio_offset_ticks": int(sample / 24000 * 10_000_000),
            }
        )
        events.append(
            {
                "mark": f"shot:{shot.shot_id}:end",
                "audio_offset_ticks": int((sample + 20000) / 24000 * 10_000_000),
            }
        )
    timeline = build_audio_timeline(
        context=context,
        ssml_text=ssml,
        wav_relative_path="attempts/audio-01/narration.wav",
        wav_sha256="b" * 64,
        sample_rate_hz=24_000,
        channels=1,
        sample_width_bytes=2,
        total_samples=240_000,
        bookmark_events=events,
        word_events=[
            {
                "text": "Imagine",
                "text_offset": 0,
                "word_length": 7,
                "audio_offset_ticks": 0,
                "duration_ticks": 8_000_000,
                "boundary_type": "Word",
            }
        ],
    )
    assert timeline["status"] == "ready"
    assert timeline["shots"][0]["start_sample"] == 0
    assert timeline["shots"][-1]["end_sample"] == 240_000
    assert timeline["words"][0]["end_source"] == "measured_duration"


async def test_persist_audio_result_writes_expected_artifacts(tmp_path):
    context = _context("gita")
    direction = build_audio_direction(context)
    ssml, _ = compile_audio_ssml(context=context, direction=direction)
    events = [{"mark": "shot:S001:start", "audio_offset_ticks": 0}]
    timeline = build_audio_timeline(
        context=context,
        ssml_text=ssml,
        wav_relative_path="attempts/audio-01/narration.wav",
        wav_sha256="c" * 64,
        sample_rate_hz=24_000,
        channels=1,
        sample_width_bytes=2,
        total_samples=24_000,
        bookmark_events=events,
        word_events=[],
    )
    store = LocalArtifactStore(tmp_path)
    episode_id = str(uuid.uuid4())
    keys = await persist_audio_result(
        store,
        episode_id,
        1,
        1,
        context=context,
        direction=direction,
        ssml_text=ssml,
        timeline=timeline,
        speech_events={"bookmarks": events, "words": []},
        run_metadata={"mode": "offline-fixture"},
    )
    report = await get_json(store, keys["audio_report"])
    assert report["voice"] == "en-IN-NeerjaNeural"
    assert keys["audio_markdown"] == revision_key(episode_id, 1, "attempts", "audio-01", "audio.md")
