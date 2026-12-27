from __future__ import annotations

import io
import json
import wave
from pathlib import Path

import pytest
from PIL import Image

from backend.agents.video_context import (
    EPISODES,
    PINS,
    Snapshot,
    VideoFailed,
    _camera,
    _caption_pages,
    _read_window,
    _token_alignment,
    _validate_intervals,
    compile_episode,
    digest,
    end_frame,
    frame_boundary,
)


def test_absolute_frames_for_actual_episodes():
    assert end_frame(2902460, 24000) == 3629
    assert end_frame(3734697, 24000) == 4669
    frames = [frame_boundary(s, 24000) for s in (0, 404886, 496986, 1059945)]
    assert frames == [0, 506, 621, 1325]
    assert sum(y - x for x, y in zip(frames, frames[1:], strict=False)) == 1325


def test_bad_intervals_and_path(tmp_path):
    with pytest.raises(VideoFailed):
        _validate_intervals([{"id": "A", "start_sample": 1, "end_sample": 20}], 20, "id")
    with Snapshot(tmp_path) as s, pytest.raises(VideoFailed, match="Unsafe"):
        s.get("../secret")


def test_canonical_display_alias_and_static_fallback():
    events = [
        {
            "text": "shre-yas",
            "start_sample": 100,
            "end_sample": 400,
            "boundary_type": "SpeechSynthesisBoundaryType.Word",
        },
        {
            "text": "choice",
            "start_sample": 700,
            "end_sample": 900,
            "boundary_type": "SpeechSynthesisBoundaryType.Word",
        },
    ]
    tokens = _token_alignment("Śreyas the choice.", events, {"shreyas": "sreyas"})
    assert tokens[0]["text"] == "Śreyas" and tokens[0]["start_sample"] == 100
    assert tokens[1]["start_sample"] is None
    assert tokens[2]["text"] == "choice." and tokens[2]["end_sample"] == 900
    pages = _caption_pages(tokens, 0, 1000, 1000)
    assert (
        pages[0]["text"] == "Śreyas the choice." and pages[0]["timing_kind"] == "partial_or_static"
    )


def test_measured_read_window_and_conservative_camera():
    import array

    words = [{"start_sample": 10, "end_sample": 100}, {"start_sample": 8750, "end_sample": 9000}]
    assert _read_window(words, 0, 10000, 1000, array.array("h", [0]) * 10000)["start_sample"] == 100
    assert _read_window(words, 0, 10000, 1000, array.array("h", [10000]) * 10000) is None
    assert _camera("slow_pan_left", None)["scale"] <= 1.04
    assert (
        _camera(
            "slow_pan_left",
            {
                "confidence": "high",
                "subject_rect": {"x": 0, "y": 0, "width": 1, "height": 1},
                "safe_crop_margin_pct": 0,
            },
        )["x"]
        == 0
    )


