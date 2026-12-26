from __future__ import annotations

import io
import json
import wave
from pathlib import Path
from typing import Any

import pytest

from backend.agents.audio import (
    AudioFailed,
    _voice_capabilities,
    build_audio_direction,
    build_audio_timeline,
    compile_audio_ssml,
    persist_audio_failure,
    prepare_audio_context,
    run_audio_pipeline,
)
from backend.agents.audio_director import _DIRECTION_CACHE, AudioDirectorFailed, LLMVoiceDirector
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


def test_voice_capabilities_trim_wrapped_neerja_voice():
    exact = _voice_capabilities("en-IN-NeerjaNeural", None)
    wrapped = _voice_capabilities("\ten-IN-NeerjaNeural  ", None)
    assert wrapped["voice"] == "en-IN-NeerjaNeural"
    assert set(["empathetic", "cheerful", "newscast"]).issubset(set(exact["styles"]))
    assert wrapped["styles"] == exact["styles"]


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
    _DIRECTION_CACHE.clear()
    payload_capture: dict[str, Any] = {}

    def _respond(messages, tools):  # type: ignore[no-untyped-def]
        del tools
        payload = json.loads(messages[-1]["content"])
        payload_capture["request"] = payload
        assert "research" in payload
        assert "beat_contexts" in payload
        assert "shot_contexts" in payload
        assert "canonical_segments" in payload
        rows = []
        for idx, span in enumerate(payload["ordered_spans"]):
            requested_pause = 800 if idx < 8 else 400
            rows.append(
                {
                    "span_id": span["span_id"],
                    "intent": "Warm human pacing for this meaning-driven line",
                    "style": "empathetic" if idx == 0 else None,
                    "styledegree": 1.0 if idx == 0 else (0.9 if idx == 1 else None),
                    "rate_pct": 1 if idx == 0 else 0,
                    "pitch_st": 0.2 if idx == 0 else 0.0,
                    "range_pct": 10 if idx == 0 else 6,
                    "volume_pct": 0,
                    "contour": [{"position_pct": 35, "pitch_delta_st": 0.4}] if idx == 0 else [],
                    "additional_pause_after_ms": requested_pause,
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
    request = payload_capture["request"]
    first_span = request["ordered_spans"][0]
    assert "canonical_segment" not in first_span
    assert "neighbor_prev" not in first_span
    assert "neighbor_next" not in first_span
    assert "previous_span_id" in first_span
    assert "next_span_id" in first_span
    beat_by_id = {row["beat_id"]: row["beat"] for row in request["beat_contexts"]}
    shot_by_id = {row["shot_id"]: row["shot"] for row in request["shot_contexts"]}
    segment_by_index = {row["index"]: row for row in request["canonical_segments"]}
    for row in request["ordered_spans"]:
        assert row["beat_id"] in beat_by_id
        assert row["shot_id"] in shot_by_id
        segment = segment_by_index[row["parent_segment_index"]]
        assert row["kind"] == segment["kind"]
        assert row["text"] == segment["text"][row["start_char"] : row["end_char"]]
        assert isinstance(row["additional_pause_allowed"], bool)
        assert row["max_additional_pause_ms"] in (0, 350)
    assert set(["framing", "motion", "transition", "hold_reason", "asset"]).issubset(
        set(shot_by_id[first_span["shot_id"]].keys())
    )
    assert set(["support_evidence_ids", "claims", "quote_reveal", "pronunciation_notes"]).issubset(
        set(beat_by_id[first_span["beat_id"]].keys())
    )

    spans = result["direction"]["performance_spans"]
    assert spans[1]["style"] is None
    assert spans[1]["styledegree"] is None
    total_optional_pause = sum(int(span["additional_pause_after_ms"]) for span in spans)
    assert total_optional_pause <= 2000
    shot_to_last_span: dict[str, str] = {}
    for span in spans:
        shot_to_last_span[span["shot_id"]] = span["span_id"]
    for span in spans:
        if shot_to_last_span[span["shot_id"]] == span["span_id"]:
            assert span["additional_pause_after_ms"] == 0
    payload_sizes = result["direction_report"]["payload_sizes"]
    assert payload_sizes["deduplicated_bytes"] < payload_sizes["legacy_bytes"]
    assert any(
        "pause_disallowed_for_shot_boundary_or_hold" in adj.get("reasons", [])
        for adj in result["direction_attempts"][0]["normalization_adjustments"]
    )
    assert any(
        "clamped_to_episode_budget" in adj.get("reasons", [])
        for adj in result["direction_attempts"][0]["normalization_adjustments"]
    )


async def test_run_audio_pipeline_llm_invalid_draft_fails_before_speech():
    _DIRECTION_CACHE.clear()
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


@pytest.mark.parametrize("fixture_name", ["gita", "katha"])
async def test_llm_payload_reference_links_preserve_context_fields(fixture_name: str):
    _DIRECTION_CACHE.clear()
    payload_capture: dict[str, Any] = {}

    def _respond(messages, tools):  # type: ignore[no-untyped-def]
        del tools
        payload = json.loads(messages[-1]["content"])
        payload_capture["request"] = payload
        rows = [
            {
                "span_id": row["span_id"],
                "intent": "Context-aware expressive direction that preserves immutable narration",
                "style": None,
                "styledegree": None,
                "rate_pct": 0,
                "pitch_st": 0.0,
                "range_pct": 0,
                "volume_pct": 0,
                "contour": [],
                "additional_pause_after_ms": 0,
                "reason": "Baseline expressive control for payload-link validation",
            }
            for row in payload["ordered_spans"]
        ]
        return scripted_json({"spans": rows})

    class _MockSynth:
        async def synthesize(
            self, *, ssml: str, shot_plans: list[ShotSynthesisPlan], output_wav_path=None
        ):
            del output_wav_path
            sample_rate = 24_000
            starts = [1200 + i * 18_000 for i in range(len(shot_plans))]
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
                        offset_ticks=int(round((start + 9000) / sample_rate * 10_000_000)),
                        duration_ticks=None,
                    )
                )
            total_samples = starts[-1] + 18_000
            return SpeechSynthesisOutput(
                wav_bytes=_silent_wav_bytes(
                    sample_rate_hz=sample_rate, total_samples=total_samples
                ),
                sample_rate_hz=sample_rate,
                channels=1,
                sample_width_bytes=2,
                events=events,
                provider="azure-speech",
                voice="en-IN-NeerjaNeural",
                character_count=200,
            )

    llm = ScriptedLanguageModel([_respond])
    episode_id, revision = _episode_and_revision(fixture_name)
    result = await run_audio_pipeline(
        episode_id=episode_id,
        revision=revision,
        synthesizer=_MockSynth(),
        voice="en-IN-NeerjaNeural",
        director_mode="llm",
        llm=llm,
        **_fixture(fixture_name),
    )
    request = payload_capture["request"]
    beats = {row["beat_id"]: row["beat"] for row in request["beat_contexts"]}
    shots = {row["shot_id"]: row["shot"] for row in request["shot_contexts"]}
    segments = {row["index"]: row for row in request["canonical_segments"]}
    for row in request["ordered_spans"]:
        assert row["beat_id"] in beats
        assert row["shot_id"] in shots
        assert row["parent_segment_index"] in segments
        segment_text = segments[row["parent_segment_index"]]["text"]
        assert segment_text[row["start_char"] : row["end_char"]] == row["text"]
        assert isinstance(row["additional_pause_allowed"], bool)
        assert row["max_additional_pause_ms"] in (0, 350)
    payload_sizes = result["direction_report"]["payload_sizes"]
    assert payload_sizes["deduplicated_bytes"] < payload_sizes["legacy_bytes"]


