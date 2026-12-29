"""Exercise the exact archived reels when the pinned media pack is present."""

import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from backend.core.models import EpisodeStatus, JobMode
from backend.storage.interface import sha256_hex
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore
from backend.workflows import recorded_replay as replay
from backend.workflows.contracts import EpisodeInput, Stage
from backend.workflows.coordinator import WorkflowCoordinator
from tests.test_azure_storage import _cloud_config
from tests.test_workflow_state import owner


@pytest.mark.skipif(
    not replay.PACK.is_file(), reason="Original media pack is private; exercised separately"
)
@pytest.mark.parametrize("name, count", [("gita", 6), ("katha", 7)])
async def test_original_recorded_reel_uses_exact_media_and_approval(
    tmp_path: Path, name: str, count: int
):
    cfg = _cloud_config(tmp_path, studio_mode="demo", studio_replay_enabled=True)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    who = owner()
    state = (
        await c.create_episode(
            who, EpisodeInput(question=replay.QUESTIONS[name]), idempotency_key=name
        )
    ).state
    draft = await replay.run_recorded_replay(
        c,
        episode_id=state.episode_id,
        revision=1,
        run_id=state.active_run_id,
        mode=JobMode.DRAFT,
        settings=cfg,
    )
    assert draft.status == EpisodeStatus.AWAITING_APPROVAL
    approved = await c.approve(
        draft.episode_id, who, 1, draft.candidate_script.sha256, authorize_paid_calls=False
    )
    completed = await replay.run_recorded_replay(
        c,
        episode_id=state.episode_id,
        revision=1,
        run_id=approved.active_run_id,
        mode=JobMode.PRODUCE,
        settings=cfg,
    )
    assert completed.status == EpisodeStatus.COMPLETE
    with ZipFile(replay.PACK) as archive:
        source = replay.pack_manifest(archive)["episodes"][name]["stages"]
    m6 = await c.read_manifest(completed, Stage.M6, verify_outputs=True)
    assert sum(k.startswith("asset_") and k != "asset_manifest" for k in m6.outputs) == count
    for stage, role in [(Stage.M5, "narration_master"), (Stage.M7, "video")]:
        result = await c.read_manifest(completed, stage, verify_outputs=True)
        assert result.outputs[role].sha256 == source[stage.value][role]["sha256"]
    assert any(
        e.kind == "research_question_started"
        for e in await c.state.list_events(state.episode_id, after=0, limit=100)
    )


def test_recorded_pack_rejects_altered_artifact(tmp_path, monkeypatch):
    data = b"expected original bytes"
    manifest = json.dumps({"episodes": {}}).encode()
    monkeypatch.setattr(replay, "PACK_MANIFEST_SHA", sha256_hex(manifest))
    path = tmp_path / "pack.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", manifest)
        archive.writestr("image.png", b"altered")
    with ZipFile(path) as archive:
        assert replay.pack_manifest(archive) == {"episodes": {}}
        with pytest.raises(ValueError, match="hash mismatch"):
            replay.read_asset(
                archive, {"file": "image.png", "sha256": sha256_hex(data), "size": len(data)}
            )