def _fixture(root: Path) -> tuple[Path, Path]:
    """Tiny deterministic test-only media, no copyrighted or private real assets."""
    ep = EPISODES["gita"]
    stem = f"artifacts/{ep}/revisions/0001/attempts"
    m5, m6 = root / "m5", root / "m6"
    p = m6 / stem / "visual-01"
    a = m5 / stem / "audio-01"
    a.mkdir(parents=True)
    (p / "source").mkdir(parents=True)

    def put(path, obj):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, ensure_ascii=False))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1, 2, 24000, 48000, "NONE", "not compressed"))
        w.writeframes(b"\0" * (48000 * 2))
    raw = buf.getvalue()
    (a / "narration.wav").write_bytes(raw)
    t = {
        "status": "ready",
        "synthetic": False,
        "source": {"episode_id": ep},
        "warnings": [],
        "audio": {
            "sample_rate_hz": 24000,
            "total_samples": 48000,
            "channels": 1,
            "sample_width_bytes": 2,
            "sha256": digest(raw),
        },
        "shots": [
            {"shot_id": "S001", "start_sample": 0, "end_sample": 24000},
            {"shot_id": "S002", "start_sample": 24000, "end_sample": 48000},
        ],
        "words": [
            {
                "text": "Test",
                "shot_id": "S001",
                "start_sample": 800,
                "end_sample": 5000,
                "boundary_type": "SpeechSynthesisBoundaryType.Word",
            }
        ],
    }
    put(a / "audio_timeline.json", t)
    (p / "source" / "audio_timeline.json").write_bytes((a / "audio_timeline.json").read_bytes())
    v = {
        "locus": "test:1",
        "work": "Test source",
        "original_text": "कर्म ।",
        "english_translation": "Test translation.",
        "translator": "Fixture",
        "translation_license": "Test",
        "source_url": "https://example.com",
    }
    put(
        p / "source" / "m2_evidence.json",
        {"evidence": [{**v, "verification_status": "verified_quote"}]},
    )
    ov = {"source": v}
    put(
        p / "source" / "storyboard.json",
        {
            "shots": [
                {"shot_id": "S001", "narration_text_exact": "Test.", "verse_overlay": None},
                {
                    "shot_id": "S002",
                    "narration_text_exact": "Test translation.",
                    "verse_overlay": ov,
                },
            ]
        },
    )
    put(p / "source" / "audio_direction.json", {"performance_spans": []})
    put(
        p / "source" / "script.json",
        {"canonical_spoken_sequence": {"spoken_text": "Test. Test translation."}},
    )
    source = {
        "episode_id": ep,
        "revision": 1,
        **{f"{k}_run_id": PINS[k] for k in ("m2", "m3", "m4", "m5")},
        "sha256": {f.name: digest(f.read_bytes()) for f in (p / "source").glob("*.json")},
    }
    put(p / "visual_context.json", {"source": source})
    img = p / "assets/A001/attempt-01/image.png"
    img.parent.mkdir(parents=True)
    Image.new("RGB", (64, 64), "brown").save(img)
    ih = digest(img.read_bytes())
    put(
        p / "asset_manifest.json",
        {
            "source": source,
            "visual_style": {"mode": "1"},
            "assets": [
                {
                    "asset_id": "A001",
                    "file": str(img.relative_to(m6 / "artifacts")),
                    "sha256": ih,
                    "width": 64,
                    "height": 64,
                    "status": "needs_review",
                }
            ],
        },
    )
    cues = [
        {
            "cue_id": "S001",
            "parent_shot_id": "S001",
            "asset_id": "A001",
            "asset_sha256": ih,
            "asset_status": "needs_review",
            "start_sample": 0,
            "end_sample": 24000,
            "sample_rate_hz": 24000,
            "motion": "slow_pan_left",
            "transition": "cut",
            "verse_overlay": None,
        },
        {
            "cue_id": "S002",
            "parent_shot_id": "S002",
            "asset_id": None,
            "asset_sha256": None,
            "asset_status": "programmatic_card",
            "start_sample": 24000,
            "end_sample": 48000,
            "sample_rate_hz": 24000,
            "motion": "static",
            "transition": "cut",
            "verse_overlay": ov,
        },
    ]
    put(
        p / "shot_visual_manifest.json",
        {
            "source": source,
            "visual_style": {"mode": "1"},
            "visual_cues": cues,
            "technical_handoff_ready": True,
            "publication_blocked": True,
        },
    )
    put(
        p / "cinematic_sequence_manifest.json",
        {"source": source, "visual_cues": cues, "assessment": None, "visual_style": {"mode": "1"}},
    )
    put(
        p / "visual_report.json",
        {
            "technical_handoff_ready": True,
            "publication_blocked": True,
            "quality_warnings": [{"asset_id": "A001"}],
            "visual_style": {"mode": "1"},
        },
    )
    return m5, m6


def test_compile_preserves_audio_verse_warnings_and_frames(tmp_path):
    m5, m6 = _fixture(tmp_path)
    with Snapshot(m5) as a, Snapshot(m6) as b:
        result = compile_episode(a, b, "gita", tmp_path / "out")
    assert result["duration_frames"] == 60
    assert result["cues"][0]["end_frame"] == result["cues"][1]["start_frame"] == 30
    assert result["verse_groups"][0]["sanskrit"] == "कर्म ।"
    assert result["publication_blocked"] and result["technical_handoff_ready"]
    assert result["quality_warnings"][0]["asset_id"] == "A001"
    assert (
        digest((tmp_path / "out/public/media/narration.wav").read_bytes())
        == result["audio"]["sha256"]
    )


def test_compile_wrong_pins_or_corrupt_media_fails(tmp_path):
    m5, m6 = _fixture(tmp_path)
    with Snapshot(m5) as a, Snapshot(m6) as b, pytest.raises(VideoFailed, match="Pinned"):
        compile_episode(a, b, "gita", tmp_path / "out", {**PINS, "m5": "123"})
    wav = next(m5.rglob("narration.wav"))
    wav.write_bytes(wav.read_bytes() + b"bad")
    with Snapshot(m5) as a, Snapshot(m6) as b, pytest.raises(VideoFailed, match="WAV hash"):
        compile_episode(a, b, "gita", tmp_path / "out")


def test_audio_qc_detects_shift():
    import array

    from backend.agents.video_qc import envelope_alignment

    signal = array.array("h", [0] * 24000)
    for i in range(1000, 24000):
        signal[i] = int((i // 1000 % 7) * 300)
    same = envelope_alignment(signal, signal, 12000)
    assert same["envelope_correlation"] == 1 and same["lag_seconds"] == 0
    shifted = array.array("h", [0] * 720) + signal[:-720]
    with pytest.raises(VideoFailed, match="alignment"):
        envelope_alignment(signal, shifted, 12000)
