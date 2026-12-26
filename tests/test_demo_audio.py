from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

from scripts.demo_audio import _discover_storyboard_attempts, _load_artifact_snapshot, main_async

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


def test_discover_storyboard_attempts(tmp_path):
    _copy_episode_snapshot(tmp_path, "gita", "2a002002-f531-454a-9e23-5c430c187efa")
    attempts = _discover_storyboard_attempts(tmp_path)
    assert len(attempts) == 1
    assert attempts[0].name == "storyboard-01"


def test_load_artifact_snapshot_parses_episode_revision(tmp_path):
    attempt = _copy_episode_snapshot(tmp_path, "katha", "32c49301-caa4-4a89-a1fb-1494fb999312")
    row = _load_artifact_snapshot(attempt, m4_run_id="51860709263")
    assert row["episode_id"] == "32c49301-caa4-4a89-a1fb-1494fb999312"
    assert row["revision"] == 1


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
