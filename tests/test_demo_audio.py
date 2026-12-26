from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

from backend.agents.audio import AudioFailed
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
        m4_run_id="51860709263",
        episode_selection="both",
        voice="en-IN-NeerjaNeural",
        director_mode="deterministic",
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


async def test_main_async_persists_failed_attempt_with_ssml_and_diagnostics(tmp_path, monkeypatch):
    async def _failing_pipeline(**_: object):
        raise AudioFailed(
            "Azure Speech synthesis failed",
            partial_result={
                "context": {"source": {"mode": "fixture"}, "shot_plans": []},
                "direction": {"voice": "en-IN-NeerjaNeural"},
                "ssml": "<speak>Smoke</speak>",
            },
            diagnostics={
                "provider_diagnostics": {
                    "result_reason": "Canceled",
                    "error_code": "ServiceError",
                }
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
    report = json.loads((attempt_dir / "audio_report.json").read_text(encoding="utf-8"))
    assert report["status"] == "failed"
