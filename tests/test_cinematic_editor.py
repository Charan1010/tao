"""Offline director and immutable render-plan tests."""

from __future__ import annotations

import copy
import json

import pytest

from backend.agents import cinematic_editor
from backend.agents.cinematic_editor import (
    FilmDirection,
    ShotDirection,
    direct_episode,
    validate_directions,
    validate_row,
)
from backend.providers.azure_llm import (
    LlmError,
    ScriptedLanguageModel,
    scripted_json,
    strict_json_schema,
)


def row(cid, *, verse=False, creative=False):
    keys = [
        {"at": 0, "scale": 1, "x": 0, "y": 0, "ease": "smooth"},
        {"at": 1, "scale": 1 if verse else 1.06, "x": 0, "y": 0, "ease": "out"},
    ]
    if creative and not verse:
        keys.insert(1, {"at": 0.4, "scale": 1.04, "x": 0.01, "y": 0, "ease": "in"})
    return {
        "cue_id": cid,
        "camera": {"keyframes": keys},
        "transition": {"kind": "cut", "frames": 0},
        "atmosphere": []
        if verse
        else [
            {
                "kind": "light",
                "color": "warm",
                "x": 0.3,
                "y": 0.2,
                "size": 0.6,
                "opacity": 0.12,
                "from": 0,
                "to": 1,
            },
        ],
        "caption": "cinematic",
        "verse": "midnight" if verse else "classic",
        "intention": "Measured thought and visible image call for a deliberate visual pause.",
    }


def plan():
    cues = []
    for i in range(4):
        verse = i >= 2
        cues.append(
            {
                "cue_id": f"C{i}",
                "parent_shot_id": f"S{i}",
                "asset_id": None if verse else f"A{i}",
                "media": None if verse else f"media/A{i}.png",
                "verse_group": 1 if verse else None,
                "start_frame": i * 60,
                "end_frame": (i + 1) * 60,
                "start_sample": i * 48000,
                "end_sample": (i + 1) * 48000,
                "camera": {"kind": "static", "scale": 1, "x": 0, "y": 0},
                "transition": "cut",
            }
        )
    return {
        "cues": cues,
        "audio": {"sha256": "exact"},
        "duration_frames": 240,
        "verse_groups": [{"id": 1, "sanskrit": "कर्म", "english": "act"}],
        "captions": [{"text": "Exact source words."}],
        "publication_blocked": True,
        "quality_warnings": [{"reason": "M6 requires review"}],
    }


def payload(rows):
    return {"creative_arc": "From tension to reflective resolution.", "cues": rows}


def test_mode_and_bounds():
    p = plan()
    r = ShotDirection.model_validate(row("C0", creative=True))
    validate_row(r, p["cues"][0], None, {}, "creative")
    with pytest.raises(ValueError, match="Template"):
        validate_row(r, p["cues"][0], None, {}, "template")
    full = {"A0": {"confidence": "high", "subject_rect": {"x": 0, "y": 0, "width": 1, "height": 1}}}
    with pytest.raises(ValueError, match="crop"):
        validate_row(r, p["cues"][0], None, full, "creative")
    wrong = row("C1")
    wrong["transition"] = {"kind": "wipe", "frames": 25}
    with pytest.raises(ValueError, match="duration"):
        validate_row(
            ShotDirection.model_validate(wrong), p["cues"][1], p["cues"][0], {}, "template"
        )


def test_unknown_fields_and_duplicate_rows_and_verse_style():
    p = plan()
    r = row("C0")
    r["audio"] = "different.wav"
    accepted, bad, _ = validate_directions(
        payload([r, row("C1"), row("C1")]), p, {}, "template", {"C0", "C1"}, {}
    )
    assert not accepted and set(bad) == {"C0", "C1"}
    v = row("C3", verse=True)
    v["verse"] = "parchment"
    accepted, bad, _ = validate_directions(
        payload([row("C2", verse=True), v]), p, {}, "template", {"C2", "C3"}, {}
    )
    assert set(accepted) == {"C2"} and set(bad) == {"C3"}


