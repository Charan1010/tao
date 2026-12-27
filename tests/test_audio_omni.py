"""Dragon HD Omni tests against pinned, provenance-checked artifacts."""

from __future__ import annotations

import io
import json
import wave
import xml.etree.ElementTree as ET

import pytest
from pydantic import ValidationError

from backend.agents.audio import AudioFailed, run_audio_pipeline
from backend.agents.audio_omni import (
    OMNI_DEFAULT,
    OMNI_INDIAN_VOICES,
    OmniShotControls,
    capabilities,
    resolve_voice,
)
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json
from backend.providers.azure_speech import (
    SpeechEvent,
    SpeechSynthesisOutput,
)
from tests.test_audio import _episode_and_revision, _fixture


def _wav(samples):
    with io.BytesIO() as buffer:
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setframerate(24000)
            wav.setsampwidth(2)
            wav.writeframes(b"\x01\x00" * samples)
        return buffer.getvalue()


class MeasuredMock:
    def __init__(self):
        self.requests = []

    async def synthesize(self, *, ssml, shot_plans, output_wav_path=None):
        assert len(shot_plans) == 1
        plan = shot_plans[0]
        assert plan.pause_seconds == plan.quote_hold_seconds == plan.extra_hold_seconds == 0
        text = "".join(ET.fromstring(ssml).itertext()).strip()
        assert text == plan.speech_text.strip()
        assert all(
            forbidden not in ssml
            for forbidden in ("<prosody", "<bookmark", "<break", "<phoneme", "styledegree")
        )
        assert "temperature=" in ssml and "cfg_scale=" in ssml and "express-as" in ssml
        self.requests.append(ssml)
        # Deliberately unrelated to estimated duration; assembly must use measured PCM.
        n = 24000 + len(self.requests) * 23
        return SpeechSynthesisOutput(
            wav_bytes=_wav(n),
            sample_rate_hz=24000,
            channels=1,
            sample_width_bytes=2,
            events=[
                SpeechEvent(
                    "word_boundary",
                    None,
                    100_000,
                    50_000,
                    text=text.split()[0],
                    text_offset=20,
                    boundary_type="Word",
                )
            ],
            provider="azure-speech",
            voice=OMNI_DEFAULT,
            character_count=len(text),
        )


@pytest.mark.parametrize("episode", ["gita", "katha"])
async def test_omni_measured_pcm_preserves_canonical_and_timing(episode):
    eid, revision = _episode_and_revision(episode)
    mock = MeasuredMock()
    result = await run_audio_pipeline(
        episode_id=eid,
        revision=revision,
        **_fixture(episode),
        speech_model="dragon_omni",
        synthesizer=mock,
    )
    timeline = result["timeline"]
    assert timeline["status"] == "ready"
    assert not timeline["synthetic"]
    assert timeline["source"]["timing_boundary_source"] == "measured_pcm_assembly"
    assert "".join(ET.fromstring(result["ssml"]).itertext()) == result["context"]["spoken_text"]
    shots = timeline["shots"]
    assert len(mock.requests) == len(shots)
    assert len(timeline["words"]) == len(shots)
    for index, shot in enumerate(shots):
        assert shot["speech_end_sample"] - shot["start_sample"] == 24000 + (index + 1) * 23
        hold_ms = sum(
            shot[key]
            for key in (
                "requested_pause_ms",
                "requested_quote_hold_ms",
                "requested_extra_hold_ms",
            )
        )
        assert shot["end_sample"] - shot["speech_end_sample"] == 24 * hold_ms
        assert timeline["words"][index]["start_sample"] == shot["start_sample"] + 240
        if index:
            assert shots[index - 1]["end_sample"] == shot["start_sample"]
    assert shots[-1]["end_sample"] == timeline["audio"]["total_samples"]
    assert any(r["event_type"] == "assembly_boundary" for r in result["speech_events"])
    assert not any(r["event_type"] == "bookmark" for r in result["speech_events"])


def _draft(messages, tools):
    del tools
    payload = json.loads(messages[1]["content"])
    assert payload["voice_capabilities"]["model"] == "dragon_omni"
    assert payload["research"]["evidence_candidates"]
    assert all("additional_pause_allowed" not in row for row in payload["ordered_spans"])
    return {
        "shots": [
            dict(shot_id=row["shot_id"], temperature=0.7, top_p=0.7, top_k=22, cfg_scale=1.4)
            for row in payload["shot_contexts"]
        ],
        "spans": [
            dict(
                span_id=row["span_id"],
                style_description="Warm thoughtful curiosity",
                reason="Preserve the arc of the story",
            )
            for row in payload["ordered_spans"]
        ],
    }


