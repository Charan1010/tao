from __future__ import annotations

import io
import json
import shutil
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.agents.audio import AudioFailed
from backend.providers.azure_speech import SpeechEvent, SpeechSynthesisOutput
from scripts.demo_audio import (
    _classify_family,
    _discover_storyboard_attempts,
    _load_artifact_snapshot,
    main_async,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "docs" / "Tao_M5" / "fixtures"


def _copy_episode_snapshot(tmp_path: Path, family: str, episode_id: str) -> Path:
    source = FIXTURES / family
    target = (
        tmp_path / "artifacts" / episode_id / "revisions" / "0001" / "attempts" / "storyboard-01"
    )
    target.mkdir(parents=True, exist_ok=True)
    for name in (
        "script.json",
        "script_context.json",
        "script_report.json",
        "storyboard.json",
        "storyboard_context.json",
        "storyboard_report.json",
    ):
        shutil.copy2(source / name, target / name)
    return target


def _copy_episode_split_snapshot(tmp_path: Path, family: str, episode_id: str) -> tuple[Path, Path]:
    source = FIXTURES / family
    revision = "0001"
    m4_target = (
        tmp_path
        / "m4-input"
        / "artifacts"
        / episode_id
        / "revisions"
        / revision
        / "attempts"
        / "storyboard-01"
    )
    m3_target = (
        tmp_path
        / "m3-input"
        / "artifacts"
        / episode_id
        / "revisions"
        / revision
        / "attempts"
        / "script-01"
    )
    m4_target.mkdir(parents=True, exist_ok=True)
    m3_target.mkdir(parents=True, exist_ok=True)
    for name in ("storyboard.json", "storyboard_context.json", "storyboard_report.json"):
        shutil.copy2(source / name, m4_target / name)
    for name in ("script.json", "script_context.json", "script_report.json"):
        shutil.copy2(source / name, m3_target / name)
    return m4_target, m3_target


def _silent_wav_bytes(*, sample_rate_hz: int, total_samples: int) -> bytes:
    with io.BytesIO() as buffer:
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(sample_rate_hz)
            wav.writeframes(b"\x00" * total_samples * 2)
        return buffer.getvalue()


def test_discover_storyboard_attempts(tmp_path):
    _copy_episode_snapshot(tmp_path, "gita", "2a002002-f531-454a-9e23-5c430c187efa")
    attempts = _discover_storyboard_attempts(tmp_path)
    assert len(attempts) == 1
    assert attempts[0].name == "storyboard-01"


def test_load_artifact_snapshot_parses_episode_revision(tmp_path):
    attempt, _ = _copy_episode_split_snapshot(
        tmp_path, "katha", "32c49301-caa4-4a89-a1fb-1494fb999312"
    )
    row = _load_artifact_snapshot(
        attempt, m4_run_id="51860709263", m3_snapshot_root=tmp_path / "m3-input"
    )
    assert row["episode_id"] == "32c49301-caa4-4a89-a1fb-1494fb999312"
    assert row["revision"] == 1
    assert Path(row["script_dir"]).name == "script-01"
    assert Path(row["storyboard_dir"]).name == "storyboard-01"


def test_classify_family_uses_script_source_fields():
    gita_context = {
        "source": {
            "script_central_question": (
                "How can we act without attachment to results according to the Bhagavad Gita?"
            ),
            "script_title": "Acting Without Attachment: The Bhagavad Gita's Path to Freedom",
        }
    }
    katha_context = {
        "source": {
            "script_central_question": (
                "In Katha Upanishad, what is the difference between the good and the pleasant?"
            ),
            "script_title": "The Choice Between the Good and the Pleasant in Katha Upanishad",
        }
    }
    assert _classify_family(gita_context) == "gita"
    assert _classify_family(katha_context) == "katha"


async def test_main_async_fixture_mode_runs_both_episodes(tmp_path):
    args = SimpleNamespace(
        out_dir=str(tmp_path / "runs"),
        input_mode="fixture",
        snapshot_root=str(tmp_path),
        m3_snapshot_root="",
        m4_run_id="51860709263",
        episode_selection="both",
        voice="en-IN-NeerjaNeural",
        director_mode="deterministic",
        llm="scripted",
        model="",
        live=False,
        authorize_paid_calls=False,
    )
    rc = await main_async(args)
    assert rc == 0
    for episode_id in (
        "2a002002-f531-454a-9e23-5c430c187efa",
        "32c49301-caa4-4a89-a1fb-1494fb999312",
    ):
        base = (
            tmp_path
            / "runs"
            / "artifacts"
            / episode_id
            / "revisions"
            / "0001"
            / "attempts"
            / "audio-01"
        )
        assert (base / "narration.wav").exists()
        assert (base / "audio_timeline.json").exists()
    summary = json.loads(
        (tmp_path / "runs" / "m5_audio_run_summary.json").read_text(encoding="utf-8")
    )
    assert len(summary["results"]) == 2


async def test_main_async_fixture_llm_scripted_mode_runs_without_paid_calls(tmp_path):
    args = SimpleNamespace(
        out_dir=str(tmp_path / "runs"),
        input_mode="fixture",
        snapshot_root=str(tmp_path),
        m3_snapshot_root="",
        m4_run_id="51860709263",
        episode_selection="gita",
        voice="en-IN-NeerjaNeural",
        director_mode="llm",
        llm="scripted",
        model="",
        live=False,
        authorize_paid_calls=False,
    )
    rc = await main_async(args)
    assert rc == 0
    summary = json.loads(
        (tmp_path / "runs" / "m5_audio_run_summary.json").read_text(encoding="utf-8")
    )
    assert summary["results"][0]["director_mode_applied"] == "llm"


async def test_main_async_artifact_mode_with_split_m3_m4_layout_runs_both(tmp_path):
    _copy_episode_split_snapshot(tmp_path, "gita", "2a002002-f531-454a-9e23-5c430c187efa")
    _copy_episode_split_snapshot(tmp_path, "katha", "32c49301-caa4-4a89-a1fb-1494fb999312")
    args = SimpleNamespace(
        out_dir=str(tmp_path / "runs"),
        input_mode="artifact",
        snapshot_root=str(tmp_path / "m4-input"),
        m3_snapshot_root=str(tmp_path / "m3-input"),
        m4_run_id="51955216852",
        episode_selection="both",
        voice="en-IN-NeerjaNeural",
        director_mode="deterministic",
        llm="scripted",
        model="",
        live=False,
        authorize_paid_calls=False,
    )
    rc = await main_async(args)
    assert rc == 0
    summary = json.loads(
        (tmp_path / "runs" / "m5_audio_run_summary.json").read_text(encoding="utf-8")
    )
    assert [row["family"] for row in summary["results"]] == ["gita", "katha"]
    assert all(row["status"] == "ready" for row in summary["results"])


async def test_main_async_rejects_live_without_authorization(tmp_path):
    args = SimpleNamespace(
        out_dir=str(tmp_path / "runs"),
        input_mode="fixture",
        snapshot_root=str(tmp_path),
        m3_snapshot_root="",
        m4_run_id="51860709263",
        episode_selection="gita",
        voice="en-IN-NeerjaNeural",
        director_mode="deterministic",
        llm="scripted",
        model="",
        live=True,
        authorize_paid_calls=False,
    )
    with pytest.raises(SystemExit, match="requires --authorize-paid-calls"):
        await main_async(args)


async def test_main_async_persists_failed_attempt_with_ssml_and_diagnostics(tmp_path, monkeypatch):
    async def _failing_pipeline(**_: object):
        raise AudioFailed(
            "Azure Speech synthesis failed",
            partial_result={
                "context": {"source": {"mode": "fixture"}, "shots": []},
                "direction": {"voice": "en-IN-NeerjaNeural"},
                "ssml": "<speak>Smoke</speak>",
            },
            diagnostics={
                "provider_diagnostics": {"result_reason": "Canceled", "error_code": "ServiceError"}
            },
        )

    monkeypatch.setattr("scripts.demo_audio.run_audio_pipeline", _failing_pipeline)
    args = SimpleNamespace(
        out_dir=str(tmp_path / "runs"),
        input_mode="fixture",
        snapshot_root=str(tmp_path),
        m3_snapshot_root="",
        m4_run_id="51958236827",
        episode_selection="gita",
        voice="en-IN-NeerjaNeural",
        director_mode="deterministic",
        llm="scripted",
        model="",
        live=False,
        authorize_paid_calls=False,
    )
    rc = await main_async(args)
    assert rc == 1
    attempt_dir = (
        tmp_path
        / "runs"
        / "artifacts"
        / "2a002002-f531-454a-9e23-5c430c187efa"
        / "revisions"
        / "0001"
        / "attempts"
        / "audio-01"
    )
    assert (attempt_dir / "narration.ssml").exists()
    diagnostics = json.loads((attempt_dir / "audio_diagnostics.json").read_text(encoding="utf-8"))
    assert diagnostics["diagnostics"]["provider_diagnostics"]["result_reason"] == "Canceled"


async def test_workflow_contract_args_live_path_uses_expressive_ssml_and_real_wav(
    tmp_path, monkeypatch
):
    _copy_episode_split_snapshot(tmp_path, "gita", "2a002002-f531-454a-9e23-5c430c187efa")
    _copy_episode_split_snapshot(tmp_path, "katha", "32c49301-caa4-4a89-a1fb-1494fb999312")
    monkeypatch.setenv("AZURE_SPEECH_KEY", "dummy")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "eastus")
    captured_ssml: list[str] = []

    class _MockAzureSynth:
        def __init__(self, *, subscription_key: str, region: str, voice: str) -> None:
            assert subscription_key == "dummy"
            assert region == "eastus"
            assert voice == "en-IN-NeerjaNeural"
            self.voice = voice

        async def synthesize(self, *, ssml: str, shot_plans, output_wav_path=None):
            del output_wav_path
            captured_ssml.append(ssml)
            assert "<mstts:express-as" in ssml
            assert "contour=" in ssml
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
                events.append(
                    SpeechEvent(
                        event_type="word_boundary",
                        marker_id=None,
                        offset_ticks=int(round((start + 1000) / sample_rate * 10_000_000)),
                        duration_ticks=2_000_000,
                        text=f"w{idx}",
                        text_offset=idx,
                        word_length=2,
                        boundary_type="Word",
                    )
                )
            total_samples = starts[-1] + 18_000
            wav_bytes = _silent_wav_bytes(sample_rate_hz=sample_rate, total_samples=total_samples)
            return SpeechSynthesisOutput(
                wav_bytes=wav_bytes,
                sample_rate_hz=sample_rate,
                channels=1,
                sample_width_bytes=2,
                events=events,
                provider="azure-speech",
                voice=self.voice,
                character_count=200,
            )

    monkeypatch.setattr("scripts.demo_audio.AzureSpeechSynthesizer", _MockAzureSynth)
    args = SimpleNamespace(
        out_dir=str(tmp_path / "runs"),
        input_mode="artifact",
        snapshot_root=str(tmp_path / "m4-input"),
        m3_snapshot_root=str(tmp_path / "m3-input"),
        m4_run_id="51860709263",
        episode_selection="both",
        voice="\ten-IN-NeerjaNeural  ",
        director_mode="deterministic",
        llm="scripted",
        model="",
        live=True,
        authorize_paid_calls=True,
    )
    rc = await main_async(args)
    assert rc == 0
    assert len(captured_ssml) == 2
    assert any("<sub alias=" in ssml for ssml in captured_ssml)
    summary = json.loads(
        (tmp_path / "runs" / "m5_audio_run_summary.json").read_text(encoding="utf-8")
    )
    assert all(row["status"] == "ready" for row in summary["results"])
    for row in summary["results"]:
        base = (
            tmp_path
            / "runs"
            / "artifacts"
            / row["episode_id"]
            / "revisions"
            / "0001"
            / "attempts"
            / "audio-01"
        )
        timeline = json.loads((base / "audio_timeline.json").read_text(encoding="utf-8"))
        assert timeline["shots"][0]["start_sample"] == 0
        assert timeline["shots"][0]["start_marker_sample"] == 1200
        assert timeline["captions_available"] is True
        assert any(shot["verse_overlay"] is not None for shot in timeline["shots"])