def _direction_test_rows(direction):
    return [
        {
            "span_id": span.span_id,
            "intent": "Natural delivery in the context of the story",
            "style": None,
            "styledegree": None,
            "rate_pct": idx % 5 - 2,
            "pitch_st": 0.2,
            "range_pct": 8,
            "volume_pct": 0,
            "contour": [],
            "additional_pause_after_ms": 300,
            "reason": "Use gentle pacing and retain the story's emotional arc",
        }
        for idx, span in enumerate(direction.performance_spans)
    ]


async def test_llm_repairs_only_missing_katha_span_with_full_context():
    _DIRECTION_CACHE.clear()
    context = _context("katha")
    base = build_audio_direction(context)
    assert len(base.performance_spans) == 20
    rows = _direction_test_rows(base)
    missing_id = "V005"
    expected = [row["span_id"] for row in rows]
    original = [row for row in rows if row["span_id"] != missing_id]
    missing = next(row for row in rows if row["span_id"] == missing_id)

    def repair(messages, tools):  # type: ignore[no-untyped-def]
        del tools
        payload = json.loads(messages[1]["content"])
        assert [row["span_id"] for row in payload["ordered_spans"]] == expected
        assert payload["research"]["evidence_candidates"]
        assert payload["beat_contexts"] and payload["shot_contexts"]
        assert "MISSING-SPAN REPAIR MODE" in messages[0]["content"]
        assert json.loads(messages[-2]["content"])["spans"] == original
        assert '["V005"]' in messages[-1]["content"]
        return scripted_json({"spans": [{**missing, "rate_pct": -7}]})

    llm = ScriptedLanguageModel([scripted_json({"spans": original}), repair])
    result = await LLMVoiceDirector().direct(context=context, base_direction=base, llm=llm)
    spans = result.direction.performance_spans
    assert [span.span_id for span in spans] == expected
    assert [span.text for span in spans] == [span.text for span in base.performance_spans]
    for span, row in zip(spans, rows, strict=True):
        assert span.effective_rate_pct == (-7 if span.span_id == missing_id else row["rate_pct"])
    assert sum(span.additional_pause_after_ms for span in spans) <= 2000
    assert len(llm.requests) == 2
    assert result.attempts[1]["repair_mode"] == "missing_spans"
    assert result.attempts[1]["requested_missing_span_ids"] == [missing_id]


