from __future__ import annotations

import hashlib
import io
import wave
import xml.etree.ElementTree as ET

import pytest

from backend.agents.audio import AudioContext, AudioDirection, AudioFailed, run_audio_pipeline
from backend.agents.verse_recitation import DEFAULT_VERSE_VOICE, plan_recitations
from backend.providers.azure_speech import SpeechEvent, SpeechSynthesisOutput
from tests.test_audio import _episode_and_revision, _fixture
from tests.test_audio_omni import MeasuredMock, _wav


class VerseMock:
    def __init__(self, samples=360001, delivery="solemn"):
        self.requests = []
        self.samples = samples
        self.delivery = delivery

    async def synthesize(self, *, ssml, shot_plans, output_wav_path=None):
        plan = shot_plans[0]
        root = ET.fromstring(ssml)
        assert root.attrib["{http://www.w3.org/XML/1998/namespace}lang"] == "hi-IN"
        assert root[0].attrib["name"] == DEFAULT_VERSE_VOICE
        assert "".join(root.itertext()) == plan.speech_text
        assert root[0][0].attrib == {
            "pitch": "+0st" if self.delivery == "measured" else "-3st",
            "rate": "-15%",
        }
        assert all(
            e.attrib["time"] == "250ms"
            for e in root.iter("{http://www.w3.org/2001/10/synthesis}break")
        )
        self.requests.append(plan.speech_text)
        return SpeechSynthesisOutput(
            _wav(self.samples),
            24000,
            1,
            2,
            [SpeechEvent("word_boundary", None, 10000, 10000, text="कर्म")],
            "azure-speech",
            DEFAULT_VERSE_VOICE,
            len(plan.speech_text),
        )


@pytest.mark.parametrize("episode,expected", [("gita", ["S002"]), ("katha", ["S003", "S006"])])
@pytest.mark.parametrize("samples", [48001, 360001])
async def test_real_approved_verses_replace_only_reading_hold(episode, expected, samples):
    eid, rev = _episode_and_revision(episode)
    args = dict(episode_id=eid, revision=rev, **_fixture(episode), speech_model="dragon_omni")
    baseline = await run_audio_pipeline(**args, synthesizer=MeasuredMock())
    verse = VerseMock(samples)
    mock = MeasuredMock()
    out = await run_audio_pipeline(
        **args,
        synthesizer=mock,
        recitation_voice=DEFAULT_VERSE_VOICE,
        recitation_synthesizer=verse,
    )
    assert out["ssml"] == baseline["ssml"]
    assert len(mock.requests) == len(baseline["timeline"]["shots"])
    assert [r["shot_id"] for r in out["timeline"]["recitations"]] == expected
    assert len(verse.requests) == len(expected)
    with wave.open(io.BytesIO(out["wav_bytes"])) as w:
        for rec in out["timeline"]["recitations"]:
            assert rec["end_sample"] - rec["start_sample"] == samples
            w.setpos(rec["start_sample"])
            assert hashlib.sha256(w.readframes(samples)).hexdigest() == rec["pcm_sha256"]
            assert rec["pronunciation_policy"] == "hindi_proxy_unverified_sanskrit"
            assert rec["voice"] == DEFAULT_VERSE_VOICE
    recitations = out["timeline"]["recitations"]
    assert sum(r["replaced_extra_hold_ms"] for r in recitations) == 8000
    assert out["timeline"]["audio"]["total_samples"] == (
        baseline["timeline"]["audio"]["total_samples"] - 8 * 24000 + samples * len(expected)
    )
    assert [w["text"] for w in out["timeline"]["words"]] == [
        w["text"] for w in baseline["timeline"]["words"]
    ]
    assert out["timeline"]["source"]["voice"] == baseline["timeline"]["source"]["voice"]
    for shot, old in zip(out["timeline"]["shots"], baseline["timeline"]["shots"], strict=True):
        assert shot["requested_pause_ms"] == old["requested_pause_ms"]
        assert shot["requested_quote_hold_ms"] == old["requested_quote_hold_ms"]


async def test_no_verse_and_unverified_verse_fail_closed():
    eid, rev = _episode_and_revision("gita")
    result = await run_audio_pipeline(
        episode_id=eid,
        revision=rev,
        **_fixture("gita"),
        speech_model="dragon_omni",
    )
    ctx = AudioContext.model_validate(result["context"])
    direction = AudioDirection.model_validate(result["direction"])
    # arbitrary topic name and missing verse cards: no special-cased families
    ctx.director_context["episode"]["title"] = "Completely different topic"
    slots = plan_recitations(ctx, direction, DEFAULT_VERSE_VOICE)
    assert len(slots) == 1
    # Direct quote shot without prior prelude overlay, i.e. recite before English.
    ctx.shots[1].verse_overlay = None
    slots = plan_recitations(ctx, direction, DEFAULT_VERSE_VOICE)
    assert slots[0].shot_id == "S003" and slots[0].insert_before_span == 0
    ctx.shots[2].verse_overlay["source"]["original_text"] += " fake"
    with pytest.raises(ValueError, match="not uniquely verified"):
        plan_recitations(ctx, direction, DEFAULT_VERSE_VOICE)
    for shot in ctx.shots:
        shot.verse_overlay = None
    assert plan_recitations(ctx, direction, DEFAULT_VERSE_VOICE) == []
    with pytest.raises(AudioFailed, match="requires Dragon Omni"):
        await run_audio_pipeline(
            episode_id=eid,
            revision=rev,
            **_fixture("gita"),
            recitation_voice=DEFAULT_VERSE_VOICE,
        )


