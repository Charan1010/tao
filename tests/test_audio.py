from __future__ import annotations

import io
import json
import wave
from pathlib import Path
from typing import Any

import pytest

from backend.agents.audio import (
    AudioFailed,
    build_audio_direction,
    build_audio_timeline,
    compile_audio_ssml,
    persist_audio_failure,
    prepare_audio_context,
    run_audio_pipeline,
)
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json
from backend.providers.azure_speech import (
    ShotSynthesisPlan,
    SpeechEvent,
    SpeechSynthesisError,
    SpeechSynthesisOutput,
)
from backend.storage.local import LocalArtifactStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "docs" / "Tao_M5" / "fixtures"


def _fixture(name: str) -> dict[str, Any]:
    base = FIXTURES / name
    return {
        "script_json_path": base / "script.json",
        "script_context_path": base / "script_context.json",
        "script_report_path": base / "script_report.json",
        "storyboard_json_path": base / "storyboard.json",
        "storyboard_context_path": base / "storyboard_context.json",
        "storyboard_report_path": base / "storyboard_report.json",
    }


def _episode_and_revision(name: str) -> tuple[str, int]:
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
    row = manifest["episodes"][name]
    return str(row["episode_id"]), int(str(row["revision"]))


def _context(name: str):
    row = _fixture(name)
    episode_id, revision = _episode_and_revision(name)
    return prepare_audio_context(
        script_json_bytes=row["script_json_path"].read_bytes(),
        script_context=json.loads(row["script_context_path"].read_text(encoding="utf-8")),
        script_report=json.loads(row["script_report_path"].read_text(encoding="utf-8")),
        storyboard_context=json.loads(row["storyboard_context_path"].read_text(encoding="utf-8")),
        storyboard=json.loads(row["storyboard_json_path"].read_text(encoding="utf-8")),
        storyboard_report=json.loads(row["storyboard_report_path"].read_text(encoding="utf-8")),
        source={"mode": "fixture", "episode_id": episode_id, "revision": revision},
    )


def _silent_wav_bytes(*, sample_rate_hz: int, total_samples: int) -> bytes:
    with io.BytesIO() as buffer:
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(sample_rate_hz)
            wav.writeframes(b"\x00" * total_samples * 2)
        return buffer.getvalue()


def test_prepare_audio_context_preserves_m3_fields_and_shot_contract():
    context = _context("gita")
    assert context.beats[0].function
    assert context.beats[0].purpose
    assert context.beats[0].narration_kind
    assert context.shots[0].speech_seconds_estimate > 0
    assert context.shots[1].requested_quote_hold_ms == 0
    assert context.shots[2].verse_overlay is not None


def test_prepare_audio_context_rejects_source_script_sha_mismatch(tmp_path):
    row = _fixture("gita")
    broken = json.loads(row["storyboard_context_path"].read_text(encoding="utf-8"))
    broken["source"]["source_script_sha256"] = "0" * 64
    fake_context = tmp_path / "storyboard_context.json"
    fake_context.write_text(json.dumps(broken), encoding="utf-8")
    episode_id, revision = _episode_and_revision("gita")
    with pytest.raises(AudioFailed, match="source_script_sha256"):
        prepare_audio_context(
            script_json_bytes=row["script_json_path"].read_bytes(),
            script_context=json.loads(row["script_context_path"].read_text(encoding="utf-8")),
            script_report=json.loads(row["script_report_path"].read_text(encoding="utf-8")),
            storyboard_context=json.loads(fake_context.read_text(encoding="utf-8")),
            storyboard=json.loads(row["storyboard_json_path"].read_text(encoding="utf-8")),
            storyboard_report=json.loads(row["storyboard_report_path"].read_text(encoding="utf-8")),
            source={"mode": "fixture", "episode_id": episode_id, "revision": revision},
        )


def test_compile_audio_ssml_keeps_expressive_controls_and_pronunciation_markup():
    context = _context("katha")
    direction = build_audio_direction(context)
    ssml, _ = compile_audio_ssml(context=context, direction=direction)
    assert "<mstts:express-as" in ssml
    assert "styledegree=" in ssml
    assert "contour=" in ssml
    assert "<sub alias=" in ssml
    assert "shot:S001:speech_end" in ssml
    assert 'xmlns="http://www.w3.org/2001/10/synthesis"' in ssml


