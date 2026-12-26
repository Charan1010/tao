from __future__ import annotations

import io
import json
import wave
from pathlib import Path

import pytest

from backend.agents.audio import (
    AudioFailed,
    build_audio_timeline,
    build_ssml,
    persist_audio_failure,
    prepare_audio_context,
    run_audio_pipeline,
)
from backend.providers.azure_speech import ShotSynthesisPlan, SpeechEvent, SpeechSynthesisError
from backend.storage.local import LocalArtifactStore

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


def _silent_wav_bytes(*, sample_rate_hz: int = 24_000, seconds: float = 1.0) -> bytes:
    frames = int(round(sample_rate_hz * seconds))
    with io.BytesIO() as buffer:
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(sample_rate_hz)
            wav.writeframes(b"\x00" * frames * 2)
        return buffer.getvalue()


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


async def test_run_audio_pipeline_exposes_synthesis_diagnostics_in_audiofailed():
    class _FailingSynth:
        async def synthesize(
            self,
            *,
            ssml: str,
            shot_plans: list[ShotSynthesisPlan],
            output_wav_path=None,
        ):
            del ssml, shot_plans, output_wav_path
            raise SpeechSynthesisError(
                "Azure Speech synthesis failed",
                diagnostics={
                    "result_reason": "Canceled",
                    "error_code": "ServiceError",
                },
            )

    episode_id, revision = _episode_and_revision("gita")
    with pytest.raises(AudioFailed, match="Azure Speech synthesis failed") as exc_info:
        await run_audio_pipeline(
            episode_id=episode_id,
            revision=revision,
            synthesizer=_FailingSynth(),
            **_paths("gita"),
        )
    assert exc_info.value.partial_result["ssml"]
    assert exc_info.value.diagnostics["provider_diagnostics"]["result_reason"] == "Canceled"


async def test_persist_audio_failure_writes_ssml_and_diagnostics(tmp_path):
    store = LocalArtifactStore(tmp_path)
    keys = await persist_audio_failure(
        store,
        episode_id="2a002002-f531-454a-9e23-5c430c187efa",
        revision=1,
        attempt=1,
        partial_result={
            "context": {"source": {"mode": "fixture"}, "shot_plans": []},
            "direction": {"voice": "en-IN-NeerjaNeural"},
            "ssml": "<speak>test</speak>",
            "wav_bytes": _silent_wav_bytes(seconds=0.1),
            "speech_events": [{"event_type": "bookmark", "marker_id": "shot:S001:start"}],
        },
        error_message="Azure Speech synthesis failed",
        diagnostics={"result_reason": "Canceled"},
        run_metadata={"source": {"mode": "fixture"}},
    )
    assert "narration_ssml" in keys
    diagnostics = json.loads((await store.get_bytes(keys["audio_diagnostics"])).decode("utf-8"))
    assert diagnostics["diagnostics"]["result_reason"] == "Canceled"
    report = json.loads((await store.get_bytes(keys["audio_report"])).decode("utf-8"))
    assert report["status"] == "failed"
    assert "narration_wav" in keys
    assert "speech_events" in keys


def test_timeline_missing_final_speech_end_is_nonfatal_with_warning():
    episode_id, revision = _episode_and_revision("gita")
    context = prepare_audio_context(
        episode_id=episode_id,
        revision=revision,
        **_paths("gita"),
    )
    sample_rate = 24_000
    spacing = 20_000
    events: list[SpeechEvent] = []
    for idx, shot in enumerate(context.shot_plans):
        shot_id = shot["shot_id"]
        start = idx * spacing
        events.append(
            SpeechEvent(
                event_type="bookmark",
                marker_id=f"shot:{shot_id}:start",
                offset_ticks=int(round((start / sample_rate) * 10_000_000)),
                duration_ticks=None,
            )
        )
        if shot_id != "S008":
            speech_end = start + int(spacing * 0.7)
            events.append(
                SpeechEvent(
                    event_type="bookmark",
                    marker_id=f"shot:{shot_id}:speech_end",
                    offset_ticks=int(round((speech_end / sample_rate) * 10_000_000)),
                    duration_ticks=None,
                )
            )
    total_samples = len(context.shot_plans) * spacing
    timeline = build_audio_timeline(
        context=context,
        speech_events=events,
        sample_rate_hz=sample_rate,
        total_samples=total_samples,
        wav_sha256="0" * 64,
        voice="en-IN-NeerjaNeural",
        provider="azure-speech",
    )
    final_shot = next(shot for shot in timeline["shots"] if shot["shot_id"] == "S008")
    assert final_shot["speech_end_sample"] is None
    assert any(
        "Missing optional speech_end bookmark for shot S008" in w for w in timeline["warnings"]
    )
    final_units = [unit for unit in timeline["units"] if unit["shot_id"] == "S008"]
    assert final_units and all(unit["start_sample"] is None for unit in final_units)


