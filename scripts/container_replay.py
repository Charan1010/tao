"""CI-only, unbilled container boundary smoke; never used by Azure production.

Runs reservation or exact approval in a short helper process. Real draft/produce jobs
run separately via the Docker image entrypoint. A local named volume is *only* a CI
filesystem substitute; production uses Azure Table/Blob and no shared mount.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from uuid import UUID

from backend.api.auth import _LOCAL_OWNER
from backend.core.config import StorageKind, StudioMode, get_settings
from backend.core.models import EpisodeStatus
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore
from backend.workflows.contracts import EpisodeInput, Stage
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.offline_replay import QUESTIONS


async def main(args):
    settings = get_settings()
    if settings.studio_mode != StudioMode.DEMO or settings.studio_storage != StorageKind.LOCAL:
        raise SystemExit("Container replay is only for explicit local offline demo")
    coordinator = WorkflowCoordinator(
        LocalStateStore(settings.studio_data_dir), LocalArtifactStore(settings.studio_data_dir)
    )
    if args.action == "reserve":
        r = await coordinator.create_episode(
            _LOCAL_OWNER,
            EpisodeInput(question=QUESTIONS["yoga"], target_seconds=15, preview_scale=0.25),
            idempotency_key="image-boundary-smoke",
        )
        assert r.should_start
        state = r.state
    elif args.action == "approve":
        state = await coordinator.read_owned(UUID(args.episode_id), _LOCAL_OWNER)
        assert state.status == EpisodeStatus.AWAITING_APPROVAL
        state = await coordinator.approve(
            state.episode_id,
            _LOCAL_OWNER,
            state.revision,
            state.candidate_script.sha256,
            authorize_paid_calls=False,
        )
    else:
        state = await coordinator.read_owned(UUID(args.episode_id), _LOCAL_OWNER)
        assert state.status == EpisodeStatus.COMPLETE
        assert len(state.stage_manifests) == len(Stage)
        for stage in Stage:
            await coordinator.read_manifest(state, stage, verify_outputs=True)
        m7 = await coordinator.read_manifest(state, Stage.M7)
        report = json.loads(await coordinator.artifacts.get_bytes(m7.outputs["render_report"].key))
        assert (
            report["demo"]
            and report["publication_blocked"]
            and report["audio_sync"]["silent_source"]
        )
        assert report["sha256"] == m7.outputs["video"].sha256
        print(json.dumps({"frames": report["frames"], "video_sha256": report["sha256"]}))
        return
    print(
        json.dumps(
            {
                "episode_id": str(state.episode_id),
                "revision": state.revision,
                "run_id": str(state.active_run_id),
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("reserve", "approve", "verify"))
    parser.add_argument("--episode-id")
    asyncio.run(main(parser.parse_args()))
