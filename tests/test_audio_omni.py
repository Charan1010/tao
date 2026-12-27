"""Dragon HD Omni tests against pinned, provenance-checked artifacts."""

from __future__ import annotations

import hashlib
import io
import json
import wave
import xml.etree.ElementTree as ET

import pytest
from jsonschema import ValidationError as JsonSchemaError
from jsonschema import validate as validate_json_schema
from pydantic import ValidationError

from backend.agents.audio import AudioFailed, run_audio_pipeline
from backend.agents.audio_omni import (
    OMNI_DEFAULT,
    OMNI_INDIAN_VOICES,
    OMNI_PRESET_STYLES,
    IndianOmniDraft,
    OmniDraft,
    OmniShotControls,
    _decode_fixed_draft,
    capabilities,
    fixed_omni_schema,
    resolve_voice,
)
from backend.providers.azure_llm import (
    LlmError,
    LlmResponse,
    ScriptedLanguageModel,
    scripted_json,
    strict_json_schema,
)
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
        "shots": {
            row["shot_id"]: dict(temperature=0.7, top_p=0.7, top_k=22, cfg_scale=1.4)
            for row in payload["shot_contexts"]
        },
        "spans": {
            row["span_id"]: dict(
                style_description="Warm thoughtful curiosity",
                reason="Preserve the arc of the story",
            )
            for row in payload["ordered_spans"]
        },
    }


async def test_omni_invalid_control_repaired_before_synthesis():
    def bad(messages, tools):
        draft = _draft(messages, tools)
        draft["spans"]["V001"]["pitch_st"] = 2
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
        draft["shots"]["S001"]["temperature"] = 1.5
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
        assert "style" in messages[-1]["content"]
        draft = _draft(messages, tools)
        for row in draft["spans"].values():
            row.pop("style_description")
            row["style"] = "reflective"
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


def test_indian_style_wire_schema_is_strict_enum_and_ava_remains_string():
    schema = strict_json_schema(IndianOmniDraft)
    props = schema["properties"]["spans"]["items"]["properties"]
    assert set(props) == {"span_id", "style", "reason"}
    assert props["style"]["enum"] == list(OMNI_PRESET_STYLES)
    assert props["style"]["type"] == "string"
    assert schema["properties"]["spans"]["items"]["additionalProperties"] is False
    freeform = strict_json_schema(OmniDraft)["properties"]["spans"]["items"]["properties"]
    assert freeform["style_description"]["type"] == "string"
    assert "enum" not in freeform["style_description"]


def _real_failed_responses(episode):
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures/m5_ananya_omni_failed_run.json"
    rows = json.loads(fixture.read_text(encoding="utf-8"))["episodes"][episode]
    assert all(
        hashlib.sha256(row["raw_output"].encode()).hexdigest() == row["raw_sha256"] for row in rows
    )
    return rows


@pytest.mark.parametrize("episode", ["gita", "katha"])
async def test_exact_live_failed_ananya_responses_rejected_then_schema_constrained_output_succeeds(
    episode,
):
    rows = _real_failed_responses(episode)
    schema = strict_json_schema(IndianOmniDraft)
    for row in rows:
        # The stored exact historic output uses the old string field.
        with pytest.raises(ValidationError):
            IndianOmniDraft.model_validate_json(row["raw_output"])
        old = json.loads(row["raw_output"])
        for span in old["spans"]:
            span["style"] = span.pop("style_description")
        # Even changing only the field name cannot allow historical bad values.
        with pytest.raises(ValidationError):
            IndianOmniDraft.model_validate(old)
        with pytest.raises(JsonSchemaError):
            validate_json_schema(instance=old, schema=schema)

    # Simulate a provider constrained by the new wire schema. Preserve all exact
    # historic shot knobs and span IDs/reasons; select a valid enum in place of
    # invalid historical values. This mapping is TEST DATA, not runtime fallback.
    fixed = json.loads(rows[-1]["raw_output"])
    choices = {"thoughtful": "reflective", "steady": "calm", "gentle": "reassuring"}
    for span in fixed["spans"]:
        historic = span.pop("style_description")
        span["style"] = choices.get(historic, historic)
    validate_json_schema(instance=fixed, schema=schema)
    wire = _keyed(fixed)
    schema = fixed_omni_schema(list(wire["shots"]), list(wire["spans"]), freeform=False)
    validate_json_schema(instance=wire, schema=schema)
    eid, revision = _episode_and_revision(episode)
    for old_attempt in rows:
        # Exact historic output appears first; one valid enum correction recovers.
        llm = ScriptedLanguageModel(
            [
                LlmResponse(content=old_attempt["raw_output"]),
                scripted_json(wire),
            ]
        )
        result = await run_audio_pipeline(
            episode_id=eid,
            revision=revision,
            **_fixture(episode),
            speech_model="dragon_omni",
            voice=OMNI_INDIAN_VOICES[1],
            director_mode="llm",
            llm=llm,
        )
        assert len(llm.requests) == 2
        assert llm.requests[0]["response_schema"][1] == schema
        assert result["timeline"]["status"] == "ready"
        assert result["direction_attempts"][0]["raw_output"] == old_attempt["raw_output"]
        assert result["direction_attempts"][0]["validation_errors"]
        assert not result["direction_attempts"][1]["validation_errors"]
        assert "".join(ET.fromstring(result["ssml"]).itertext()) == result["context"]["spoken_text"]
        assert all(
            s["style"] in OMNI_PRESET_STYLES for s in result["direction"]["performance_spans"]
        )
        assert result["direction"]["applied_controls"]["shot_parameters"] == fixed["shots"]

    llm = ScriptedLanguageModel([scripted_json(wire)])
    one_call = await run_audio_pipeline(
        episode_id=eid,
        revision=revision,
        **_fixture(episode),
        speech_model="dragon_omni",
        voice=OMNI_INDIAN_VOICES[1],
        director_mode="llm",
        llm=llm,
    )
    assert len(one_call["direction_attempts"]) == 1
    assert one_call["timeline"]["status"] == "ready"


