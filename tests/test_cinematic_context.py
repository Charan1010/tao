"""Verify M7 model context links measured media to immutable upstream data."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from backend.agents.cinematic_context import build_editor_context
from backend.agents.video_context import EPISODES, Snapshot, VideoFailed, compile_episode, digest
from tests.test_video_context import _fixture, ordinary_m6_fixture


def editor_fixture(root: Path) -> tuple[Path, Path]:
    """Extend the deterministic fixture with actual context-shaped records."""
    m5, m6 = _fixture(root)
    stem = f"artifacts/{EPISODES['gita']}/revisions/0001/attempts"
    v = m6 / stem / "visual-01"
    a = m5 / stem / "audio-01"

    def load(path):
        return json.loads(path.read_text())

    def put(path, obj):
        path.write_text(json.dumps(obj, ensure_ascii=False))

    timeline = load(a / "audio_timeline.json")
    timeline["spans"] = [
        {
            "span_id": "V001",
            "shot_id": "S001",
            "beat_id": "B01",
            "text": "Test.",
            "start_sample": 800,
            "end_sample": 5000,
        }
    ]
    timeline["units"] = [
        {
            "unit_id": "U001",
            "beat_id": "B01",
            "shot_id": "S001",
            "start_sample": None,
            "end_sample": None,
            "timing_source": "unavailable",
        }
    ]
    put(a / "audio_timeline.json", timeline)
    (v / "source/audio_timeline.json").write_bytes((a / "audio_timeline.json").read_bytes())
    put(
        v / "source/audio_direction.json",
        {
            "performance_spans": [
                {
                    "span_id": "V001",
                    "shot_id": "S001",
                    "beat_id": "B01",
                    "unit_ids": ["U001"],
                    "text": "Test.",
                    "intent": "reflective",
                    "style": "empathetic",
                }
            ]
        },
    )
    source = load(v / "visual_context.json")["source"]
    source["sha256"] = {f.name: digest(f.read_bytes()) for f in (v / "source").glob("*.json")}
    for name in ("asset_manifest", "shot_visual_manifest", "cinematic_sequence_manifest"):
        envelope = load(v / (name + ".json"))
        envelope["source"] = source
        put(v / (name + ".json"), envelope)
    approved = load(v / "source/storyboard.json")["shots"]
    research = {
        "plan": {"topic": "test"},
        "evidence_registry": {"M2:E01": {"locus": "test:1", "original_text": "कर्म ।"}},
        "evidence_aliases": {"M3:E01": "M2:E01"},
        "claim_mappings": [],
        "research_findings": [],
        "graph_context": [],
        "supplementary_context": [],
        "coverage": {},
        "m2_handoff": {},
        "m2_assessments": [],
    }
    put(
        v / "visual_context.json",
        {
            "source": source,
            "episode": {"title": "Fixture", "through_line": "Reflection"},
            "research": research,
            "units": {"U001": {"unit_id": "U001", "beat_id": "B01"}},
            "beats": {"B01": {"purpose": "Reflect", "visual_intent": {"mood": "calm"}}},
            "ordered_shots": approved,
            "treatment": {"mood": "calm"},
            "storyboard_editorial_notes": [],
            "upstream_issues": [],
        },
    )
    put(
        v / "visual_direction_applied.json",
        {
            "episode_look": {"palette": "golden"},
            "asset_directions": [
                {"asset_id": "A001", "purpose": "Reflect", "composition": "centered"}
            ],
        },
    )
    return m5, m6


def test_context_links_one_selected_picture_actual_clock_and_source(tmp_path):
    m5, m6 = editor_fixture(tmp_path)
    with Snapshot(m5) as a, Snapshot(m6) as b:
        out = tmp_path / "out"
        plan = compile_episode(a, b, "gita", out)
        ctx, parts = build_editor_context(b, plan, out)
        assert ctx["cues"][0]["next_cue_id"] == "S002"
        assert ctx["cues"][1]["previous_cue_id"] == "S001"
        assert ctx["clock"]["total_samples"] == 48000
        assert ctx["performance_spans"]["V001"]["start_sample"] == 800
        assert ctx["shots"]["S001"]["narration_text_exact"] == "Test."
        assert ctx["measured_words"]["by_shot"]["S001"] == [["Test", 800, 5000]]
        assert ctx["units"]["U001"]["start_sample"] is None
        assert ctx["verse_groups"][0]["sanskrit"] == "कर्म ।"
        assert ctx["publication_blocked"]
        assert ctx["geometry"] == {}
        assert len(parts) == 2 and "A001" in parts[0]["text"]
        url = parts[1]["image_url"]["url"]
        assert url.startswith("data:image/jpeg;base64,")
        with Image.open(io.BytesIO(base64.b64decode(url.split(",")[1]))) as thumbnail:
            assert thumbnail.size == (64, 64)
        # A changed private render file cannot be silently sent to the model.
        (out / "public/media/A001.png").write_bytes(b"wrong image bytes")
        with pytest.raises(VideoFailed, match="changed selected image"):
            build_editor_context(b, plan, out)


def test_invalidated_geometry_and_transitions_not_forwarded(tmp_path):
    m5, m6 = editor_fixture(tmp_path)
    seq_path = next(m6.rglob("cinematic_sequence_manifest.json"))
    seq = json.loads(seq_path.read_text())
    geometry = {
        "asset_id": "A001",
        "focal_x": 0.5,
        "focal_y": 0.5,
        "subject_rect": {"x": 0.2, "y": 0.2, "width": 0.6, "height": 0.6},
        "caption_safe_rect": None,
        "safe_crop_margin_pct": 10,
        "screen_direction": "center",
        "confidence": "high",
        "notes": "fixture subject",
    }
    transition = {
        "from_cue_id": "S001",
        "to_cue_id": "S002",
        "bridge": "fixture transition",
        "recommended_transition": "cut",
        "risk": "low",
        "notes": "fixture notes",
    }
    seq["assessment"] = {"geometry": [geometry], "transitions": [transition]}
    seq_path.write_text(json.dumps(seq))
    out = tmp_path / "out"
    with Snapshot(m5) as a, Snapshot(m6) as b:
        plan = compile_episode(a, b, "gita", out)
        ctx, _ = build_editor_context(b, plan, out)
    assert set(ctx["geometry"]) == {"A001"}
    assert ctx["transitions"] == [transition]

    seq["geometry_invalidated_asset_ids"] = ["A001"]
    seq["transition_guidance_invalidated_cue_ids"] = ["S001"]
    seq_path.write_text(json.dumps(seq))
    with Snapshot(m6) as b:
        ctx, _ = build_editor_context(b, plan, out)
    assert ctx["geometry"] == {} and ctx["transitions"] == []


def test_editor_supports_ordinary_measured_m6_without_sequence(tmp_path):
    m5, m6 = editor_fixture(tmp_path)
    ordinary_m6_fixture(m6)
    out = tmp_path / "out"
    with Snapshot(m5) as a, Snapshot(m6) as b:
        plan = compile_episode(a, b, "gita", out)
        ctx, parts = build_editor_context(b, plan, out)
    assert ctx["geometry"] == {} and ctx["transitions"] == []
    assert ctx["cues"][0]["next_cue_id"] == "S002"
    assert len(parts) == 2