async def test_live_workflow_supports_llm_director_mode_with_scripted_llm(tmp_path, monkeypatch):
    _copy_episode_split_snapshot(tmp_path, "gita", "2a002002-f531-454a-9e23-5c430c187efa")
    monkeypatch.setenv("AZURE_SPEECH_KEY", "dummy")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "eastus")

    class _MockAzureSynth:
        def __init__(self, *, subscription_key: str, region: str, voice: str) -> None:
            assert subscription_key == "dummy"
            assert region == "eastus"
            self.voice = voice

        async def synthesize(self, *, ssml: str, shot_plans, output_wav_path=None):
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
            wav_bytes = _silent_wav_bytes(sample_rate_hz=sample_rate, total_samples=total_samples)
            return SpeechSynthesisOutput(
                wav_bytes=wav_bytes,
                sample_rate_hz=sample_rate,
                channels=1,
                sample_width_bytes=2,
                events=events,
                provider="azure-speech",
                voice=self.voice,
                character_count=200,
            )

    monkeypatch.setattr("scripts.demo_audio.AzureSpeechSynthesizer", _MockAzureSynth)
    args = SimpleNamespace(
        out_dir=str(tmp_path / "runs"),
        input_mode="artifact",
        snapshot_root=str(tmp_path / "m4-input"),
        m3_snapshot_root=str(tmp_path / "m3-input"),
        m4_run_id="51860709263",
        episode_selection="gita",
        voice="en-IN-NeerjaNeural",
        director_mode="llm",
        llm="scripted",
        model="",
        live=True,
        authorize_paid_calls=True,
    )
    rc = await main_async(args)
    assert rc == 0
    summary = json.loads(
        (tmp_path / "runs" / "m5_audio_run_summary.json").read_text(encoding="utf-8")
    )
    assert summary["results"][0]["director_mode_applied"] == "llm"