def test_provider_schema_shape():
    schema = strict_json_schema(FilmDirection)
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["creative_arc", "cues"]
    shot = schema["properties"]["cues"]["items"]
    assert set(shot["required"]) == set(shot["properties"])
    assert "from" in shot["properties"]["atmosphere"]["items"]["properties"]


def mock_context(monkeypatch):
    # This verifies request shape without a paid provider. Actual context/media
    # compilation has separate integration tests.
    monkeypatch.setattr(
        cinematic_editor,
        "build_editor_context",
        lambda *_: (
            {"geometry": {}, "beats": {"B1": {"purpose": "resolve"}}, "measured_words": []},
            [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}}],
        ),
    )


@pytest.mark.asyncio
async def test_targeted_repair_and_immutable_media(monkeypatch, tmp_path):
    mock_context(monkeypatch)
    p = plan()
    old = copy.deepcopy(p)
    llm = ScriptedLanguageModel(
        [
            scripted_json(payload([row("C0"), row("C2", verse=True), row("C3", verse=True)])),
            scripted_json(payload([row("C1")])),
        ]
    )
    result = await direct_episode(llm, None, p, tmp_path, "template")
    assert len(llm.requests) == 2 and result["editor"] == "scripted"
    req = json.loads(llm.requests[1]["messages"][1]["content"][0]["text"])
    assert req["repair"]["expected_cue_ids"] == ["C1"]
    assert len(req["repair"]["accepted_directions"]) == 3
    assert llm.requests[0]["messages"][1]["content"][1]["type"] == "image_url"
    assert p == old
    for key in ("audio", "duration_frames", "captions", "verse_groups", "publication_blocked"):
        assert result[key] == old[key]
    for new, prev in zip(result["cues"], p["cues"], strict=True):
        assert {k: v for k, v in new.items() if k != "cinematic"} == prev


@pytest.mark.asyncio
async def test_incomplete_verse_group_fallback(monkeypatch, tmp_path):
    mock_context(monkeypatch)
    llm = ScriptedLanguageModel([scripted_json(payload([row("C0"), row("C2", verse=True)]))])
    result = await direct_episode(llm, None, plan(), tmp_path, "template")
    assert result["editor"] == "scripted_partial_fallback"
    assert "cinematic" in result["cues"][0]
    assert "cinematic" not in result["cues"][2]
    assert result["publication_blocked"] and len(llm.requests) == 2


@pytest.mark.asyncio
async def test_safety_rejection_no_retry(monkeypatch, tmp_path):
    mock_context(monkeypatch)

    def reject(*_):
        raise LlmError("not saved", category="safety_rejection", status_code=400)

    llm = ScriptedLanguageModel([reject])
    result = await direct_episode(llm, None, plan(), tmp_path, "creative")
    assert result["editor"] == "scripted_partial_fallback" and len(llm.requests) == 1
    assert all("cinematic" not in cue for cue in result["cues"])
    assert "not saved" not in (tmp_path / "editor_report.json").read_text()


@pytest.mark.asyncio
async def test_classified_schema_rejection_json_fallback(monkeypatch, tmp_path):
    mock_context(monkeypatch)

    def reject(*_):
        raise LlmError("provider details not saved", category="schema_rejection", status_code=400)

    llm = ScriptedLanguageModel(
        [
            reject,
            scripted_json(
                payload([row("C0"), row("C1"), row("C2", verse=True), row("C3", verse=True)])
            ),
        ]
    )
    result = await direct_episode(llm, None, plan(), tmp_path, "template")
    assert result["editor"] == "scripted"
    assert len(llm.requests) == 2
    assert llm.requests[1]["response_schema"] == ("__json_object__", {})
    assert "provider details not saved" not in (tmp_path / "editor_report.json").read_text()