async def test_omni_invalid_control_repaired_before_synthesis():
    def bad(messages, tools):
        draft = _draft(messages, tools)
        draft["spans"][0]["pitch_st"] = 2
        return scripted_json(draft)

    def good(messages, tools):
        assert "pitch_st" in messages[-1]["content"]
        return scripted_json(_draft(messages, tools))

    eid, revision = _episode_and_revision("gita")
    result = await run_audio_pipeline(
        episode_id=eid,
        revision=revision,
        **_fixture("gita"),
        speech_model="dragon_omni",
        director_mode="llm",
        llm=ScriptedLanguageModel([bad, good]),
    )
    assert result["direction_report"]["mode_applied"] == "llm"
    assert len(result["direction_attempts"]) == 2
    assert result["direction_attempts"][0]["validation_errors"]
    assert not result["direction_attempts"][1]["validation_errors"]


async def test_omni_invalid_direction_never_synthesizes():
    def bad(messages, tools):
        draft = _draft(messages, tools)
        draft["shots"][0]["temperature"] = 1.5
        return scripted_json(draft)

    mock = MeasuredMock()
    eid, revision = _episode_and_revision("gita")
    with pytest.raises(AudioFailed, match="before synthesis"):
        await run_audio_pipeline(
            episode_id=eid,
            revision=revision,
            **_fixture("gita"),
            speech_model="dragon_omni",
            director_mode="llm",
            llm=ScriptedLanguageModel([bad, bad]),
            synthesizer=mock,
        )
    assert mock.requests == []


@pytest.mark.parametrize(
    "voice", ["en-IN-NeerjaNeural", "en-IN-Imaginary:DragonHDOmniLatestNeural"]
)
def test_omni_rejects_unverified_voice(voice):
    with pytest.raises(ValueError, match="Unsupported Omni"):
        resolve_voice("dragon_omni", voice)


@pytest.mark.parametrize(
    "knob,value",
    [
        ("temperature", 0.2),
        ("top_p", 1.01),
        ("top_k", 2.5),
        ("cfg_scale", 2.1),
    ],
)
def test_omni_rejects_out_of_range_controls(knob, value):
    params = dict(shot_id="S001", temperature=0.7, top_p=0.7, top_k=22, cfg_scale=1.4)
    params[knob] = value
    with pytest.raises(ValidationError):
        OmniShotControls.model_validate(params)


def test_classic_stays_default():
    assert resolve_voice("classic", None) == "en-IN-NeerjaNeural"
    assert resolve_voice("dragon_omni", None) == OMNI_DEFAULT
    with pytest.raises(ValueError):
        resolve_voice("classic", OMNI_DEFAULT)


@pytest.mark.parametrize("voice", OMNI_INDIAN_VOICES)
def test_indian_catalog_voice_has_preset_only_capabilities(voice):
    cap = capabilities(voice)
    assert cap["locale"] == "en-IN"
    assert cap["catalog_verified"] and not cap["natural_language_style"]
    assert "reflective" in cap["preset_styles"]
    assert resolve_voice("dragon_omni", voice.upper()) == voice


@pytest.mark.parametrize(
    "episode,voice",
    [
        ("gita", OMNI_INDIAN_VOICES[0]),
        ("katha", OMNI_INDIAN_VOICES[1]),
    ],
)
async def test_indian_omni_preset_path_rejects_freeform_and_repairs(episode, voice):
    def bad(messages, tools):
        assert "exactly one supported preset token" in messages[0]["content"]
        assert "Give every span a concise natural-language" not in messages[0]["content"]
        return scripted_json(_draft(messages, tools))

    def good(messages, tools):
        assert "supported preset" in messages[-1]["content"]
        draft = _draft(messages, tools)
        for row in draft["spans"]:
            row["style_description"] = "reflective"
        return scripted_json(draft)

    eid, revision = _episode_and_revision(episode)
    result = await run_audio_pipeline(
        episode_id=eid,
        revision=revision,
        **_fixture(episode),
        speech_model="dragon_omni",
        voice=voice,
        director_mode="llm",
        llm=ScriptedLanguageModel([bad, good]),
    )
    assert result["direction"]["voice"] == voice
    assert not result["direction"]["applied_controls"]["style_descriptions"]
    assert result["direction"]["locale"] == "en-IN"
    assert result["timeline"]["status"] == "ready"
    assert len(result["direction_attempts"]) == 2
    assert 'xml:lang="en-IN"' in result["ssml"]
    assert 'style="reflective"' in result["ssml"]
    assert "".join(ET.fromstring(result["ssml"]).itertext()) == result["context"]["spoken_text"]


def test_ava_and_andrew_remain_freeform():
    assert capabilities(OMNI_DEFAULT)["natural_language_style"]
    assert capabilities("en-US-Andrew:DragonHDOmniLatestNeural")["natural_language_style"]