async def test_llm_missing_span_repair_rejects_wrong_ids_and_reports_failure():
    _DIRECTION_CACHE.clear()
    context = _context("katha")
    base = build_audio_direction(context)
    rows = _direction_test_rows(base)
    original = [row for row in rows if row["span_id"] != "V005"]
    llm = ScriptedLanguageModel(
        [scripted_json({"spans": original}), scripted_json({"spans": [rows[0]]})]
    )
    with pytest.raises(AudioDirectorFailed) as caught:
        await LLMVoiceDirector().direct(context=context, base_direction=base, llm=llm)
    assert "V005" in caught.value.diagnostics["validation_error"]
    assert caught.value.attempts[1]["repair_mode"] == "missing_spans"
    assert len(llm.requests) == 2


async def test_llm_wrong_or_duplicate_ids_use_full_retry_not_partial():
    _DIRECTION_CACHE.clear()
    context = _context("katha")
    base = build_audio_direction(context)
    rows = _direction_test_rows(base)
    original = [row for row in rows if row["span_id"] != "V005"] + [rows[0]]

    def repair(messages, tools):  # type: ignore[no-untyped-def]
        del tools
        assert "MISSING-SPAN REPAIR MODE" not in messages[0]["content"]
        assert "failed validation" in messages[-1]["content"]
        return scripted_json({"spans": rows})

    llm = ScriptedLanguageModel([scripted_json({"spans": original}), repair])
    result = await LLMVoiceDirector().direct(context=context, base_direction=base, llm=llm)
    assert len(result.direction.performance_spans) == len(rows)
    assert result.attempts[1]["repair_mode"] == "full_retry"
    assert result.attempts[1]["requested_missing_span_ids"] == []


@pytest.mark.parametrize("family,baseline_count", [("gita", 16), ("katha", 20)])
def test_phrase_mode_preserves_exact_text_and_quote_boundaries(family, baseline_count):
    import xml.etree.ElementTree as ET

    context = _context(family)
    baseline = build_audio_direction(context)
    assert len(baseline.performance_spans) == baseline_count
    phrase_context = context.model_copy(update={"performance_detail": "phrase"})
    direction = build_audio_direction(phrase_context)
    assert len(direction.performance_spans) > baseline_count
    assert any(span.is_phrase_fragment for span in direction.performance_spans)
    baseline_quote_texts = [
        span.text
        for span in baseline.performance_spans
        if context.canonical_spoken_sequence["segments"][span.parent_segment_index]["kind"]
        == "spoken_quote"
    ]
    phrase_quote_texts = [
        span.text
        for span in direction.performance_spans
        if context.canonical_spoken_sequence["segments"][span.parent_segment_index]["kind"]
        == "spoken_quote"
    ]
    assert phrase_quote_texts == baseline_quote_texts
    for span in direction.performance_spans:
        parent = context.canonical_spoken_sequence["segments"][span.parent_segment_index]["text"]
        assert parent[span.start_char : span.end_char] == span.text
        assert span.sentence_group_id
    ssml, _ = compile_audio_ssml(context=phrase_context, direction=direction)
    assert "".join(ET.fromstring(ssml).itertext()) == context.spoken_text