def test_compile_audio_ssml_avoids_adjacent_shot_and_span_start_duplicates():
    context = _context("gita")
    direction = build_audio_direction(context)
    ssml, _ = compile_audio_ssml(context=context, direction=direction)
    assert 'mark="shot:S001:start" /><bookmark mark="span:V001:start"' not in ssml


def test_timeline_assigns_leading_silence_to_first_shot_and_preserves_overlay():
    context = _context("gita")
    direction = build_audio_direction(context)
    ssml, _ = compile_audio_ssml(context=context, direction=direction)
    sample_rate = 24_000
    events: list[dict[str, Any]] = []
    starts = [1200 + i * 20_000 for i in range(len(context.shots))]
    for shot, sample in zip(context.shots, starts, strict=True):
        events.append(
            {
                "mark": f"shot:{shot.shot_id}:start",
                "audio_offset_ticks": int(round(sample / sample_rate * 10_000_000)),
            }
        )
        events.append(
            {
                "mark": f"shot:{shot.shot_id}:speech_end",
                "audio_offset_ticks": int(round((sample + 10_000) / sample_rate * 10_000_000)),
            }
        )
    total_samples = starts[-1] + 20_000
    timeline = build_audio_timeline(
        context=context,
        direction=direction,
        ssml_text=ssml,
        wav_relative_path="attempts/audio-01/narration.wav",
        wav_sha256="a" * 64,
        sample_rate_hz=sample_rate,
        channels=1,
        sample_width_bytes=2,
        total_samples=total_samples,
        bookmark_events=events,
        word_events=[],
        mode="live",
        synthetic=False,
    )
    assert timeline["status"] == "ready"
    first = timeline["shots"][0]
    assert first["start_sample"] == 0
    assert first["start_marker_sample"] == 1200
    assert first["verse_overlay"] is None
    assert any("Leading silence attached" in row for row in timeline["warnings"])


def test_timeline_falls_back_to_first_span_start_when_shot_start_is_missing():
    context = _context("gita")
    direction = build_audio_direction(context)
    ssml, _ = compile_audio_ssml(context=context, direction=direction)
    sample_rate = 24_000
    bookmark_events: list[dict[str, Any]] = []
    first_span_by_shot: dict[str, str] = {}
    for span in direction.performance_spans:
        first_span_by_shot.setdefault(span.shot_id, span.span_id)
    starts = [1200 + i * 20_000 for i in range(len(context.shots))]
    for shot, sample in zip(context.shots, starts, strict=True):
        span_id = first_span_by_shot[shot.shot_id]
        bookmark_events.append(
            {
                "mark": f"span:{span_id}:start",
                "audio_offset_ticks": int(round(sample / sample_rate * 10_000_000)),
            }
        )
        bookmark_events.append(
            {
                "mark": f"shot:{shot.shot_id}:speech_end",
                "audio_offset_ticks": int(round((sample + 10_000) / sample_rate * 10_000_000)),
            }
        )
    timeline = build_audio_timeline(
        context=context,
        direction=direction,
        ssml_text=ssml,
        wav_relative_path="attempts/audio-01/narration.wav",
        wav_sha256="b" * 64,
        sample_rate_hz=sample_rate,
        channels=1,
        sample_width_bytes=2,
        total_samples=starts[-1] + 20_000,
        bookmark_events=bookmark_events,
        word_events=[],
        mode="live",
        synthetic=False,
    )
    assert timeline["status"] == "ready"
    assert not timeline["diagnostics"]["missing_required_start_bookmarks"]
    assert timeline["diagnostics"]["shot_start_marker_fallbacks"]


async def test_run_audio_pipeline_surfaces_provider_diagnostics_and_preserves_partial():
    class _FailingSynth:
        async def synthesize(
            self, *, ssml: str, shot_plans: list[ShotSynthesisPlan], output_wav_path=None
        ):
            del ssml, shot_plans, output_wav_path
            raise SpeechSynthesisError(
                "Azure Speech synthesis failed",
                diagnostics={"result_reason": "Canceled", "error_code": "ServiceError"},
            )

    episode_id, revision = _episode_and_revision("gita")
    with pytest.raises(AudioFailed, match="Azure Speech synthesis failed") as exc:
        await run_audio_pipeline(
            episode_id=episode_id,
            revision=revision,
            synthesizer=_FailingSynth(),
            voice="en-IN-NeerjaNeural",
            **_fixture("gita"),
        )
    assert exc.value.partial_result["ssml"]
    assert exc.value.diagnostics["provider_diagnostics"]["result_reason"] == "Canceled"