@pytest.mark.parametrize("position", [0, 1, 2])
async def test_exact_combined_shot_span_boundary_and_no_prelude(position):
    from backend.agents.verse_recitation import RecitationSlot
    from backend.providers.azure_speech import OmniShotSynthesizer, ShotSynthesisPlan

    s = (
        '<speak xmlns="http://www.w3.org/2001/10/synthesis" '
        'xmlns:mstts="https://www.w3.org/2001/mstts" xml:lang="en-US">'
        '<voice name="en-us-ava:DragonHDOmniLatestNeural" '
        'parameters="temperature=0.7;cfg_scale=1.4">'
        '<mstts:express-as style="calm">Here is the verse. </mstts:express-as>'
        '<mstts:express-as style="calm">The meaning.</mstts:express-as></voice></speak>'
    )
    mock = MeasuredMock()
    verse = VerseMock(samples=48001)
    slot = RecitationSlot(
        "S001", position, 0, "E01", "R01", "test:1", "कर्म । वचनम् ॥", DEFAULT_VERSE_VOICE
    )
    synth = OmniShotSynthesizer(mock, recitation_delegate=verse, recitation_slots=[slot])
    out = await synth.synthesize(
        ssml=s,
        shot_plans=[ShotSynthesisPlan("S001", "Here is the verse. The meaning.", 2, 0.4, 0, 0)],
    )
    assert "".join("".join(ET.fromstring(r).itertext()) for r in mock.requests) == (
        "Here is the verse. The meaning."
    )
    start = out.recitations[0]["start_sample"]
    assert start == (0 if position == 0 else 24023)
    assert out.recitations[0]["end_sample"] - start == 48001
    assert not any(
        start <= round(e.offset_ticks * 24000 / 1e7) < start + 48001
        for e in out.events
        if e.event_type == "word_boundary"
    )


def test_delivery_profiles_exact_punctuation_and_no_terminal_break():
    from backend.agents.verse_recitation import VERSE_DELIVERIES, RecitationSlot, verse_ssml

    text = "कर्म । वचनम् ॥ १॥"
    for name, knobs in VERSE_DELIVERIES.items():
        slot = RecitationSlot("S001", 0, 0, "E01", "R01", "test:1", text, DEFAULT_VERSE_VOICE, name)
        root = ET.fromstring(verse_ssml(slot))
        assert "".join(root.itertext()) == text
        breaks = list(root.iter("{http://www.w3.org/2001/10/synthesis}break"))
        assert len(breaks) == bool(knobs["line_pause_ms"])
        if breaks:
            assert breaks[0].attrib["time"] == f"{knobs['line_pause_ms']}ms"


@pytest.mark.parametrize("episode", ["gita", "katha"])
async def test_measured_profile_original_pitch_with_solemn_cadence(episode):
    from backend.agents.verse_recitation import VERSE_DELIVERIES

    assert VERSE_DELIVERIES == {
        "natural": {"pitch_st": 0, "rate_pct": 0, "line_pause_ms": 0},
        "solemn": {"pitch_st": -3, "rate_pct": -15, "line_pause_ms": 250},
        "measured": {"pitch_st": 0, "rate_pct": -15, "line_pause_ms": 250},
        "deeper": {"pitch_st": -4, "rate_pct": -20, "line_pause_ms": 350},
    }
    eid, rev = _episode_and_revision(episode)
    args = dict(
        episode_id=eid,
        revision=rev,
        **_fixture(episode),
        speech_model="dragon_omni",
        recitation_voice=DEFAULT_VERSE_VOICE,
    )
    solemn = await run_audio_pipeline(
        **args, synthesizer=MeasuredMock(), recitation_synthesizer=VerseMock()
    )
    measured = await run_audio_pipeline(
        **args,
        synthesizer=MeasuredMock(),
        recitation_delivery="measured",
        recitation_synthesizer=VerseMock(delivery="measured"),
    )
    assert solemn["ssml"] == measured["ssml"]
    assert solemn["wav_bytes"] == measured["wav_bytes"]  # fixed mocked measured PCM
    for old, new in zip(
        solemn["timeline"]["recitations"], measured["timeline"]["recitations"], strict=True
    ):
        assert new["delivery"] == "measured"
        assert new["controls"] == {"pitch_st": 0, "rate_pct": -15, "line_pause_ms": 250}
        assert new["ssml"] == old["ssml"].replace('pitch="-3st"', 'pitch="+0st"')
        assert (new["start_sample"], new["end_sample"]) == (old["start_sample"], old["end_sample"])
        assert new["text"] == old["text"]