def test_arbitrary_m4_snapshot_selected_by_exact_episode_revision(tmp_path):
    from scripts.demo_audio import _select_rows

    episode_ids = ["5e80aa54-5f2b-4b42-8fed-191bb97c2100", "13e09fc1-ea01-4aae-b435-5ae1daa9bc1a"]
    for episode, revision in [(episode_ids[0], 2), (episode_ids[0], 7), (episode_ids[1], 3)]:
        attempt = (
            tmp_path
            / "artifacts"
            / episode
            / "revisions"
            / f"{revision:04d}"
            / "attempts/storyboard-01"
        )
        attempt.mkdir(parents=True)
        for name in (
            "storyboard.json",
            "storyboard_context.json",
            "storyboard_report.json",
            "script.json",
            "script_context.json",
            "script_report.json",
        ):
            payload = {
                "source": {
                    "m3_episode_id": episode,
                    "m3_revision": revision,
                    "script_title": "What is wisdom in the Vedas?",
                }
            }
            (attempt / name).write_text(json.dumps(payload))
    rows = [
        _load_artifact_snapshot(path, m4_run_id="42", m3_snapshot_root=None)
        for path in _discover_storyboard_attempts(tmp_path)
    ]
    assert len(_select_rows(rows, "all")) == 3
    assert all(row["family"] == "unknown" for row in rows)
    assert _select_rows(rows, episode_ids[0] + "/0007")[0]["revision"] == 7
    assert _select_rows(rows, episode_ids[1])[0]["revision"] == 3
    with pytest.raises(SystemExit, match="Ambiguous"):
        _select_rows(rows, episode_ids[0])
