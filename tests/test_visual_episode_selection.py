"""M6 selection is artifact-identity based, not scripture/title based."""

from argparse import Namespace
from pathlib import Path

import pytest

from backend.agents.visual_context import M3_FILES, M4_FILES, VisualFailed
from backend.storage.episode_selection import LEGACY_EPISODES
from scripts import demo_visual

OTHER = "f734e9f1-653f-48bb-b7fb-cc1d17eef051"


def _storyboard(root: Path, episode: str, revision: str) -> Path:
    path = root / "artifacts" / episode / "revisions" / revision / "attempts/storyboard-01"
    path.mkdir(parents=True)
    return path


def test_arbitrary_source_title_and_revision_load_matching_pinned_artifacts(tmp_path, monkeypatch):
    args = Namespace(
        m2_snapshot_root=tmp_path / "m2",
        m3_snapshot_root=tmp_path / "m3",
        m4_snapshot_root=tmp_path / "m4",
        m5_snapshot_root=None,
        m2_run_id="11",
        m3_run_id="22",
        m4_run_id="33",
        m5_run_id=None,
        episode_selection="all",
    )
    for rev in ("0002", "0007"):
        m4 = _storyboard(args.m4_snapshot_root, OTHER, rev)
        for filename in M4_FILES:
            (m4 / filename).write_text('{"source":{"script_title":"A lesson on dragonflies"}}')
        m3 = demo_visual._snapshot_path(args.m3_snapshot_root, OTHER, rev, "script")
        m3.mkdir(parents=True)
        for filename in M3_FILES:
            (m3 / filename).write_text('{"revision":"' + rev + '"}')
        m2 = demo_visual._snapshot_path(args.m2_snapshot_root, OTHER, rev, "research")
        m2.mkdir(parents=True)
        for filename in ("evidence.json", "mcp_receipts_index.json"):
            (m2 / filename).write_text('{"revision":"' + rev + '"}')
        (m2.parents[1] / "research_plan.json").write_text('{"revision":"' + rev + '"}')

    # The existing full source-contract validator is tested independently. This
    # isolates selection and ensures its arguments are the real artifact IDs.
    def prepare(files, **kwargs):
        assert b"dragonflies" in files["storyboard_context.json"]
        expected = f"{kwargs['revision']:04d}".encode()
        assert expected in files["script.json"] and expected in files["m2_evidence.json"]
        return kwargs

    monkeypatch.setattr(demo_visual, "prepare_visual_context", prepare)
    result = demo_visual.artifact_contexts(args)
    assert [(r["episode_id"], r["revision"]) for r in result] == [(OTHER, 2), (OTHER, 7)]
    args.episode_selection = OTHER
    with pytest.raises(VisualFailed, match="Ambiguous"):
        demo_visual.artifact_contexts(args)
    args.episode_selection = f"{OTHER}/7"
    result = demo_visual.artifact_contexts(args)
    assert result[0]["revision"] == 7 and len(result) == 1
    args.episode_selection = "gita"
    with pytest.raises(VisualFailed, match="Missing legacy"):
        demo_visual.artifact_contexts(args)


@pytest.mark.parametrize("selector", ["../x", OTHER + "/../x", OTHER + "/0", OTHER + "/10000"])
def test_selector_rejects_paths_and_invalid_revisions(tmp_path, selector):
    with pytest.raises(VisualFailed):
        demo_visual._discover_storyboards(tmp_path, selector)


def test_artifact_file_cannot_escape_snapshot(tmp_path):
    root = tmp_path / "snapshot"
    root.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    (root / "linked.json").symlink_to(outside)
    with pytest.raises(VisualFailed, match="escapes"):
        demo_visual._safe_read(root, root / "linked.json")


def test_legacy_aliases_are_identity_based(tmp_path):
    for family in ("gita", "katha"):
        episode = LEGACY_EPISODES[family]
        _storyboard(tmp_path, episode, "0001")
    _storyboard(tmp_path, OTHER, "0001")
    assert len(demo_visual._discover_storyboards(tmp_path, "both")) == 2
    assert len(demo_visual._discover_storyboards(tmp_path, "all")) == 3
    assert demo_visual._selected_families("all") == ["gita", "katha"]
    with pytest.raises(VisualFailed, match="Fixture"):
        demo_visual._selected_families(OTHER)