async def test_phrase_mode_llm_gets_finer_units_and_selective_intensity():
    _DIRECTION_CACHE.clear()
    context = _context("katha").model_copy(update={"performance_detail": "phrase"})
    base = build_audio_direction(context)
    assert len(base.performance_spans) == 28
    rows = _direction_test_rows(base)
    rows[0].update(style="empathetic", styledegree=1.6)
    short_idx = next(
        idx
        for idx, span in enumerate(base.performance_spans)
        if span.is_phrase_fragment and len(span.text.split()) < 8
    )
    rows[short_idx]["contour"] = [{"position_pct": 50, "pitch_delta_st": 0.7}]

    def respond(messages, tools):  # type: ignore[no-untyped-def]
        del tools
        payload = json.loads(messages[1]["content"])
        assert payload["episode_context"]["policy_bounds"]["styledegree"] == [0.4, 1.7]
        assert "Optional phrase-performance audition" in messages[0]["content"]
        assert payload["research"]["evidence_candidates"]
        assert any(span["pronunciation"] for span in payload["ordered_spans"])
        assert payload["ordered_spans"][short_idx]["contour_allowed"] is False
        return scripted_json({"spans": rows})

    result = await LLMVoiceDirector().direct(
        context=context, base_direction=base, llm=ScriptedLanguageModel([respond])
    )
    assert result.direction.performance_spans[0].styledegree == 1.6
    assert not result.direction.performance_spans[short_idx].contour
    assert (
        sum(span.additional_pause_after_ms for span in result.direction.performance_spans) <= 2000
    )

    baseline = _context("katha")
    baseline_direction = build_audio_direction(baseline)
    baseline_rows = _direction_test_rows(baseline_direction)
    baseline_rows[0].update(style="empathetic", styledegree=1.6)
    with pytest.raises(AudioDirectorFailed, match="failed validation") as caught:
        await LLMVoiceDirector(max_attempts=1).direct(
            context=baseline,
            base_direction=baseline_direction,
            llm=ScriptedLanguageModel([scripted_json({"spans": baseline_rows})]),
        )
    assert "styledegree outside" in caught.value.diagnostics["validation_error"]


def test_phrase_mode_reuses_spoken_terms_and_only_reviewed_ipa(tmp_path, monkeypatch):
    import xml.etree.ElementTree as ET

    from backend.agents import audio

    lexicon = tmp_path / "reviewed.json"
    lexicon.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "voice": "en-IN-NeerjaNeural",
                        "term": "śreyas",
                        "ipa": "ʃreːjəs",
                        "source": "approved mock test entry",
                    },
                    {
                        "voice": "en-IN-NeerjaNeural",
                        "term": "never-spoken",
                        "ipa": "nɛvər",
                        "source": "approved mock test entry",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(audio, "_REVIEWED_PRONUNCIATIONS_PATH", lexicon)
    context = _context("katha").model_copy(update={"performance_detail": "phrase"})
    direction = build_audio_direction(context)
    annotations = [note for span in direction.performance_spans for note in span.pronunciation]
    assert any(note.term.casefold() == "preyas" for note in annotations)
    assert any(note.phoneme_ipa == "ʃreːjəs" for note in annotations)
    assert all(note.term != "never-spoken" for note in annotations)
    ssml, _ = compile_audio_ssml(context=context, direction=direction)
    assert 'alphabet="ipa" ph="ʃreːjəs"' in ssml
    assert "".join(ET.fromstring(ssml).itertext()) == context.spoken_text