def test_timeline_missing_middle_speech_end_is_nonfatal_and_preserves_coverage():
    episode_id, revision = _episode_and_revision("katha")
    context = prepare_audio_context(
        episode_id=episode_id,
        revision=revision,
        **_paths("katha"),
    )
    sample_rate = 24_000
    spacing = 12_000
    events: list[SpeechEvent] = []
    for idx, shot in enumerate(context.shot_plans):
        shot_id = shot["shot_id"]
        start = idx * spacing
        events.append(
            SpeechEvent(
                event_type="bookmark",
                marker_id=f"shot:{shot_id}:start",
                offset_ticks=int(round((start / sample_rate) * 10_000_000)),
                duration_ticks=None,
            )
        )
        if shot_id != "S006":
            speech_end = start + int(spacing * 0.65)
            events.append(
                SpeechEvent(
                    event_type="bookmark",
                    marker_id=f"shot:{shot_id}:speech_end",
                    offset_ticks=int(round((speech_end / sample_rate) * 10_000_000)),
                    duration_ticks=None,
                )
            )
    total_samples = len(context.shot_plans) * spacing
    timeline = build_audio_timeline(
        context=context,
        speech_events=events,
        sample_rate_hz=sample_rate,
        total_samples=total_samples,
        wav_sha256="0" * 64,
        voice="en-IN-NeerjaNeural",
        provider="azure-speech",
    )
    shot_s006 = next(shot for shot in timeline["shots"] if shot["shot_id"] == "S006")
    shot_s007 = next(shot for shot in timeline["shots"] if shot["shot_id"] == "S007")
    assert shot_s006["end_sample"] == shot_s007["start_sample"]
    assert shot_s006["speech_end_sample"] is None
    assert any(
        "Missing optional speech_end bookmark for shot S006" in w for w in timeline["warnings"]
    )
    s006_units = [unit for unit in timeline["units"] if unit["shot_id"] == "S006"]
    assert s006_units and all(
        unit["timing_source"] == "unknown_missing_shot_speech_end" for unit in s006_units
    )


def test_timeline_missing_required_start_fails_without_fabrication():
    episode_id, revision = _episode_and_revision("katha")
    context = prepare_audio_context(
        episode_id=episode_id,
        revision=revision,
        **_paths("katha"),
    )
    sample_rate = 24_000
    spacing = 12_000
    events: list[SpeechEvent] = []
    for idx, shot in enumerate(context.shot_plans):
        shot_id = shot["shot_id"]
        if shot_id == "S007":
            continue
        start = idx * spacing
        events.append(
            SpeechEvent(
                event_type="bookmark",
                marker_id=f"shot:{shot_id}:start",
                offset_ticks=int(round((start / sample_rate) * 10_000_000)),
                duration_ticks=None,
            )
        )
    total_samples = len(context.shot_plans) * spacing
    with pytest.raises(
        AudioFailed, match="Missing required start bookmark for shot S007"
    ) as exc_info:
        build_audio_timeline(
            context=context,
            speech_events=events,
            sample_rate_hz=sample_rate,
            total_samples=total_samples,
            wav_sha256="0" * 64,
            voice="en-IN-NeerjaNeural",
            provider="azure-speech",
        )
    assert "S007" in exc_info.value.diagnostics["missing_start_bookmark_shot_ids"]