async def test_persist_audio_failure_writes_ssml_wav_and_event_diagnostics(tmp_path):
    store = LocalArtifactStore(tmp_path)
    keys = await persist_audio_failure(
        store,
        episode_id="2a002002-f531-454a-9e23-5c430c187efa",
        revision=1,
        attempt=1,
        partial_result={
            "context": {"source": {"mode": "fixture"}, "shots": []},
            "direction": {"voice": "en-IN-NeerjaNeural"},
            "ssml": "<speak>test</speak>",
            "wav_bytes": _silent_wav_bytes(sample_rate_hz=24_000, total_samples=2_400),
            "speech_events": [{"event_type": "bookmark", "marker_id": "shot:S001:start"}],
        },
        error_message="Audio timeline validation failed",
        diagnostics={"missing_required_start_bookmarks": ["shot:S002:start"]},
    )
    assert "narration_ssml" in keys
    assert "narration_wav" in keys
    assert "speech_events" in keys
    report = json.loads((await store.get_bytes(keys["audio_report"])).decode("utf-8"))
    assert report["status"] == "failed"


async def test_run_audio_pipeline_uses_measured_word_events_for_captions():
    class _MockSynth:
        async def synthesize(
            self, *, ssml: str, shot_plans: list[ShotSynthesisPlan], output_wav_path=None
        ):
            del output_wav_path
            assert "<mstts:express-as" in ssml
            assert "<sub alias=" in ssml
            sample_rate = 24_000
            starts = [1200 + i * 20_000 for i in range(len(shot_plans))]
            events: list[SpeechEvent] = []
            for idx, shot in enumerate(shot_plans):
                start = starts[idx]
                events.append(
                    SpeechEvent(
                        event_type="bookmark",
                        marker_id=f"shot:{shot.shot_id}:start",
                        offset_ticks=int(round(start / sample_rate * 10_000_000)),
                        duration_ticks=None,
                    )
                )
                speech_end = start + 10_000
                events.append(
                    SpeechEvent(
                        event_type="bookmark",
                        marker_id=f"shot:{shot.shot_id}:speech_end",
                        offset_ticks=int(round(speech_end / sample_rate * 10_000_000)),
                        duration_ticks=None,
                    )
                )
                events.append(
                    SpeechEvent(
                        event_type="word_boundary",
                        marker_id=None,
                        offset_ticks=int(round((start + 500) / sample_rate * 10_000_000)),
                        duration_ticks=2_000_000,
                        text=f"w{idx}",
                        text_offset=idx,
                        word_length=2,
                        boundary_type="Word",
                    )
                )
            total_samples = starts[-1] + 20_000
            wav_bytes = _silent_wav_bytes(sample_rate_hz=sample_rate, total_samples=total_samples)
            return SpeechSynthesisOutput(
                wav_bytes=wav_bytes,
                sample_rate_hz=sample_rate,
                channels=1,
                sample_width_bytes=2,
                events=events,
                provider="azure-speech",
                voice="en-IN-NeerjaNeural",
                character_count=123,
            )

    episode_id, revision = _episode_and_revision("katha")
    result = await run_audio_pipeline(
        episode_id=episode_id,
        revision=revision,
        synthesizer=_MockSynth(),
        voice="en-IN-NeerjaNeural",
        **_fixture("katha"),
    )
    timeline = result["timeline"]
    assert timeline["synthetic"] is False
    assert timeline["captions_available"] is True
    assert timeline["words"][0]["text"].startswith("w")


