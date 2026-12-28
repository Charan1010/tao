from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.agents.storyboard import prepare_storyboard_context
from scripts.demo_storyboard import (
    _discover_m3_revisions,
    _load_snapshot,
    _scripted_storyboard,
    _select_workloads,
    run,
)

ROOT = Path(__file__).resolve().parents[1]
M4_FIXTURES = ROOT / "docs" / "Tao_M4" / "fixtures"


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
        {"family": "gita", "episode_id": "2a002002-f531-454a-9e23-5c430c187efa", "revision": 1},
        {"family": "unknown", "episode_id": str(uuid.uuid4()), "revision": 1},
    ]
    with pytest.raises(SystemExit, match="Missing legacy episodes: katha"):
        _select_workloads(workloads, episode_selection="both")


def _copy_fixture_snapshot(tmp_path: Path, family: str, episode_id: str) -> Path:
    source = M4_FIXTURES / family
    script_dir = (
        tmp_path / "artifacts" / episode_id / "revisions" / "0001" / "attempts" / "script-01"
    )
    script_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / "script.json", script_dir / "script.json")
    shutil.copy2(source / "script_context.json", script_dir / "script_context.json")
    shutil.copy2(source / "script_report.json", script_dir / "script_report.json")
    return script_dir


def test_load_snapshot_uses_correct_revision_parent(tmp_path):
    gita_dir = _copy_fixture_snapshot(tmp_path, "gita", "2a002002-f531-454a-9e23-5c430c187efa")
    loaded = _load_snapshot(
        gita_dir,
        m3_run_id="51839237702",
        artifact_name="azure-m3-scriptwriter-runs-51839237702",
    )
    assert loaded["episode_id"] == "2a002002-f531-454a-9e23-5c430c187efa"
    assert loaded["revision"] == 1


async def test_artifact_input_path_runs_both_episodes_offline_scripted(tmp_path):
    _copy_fixture_snapshot(tmp_path, "gita", "2a002002-f531-454a-9e23-5c430c187efa")
    _copy_fixture_snapshot(tmp_path, "katha", "32c49301-caa4-4a89-a1fb-1494fb999312")
    out_dir = tmp_path / "runs"
    args = SimpleNamespace(
        fixture="both",
        llm="scripted",
        model=None,
        authorize_paid_calls=False,
        fixture_mode=False,
        m3_artifact_dir=tmp_path,
        m3_run_id="51839237702",
        m3_artifact_name="azure-m3-scriptwriter-runs-51839237702",
        episode_selection="both",
        aspect_ratio="9:16",
        out=out_dir,
    )
    rc = await run(args)
    assert rc == 0
    for episode_id in (
        "2a002002-f531-454a-9e23-5c430c187efa",
        "32c49301-caa4-4a89-a1fb-1494fb999312",
    ):
        base = (
            out_dir / "artifacts" / episode_id / "revisions" / "0001" / "attempts" / "storyboard-01"
        )
        assert (base / "storyboard.json").exists()
        assert (base / "storyboard_report.json").exists()


def test_scripted_storyboard_defaults_quote_cards_to_null_asset():
    base = M4_FIXTURES / "gita"
    context = prepare_storyboard_context(
        script_json_bytes=(base / "script.json").read_bytes(),
        script_context=json.loads((base / "script_context.json").read_text(encoding="utf-8")),
        script_report=json.loads((base / "script_report.json").read_text(encoding="utf-8")),
        source={
            "mode": "fixture",
            "m3_run_id": "51839237702",
            "m3_artifact_name": "fixtures",
            "m3_artifact_path": str(base),
        },
        aspect_ratio="9:16",
    )
    payload = _scripted_storyboard(context)
    quote_shots = [shot for shot in payload["shots"] if shot["verse_overlay"] is not None]
    assert quote_shots
    assert all(shot["asset_id"] is None for shot in quote_shots)


def test_scripted_storyboard_splits_long_beat_into_multiple_shots():
    base = M4_FIXTURES / "katha"
    script_doc = json.loads((base / "script.json").read_text(encoding="utf-8"))
    long_line = (
        "Two paths open before us, one easy and immediate, one demanding and deep, "
        "and we hesitate, because comfort feels near, yet wisdom asks for patience, "
        "discipline, and trust in what matures over time."
    )
    target_beat = script_doc["story_beats"][0]["beat_id"]
    script_doc["story_beats"][0]["narration"] = long_line
    for segment in script_doc["canonical_spoken_sequence"]["segments"]:
        if segment["beat_id"] == target_beat and segment["kind"] == "narration":
            segment["text"] = long_line
            break
    context = prepare_storyboard_context(
        script_json_bytes=json.dumps(script_doc, ensure_ascii=False).encode("utf-8"),
        script_context=json.loads((base / "script_context.json").read_text(encoding="utf-8")),
        script_report=json.loads((base / "script_report.json").read_text(encoding="utf-8")),
        source={
            "mode": "fixture",
            "m3_run_id": "51839237702",
            "m3_artifact_name": "fixtures",
            "m3_artifact_path": str(base),
        },
        aspect_ratio="9:16",
    )
    payload = _scripted_storyboard(context)
    units_by_id = {unit.unit_id: unit for unit in context.units}
    beat_shots = [
        shot for shot in payload["shots"] if units_by_id[shot["unit_ids"][0]].beat_id == target_beat
    ]
    assert len(beat_shots) >= 2
    beat_unit_ids = [
        u.unit_id for u in context.units if u.beat_id == target_beat and u.kind == "narration"
    ]
    flattened = [unit_id for shot in beat_shots for unit_id in shot["unit_ids"]]
    assert flattened == beat_unit_ids
    expected_seconds = sum(units_by_id[uid].speech_seconds_estimate for uid in beat_unit_ids)
    planned_seconds = sum(
        sum(units_by_id[uid].speech_seconds_estimate for uid in shot["unit_ids"])
        for shot in beat_shots
    )
    assert planned_seconds == pytest.approx(expected_seconds, rel=0, abs=1e-6)


def test_arbitrary_m3_artifacts_selected_by_uuid_revision_not_title(tmp_path):
    first = str(uuid.uuid4())
    second = str(uuid.uuid4())
    for ep, revision, title in (
        (first, 3, "How should a Vedic student learn?"),
        (first, 8, "A tale from the Brihadaranyaka Upanishad"),
        (second, 4, "How can we act according to the Bhagavad Gita?"),
    ):
        _write_snapshot(tmp_path, ep, revision, title)
    rows = [
        _load_snapshot(path, m3_run_id="42", artifact_name="new")
        for path in _discover_m3_revisions(tmp_path)
    ]
    assert len(_select_workloads(rows, episode_selection="all")) == 3
    assert {r["family"] for r in rows} == {"unknown"}
    assert _select_workloads(rows, episode_selection=first + "/8")[0]["revision"] == 8
    with pytest.raises(SystemExit, match="Ambiguous"):
        _select_workloads(rows, episode_selection=first)
    with pytest.raises(SystemExit, match="Missing legacy episodes"):
        _select_workloads(rows, episode_selection="gita")
