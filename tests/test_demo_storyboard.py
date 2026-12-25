from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from scripts.demo_storyboard import _discover_m3_revisions, _select_workloads


def _write_snapshot(base: Path, episode_id: str, revision: int, central_question: str) -> Path:
    script_dir = (
        base / "artifacts" / episode_id / "revisions" / f"{revision:04d}" / "attempts" / "script-01"
    )
    script_dir.mkdir(parents=True, exist_ok=True)
    (script_dir / "script.json").write_text(
        json.dumps(
            {
                "schema_version": "1",
                "central_question": central_question,
                "canonical_spoken_sequence": {"segments": [], "speech_seconds_estimate": 0.0},
                "story_beats": [],
            }
        ),
        encoding="utf-8",
    )
    (script_dir / "script_context.json").write_text(
        json.dumps({"episode": {"question": central_question}, "evidence_candidates": []}),
        encoding="utf-8",
    )
    (script_dir / "script_report.json").write_text(json.dumps({"provenance": {}}), encoding="utf-8")
    return script_dir


def test_discover_m3_revisions_finds_script_attempt_dirs(tmp_path):
    episode_id = str(uuid.uuid4())
    script_dir = _write_snapshot(
        tmp_path,
        episode_id,
        1,
        "How can we act without attachment to results according to the Bhagavad Gita?",
    )
    paths = _discover_m3_revisions(tmp_path)
    assert paths == [script_dir]


def test_select_workloads_requires_requested_families():
    workloads = [
        {"family": "gita", "episode_id": str(uuid.uuid4())},
        {"family": "unknown", "episode_id": str(uuid.uuid4())},
    ]
    with pytest.raises(SystemExit, match="missing episodes: katha"):
        _select_workloads(workloads, episode_selection="both")