async def test_run_audio_pipeline_llm_mode_applies_scripted_direction():
    payload_capture: dict[str, Any] = {}

    def _respond(messages, tools):  # type: ignore[no-untyped-def]
        del tools
        payload = json.loads(messages[-1]["content"])
        payload_capture["request"] = payload
        rows = []
        for idx, span in enumerate(payload["ordered_spans"]):
            rows.append(
                {
                    "span_id": span["span_id"],
                    "intent": "Warm human pacing for this meaning-driven line",
                    "style": "empathetic" if idx == 0 else None,
                    "styledegree": 1.0 if idx == 0 else None,
                    "rate_pct": 1 if idx == 0 else 0,
                    "pitch_st": 0.2 if idx == 0 else 0.0,
                    "range_pct": 10 if idx == 0 else 6,
                    "volume_pct": 0,
                    "contour": [{"position_pct": 35, "pitch_delta_st": 0.4}] if idx == 0 else [],
                    "additional_pause_after_ms": 0,
                    "reason": "Keeps emotional arc without changing text",
                }
            )
        return scripted_json({"spans": rows})

    llm = ScriptedLanguageModel([_respond])

    class _MockSynth:
        async def synthesize(
            self, *, ssml: str, shot_plans: list[ShotSynthesisPlan], output_wav_path=None
        ):
            del output_wav_path
            assert "<mstts:express-as" in ssml
            sample_rate = 24_000
            starts = [1200 + i * 20_000 for i in range(len(shot_plans))]
            events: list[SpeechEvent] = []
            for idx, shot in enumerate(shot_plans):
                start = starts[idx]
                events.append(
                    SpeechEvent(
                        event_type="bookmark",
                        marker_id=f"shot:{shot.shot_id}:start",
                        offset_ticks=int(round(start / sample_rate * 10_000_000)),
                        duration_ticks=None,
                    )
                )
                events.append(
                    SpeechEvent(
                        event_type="bookmark",
                        marker_id=f"shot:{shot.shot_id}:speech_end",
                        offset_ticks=int(round((start + 10_000) / sample_rate * 10_000_000)),
                        duration_ticks=None,
                    )
                )
            total_samples = starts[-1] + 20_000
            wav_bytes = _silent_wav_bytes(sample_rate_hz=sample_rate, total_samples=total_samples)
            return SpeechSynthesisOutput(
                wav_bytes=wav_bytes,
                sample_rate_hz=sample_rate,
                channels=1,
                sample_width_bytes=2,
                events=events,
                provider="azure-speech",
                voice="en-IN-NeerjaNeural",
                character_count=200,
            )

    episode_id, revision = _episode_and_revision("gita")
    result = await run_audio_pipeline(
        episode_id=episode_id,
        revision=revision,
        synthesizer=_MockSynth(),
        voice="en-IN-NeerjaNeural",
        director_mode="llm",
        llm=llm,
        **_fixture("gita"),
    )
    assert result["direction"]["mode"] == "llm"
    assert result["direction_report"]["mode_applied"] == "llm"
    first_span = payload_capture["request"]["ordered_spans"][0]
    assert first_span["kind"] == first_span["canonical_segment"]["kind"]
    assert "support_evidence_ids" in first_span["beat"]
    assert "claims" in first_span["beat"]
    assert "quote_reveal" in first_span["beat"]
    assert "pronunciation_notes" in first_span["beat"]
    assert "framing" in first_span["shot"]
    assert "motion" in first_span["shot"]
    assert "transition" in first_span["shot"]
    assert "hold_reason" in first_span["shot"]
    assert "asset" in first_span["shot"]


async def test_run_audio_pipeline_llm_invalid_draft_fails_before_speech():
    called = {"count": 0}
    llm = ScriptedLanguageModel(
        [
            scripted_json(
                {
                    "spans": [
                        {
                            "span_id": "BAD",
                            "intent": "Invalid span",
                            "style": None,
                            "styledegree": None,
                            "rate_pct": 0,
                            "pitch_st": 0.0,
                            "range_pct": 0,
                            "volume_pct": 0,
                            "contour": [],
                            "additional_pause_after_ms": 0,
                            "reason": "bad",
                        }
                    ]
                }
            )
        ]
    )

    class _MockSynth:
        async def synthesize(self, *, ssml: str, shot_plans, output_wav_path=None):
            del ssml, shot_plans, output_wav_path
            called["count"] += 1
            raise AssertionError("synthesize should not be called")

    episode_id, revision = _episode_and_revision("gita")
    with pytest.raises(AudioFailed, match="LLM voice direction failed before synthesis"):
        await run_audio_pipeline(
            episode_id=episode_id,
            revision=revision,
            synthesizer=_MockSynth(),
            voice="en-US-AriaNeural",
            director_mode="llm",
            llm=llm,
            **_fixture("gita"),
        )
    assert called["count"] == 0