async def test_indian_enum_provider_schema_rejection_not_retried():
    def rejected(messages, tools):
        raise LlmError("provider schema rejected", category="schema_rejection")

    llm = ScriptedLanguageModel([rejected])
    eid, revision = _episode_and_revision("gita")
    mock = MeasuredMock()
    with pytest.raises(AudioFailed, match="before synthesis"):
        await run_audio_pipeline(
            episode_id=eid,
            revision=revision,
            **_fixture("gita"),
            speech_model="dragon_omni",
            voice=OMNI_INDIAN_VOICES[1],
            director_mode="llm",
            llm=llm,
            synthesizer=mock,
        )
    assert len(llm.requests) == 1
    assert not mock.requests


async def test_indian_enum_present_in_real_azure_transport_request():
    import httpx2

    from tests.test_llm import completion, make_llm

    llm, seen, _ = make_llm(
        lambda r, n: httpx2.Response(200, json=completion({"role": "assistant", "content": "{}"}))
    )
    schema = fixed_omni_schema(["S001"], ["V001", "V002"], freeform=False)
    await llm.complete(
        [{"role": "user", "content": "direction"}],
        response_schema=("m5_indian_omni_enum", schema),
    )
    wire = json.loads(seen[0].content)["response_format"]
    assert wire["type"] == "json_schema"
    assert wire["json_schema"]["strict"] is True
    assert wire["json_schema"]["schema"]["$defs"]["span"]["properties"]["style"]["enum"] == list(
        OMNI_PRESET_STYLES
    )


def _keyed(old):
    return {
        name: {row[id_field]: {k: v for k, v in row.items() if k != id_field} for row in old[name]}
        for name, id_field in (("shots", "shot_id"), ("spans", "span_id"))
    }


def _neerja_live():
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures/m5_neerja_coverage_live_run.json"
    data = json.loads(fixture.read_text(encoding="utf-8"))
    for rows in data["episodes"].values():
        for row in rows:
            assert hashlib.sha256(row["raw_output"].encode()).hexdigest() == row["raw_sha256"]
    return data["episodes"]


@pytest.mark.parametrize("voice", [OMNI_INDIAN_VOICES[0], OMNI_DEFAULT])
def test_fixed_wire_keys_require_every_shot_and_span_and_reject_extra(voice):
    from copy import deepcopy

    shots = [f"S{i:03d}" for i in range(1, 12)]
    spans = [f"V{i:03d}" for i in range(1, 21)]
    wire = _keyed(json.loads(_neerja_live()["ananya_katha"][0]["raw_output"]))
    freeform = voice == OMNI_DEFAULT
    if freeform:
        for row in wire["spans"].values():
            row["style_description"] = row.pop("style")
    schema = fixed_omni_schema(shots, spans, freeform=freeform)
    assert schema["properties"]["shots"]["required"] == shots
    assert schema["properties"]["spans"]["required"] == spans
    assert schema["properties"]["spans"]["additionalProperties"] is False
    validate_json_schema(instance=wire, schema=schema)
    for name, key in (("shots", "S011"), ("spans", "V019")):
        broken = deepcopy(wire)
        broken[name].pop(key)
        with pytest.raises(JsonSchemaError):
            validate_json_schema(instance=broken, schema=schema)
        with pytest.raises(ValueError, match=key):
            _decode_fixed_draft(json.dumps(broken), shots, spans, freeform=freeform)
    broken = deepcopy(wire)
    broken["spans"]["V999"] = broken["spans"]["V001"]
    with pytest.raises(JsonSchemaError):
        validate_json_schema(instance=broken, schema=schema)
    with pytest.raises(ValueError, match="V999"):
        _decode_fixed_draft(json.dumps(broken), shots, spans, freeform=freeform)
    # JSON order can differ, but Python binds to exact trusted ID, never position.
    wire["spans"] = dict(reversed(list(wire["spans"].items())))
    direction = _decode_fixed_draft(json.dumps(wire), shots, spans, freeform=freeform)
    assert [r.span_id for r in direction.spans] == spans
    for row in direction.spans:
        assert row.reason == wire["spans"][row.span_id]["reason"]
    with pytest.raises(ValueError, match="Duplicate JSON key: V001"):
        _decode_fixed_draft(
            json.dumps(wire).replace('"V002":', '"V001":', 1),
            shots,
            spans,
            freeform=freeform,
        )


async def test_exact_neerja_incomplete_attempts_fail_closed_and_feedback_names_missing_ids():
    data = _neerja_live()
    historic = data["katha"]
    wire = _keyed(json.loads(data["ananya_katha"][0]["raw_output"]))
    eid, revision = _episode_and_revision("katha")
    args = dict(
        episode_id=eid,
        revision=revision,
        **_fixture("katha"),
        speech_model="dragon_omni",
        voice=OMNI_INDIAN_VOICES[0],
        director_mode="llm",
    )
    for row in historic:
        # Old exact list and equivalent partial key map are independently rejected.
        partial = _keyed(json.loads(row["raw_output"]))
        schema = fixed_omni_schema(list(wire["shots"]), list(wire["spans"]), freeform=False)
        with pytest.raises(JsonSchemaError):
            validate_json_schema(instance=partial, schema=schema)

        def good(messages, tools):
            feedback = messages[-1]["content"]
            assert "expected 20, received 10" in feedback
            assert "V011" in feedback and "V019" in feedback
            assert "Required spans (20)" in feedback
            return scripted_json(wire)

        llm = ScriptedLanguageModel([LlmResponse(content=row["raw_output"]), good])
        result = await run_audio_pipeline(**args, llm=llm)
        assert result["timeline"]["status"] == "ready"
        assert len(result["direction_attempts"]) == 2
        assert result["direction_attempts"][0]["raw_output"] == row["raw_output"]
        assert len(result["direction"]["performance_spans"]) == 20
        assert "".join(ET.fromstring(result["ssml"]).itertext()) == result["context"]["spoken_text"]
    mock = MeasuredMock()
    llm = ScriptedLanguageModel([LlmResponse(content=r["raw_output"]) for r in historic])
    with pytest.raises(AudioFailed, match="before synthesis"):
        await run_audio_pipeline(**args, llm=llm, synthesizer=mock)
    assert not mock.requests


@pytest.mark.parametrize(
    "episode,source,voice",
    [
        ("gita", "gita", OMNI_INDIAN_VOICES[0]),
        ("gita", "ananya_gita", OMNI_INDIAN_VOICES[1]),
        ("katha", "ananya_katha", OMNI_INDIAN_VOICES[1]),
    ],
)
async def test_exact_successful_live_directions_preserved_in_keyed_contract(episode, source, voice):
    old = json.loads(_neerja_live()[source][0]["raw_output"])
    wire = _keyed(old)
    eid, revision = _episode_and_revision(episode)
    llm = ScriptedLanguageModel([scripted_json(wire)])
    result = await run_audio_pipeline(
        episode_id=eid,
        revision=revision,
        **_fixture(episode),
        speech_model="dragon_omni",
        voice=voice,
        director_mode="llm",
        llm=llm,
    )
    assert result["timeline"]["status"] == "ready"
    assert result["direction"]["applied_controls"]["shot_parameters"] == old["shots"]
    assert [
        (x["span_id"], x["style"], x["reason"]) for x in result["direction"]["performance_spans"]
    ] == [(x["span_id"], x["style"], x["reason"]) for x in old["spans"]]
    assert len(llm.requests) == 1


@pytest.mark.parametrize(
    "episode,voice", [("gita", OMNI_DEFAULT), ("katha", "en-US-Andrew:DragonHDOmniLatestNeural")]
)
async def test_freeform_actor_prompt_uses_real_upstream_and_retains_live_ava_controls(
    episode, voice
):
    from pathlib import Path

    file = Path(__file__).parent / "fixtures/m5_ava_live_direction_run.json"
    captured = json.loads(file.read_text(encoding="utf-8"))["episodes"][episode][0]
    assert hashlib.sha256(captured["raw_output"].encode()).hexdigest() == captured["raw_sha256"]
    old = json.loads(captured["raw_output"])
    wire = _keyed(old)

    def choose(messages, tools):
        prompt = messages[0]["content"]
        payload = json.loads(messages[1]["content"])
        assert "broadcast announcer" in prompt
        assert "Prefer keeping it aligned with temperature" in prompt
        assert "1.8–2.0" in prompt and "1.0–1.2" in prompt
        assert "display-only" in prompt and "verified English translations" in prompt
        assert "reason will not be sent" in prompt
        assert "never" in prompt.lower() and "raw SSML" in prompt
        assert payload["episode"]["central_question"]
        assert payload["episode"]["through_line"]
        assert payload["research"]["evidence_candidates"]
        assert payload["research"]["research_findings"]
        assert payload["research"]["claim_mappings"]
        assert payload["beat_contexts"][0]["beat"]["purpose"]
        assert payload["shot_contexts"][0]["shot"]["framing"]
        assert payload["shot_contexts"][0]["shot"]["motion"]
        assert payload["treatment"]["mood"]
        actor = payload["actor_context"]
        assert actor["voice_locale"] == "en-US"
        assert actor["performance_detail"] == "sentence"
        assert actor["planned_atmosphere_context_only"]["global"]["treatment_soundscape"]
        assert [s["shot_id"] for s in actor["shot_sequence"]] == payload["required_shot_ids"]
        assert [span for s in actor["shot_sequence"] for span in s["span_ids"]] == payload[
            "required_span_ids"
        ]
        assert actor["shot_sequence"][0]["previous_shot_id"] is None
        assert actor["shot_sequence"][-1]["next_shot_id"] is None
        assert all(s["speech_seconds_estimate"] > 0 for s in actor["shot_sequence"])
        assert all(s["beat_id"] and s["unit_ids"] for s in actor["shot_sequence"])
        assert payload["ordered_spans"][0]["next_span_id"] == payload["ordered_spans"][1]["span_id"]
        return scripted_json(wire)

    eid, revision = _episode_and_revision(episode)
    llm = ScriptedLanguageModel([choose])
    result = await run_audio_pipeline(
        episode_id=eid,
        revision=revision,
        **_fixture(episode),
        speech_model="dragon_omni",
        voice=voice,
        director_mode="llm",
        llm=llm,
    )
    assert result["direction_report"]["prompt_version"].endswith("freeform-actor-v1-fixed-ids-v3")
    assert result["timeline"]["status"] == "ready"
    assert result["direction"]["voice"] == voice
    assert result["direction"]["applied_controls"]["shot_parameters"] == old["shots"]
    assert [
        (x["span_id"], x["style"], x["reason"]) for x in result["direction"]["performance_spans"]
    ] == [(x["span_id"], x["style_description"], x["reason"]) for x in old["spans"]]
    assert "".join(ET.fromstring(result["ssml"]).itertext()) == result["context"]["spoken_text"]


async def test_indian_prompt_and_payload_unchanged_by_freeform_actor():
    from pathlib import Path

    voice = OMNI_INDIAN_VOICES[1]
    # Reconstruct the existing Indian prompt exactly, including enum replacement.
    prompt = (
        (Path(__file__).parents[1] / "docs/Tao_M5/10_Dragon_Omni_Voice_Director_Prompt.md")
        .read_text()
        .strip()
    )
    prompt = prompt.replace(
        "Give every span a concise natural-language express-as description, describing "
        "the desired delivery rather than instructions to change the script or literal "
        "spoken additions.",
        "For every span select the style enum value from the response schema. "
        "Choose exactly one supported preset token from voice_capabilities.preset_styles. "
        "Do not use synonyms, descriptive text or a style_description field. "
        "Use the reason field to explain the performance choice.",
    )

    def choose(messages, tools):
        assert messages[0]["content"] == prompt
        assert "actor_context" not in json.loads(messages[1]["content"])
        draft = _draft(messages, tools)
        for row in draft["spans"].values():
            row.pop("style_description")
            row["style"] = "reflective"
        return scripted_json(draft)

    eid, revision = _episode_and_revision("gita")
    result = await run_audio_pipeline(
        episode_id=eid,
        revision=revision,
        **_fixture("gita"),
        speech_model="dragon_omni",
        voice=voice,
        director_mode="llm",
        llm=ScriptedLanguageModel([choose]),
    )
    assert (
        result["direction_report"]["prompt_version"]
        == "tao-m5-dragon-omni-v1-indian-enum-v2-fixed-ids-v3"
    )
