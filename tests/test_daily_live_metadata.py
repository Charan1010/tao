"""M8 bound artifact and independent review tests; synthetic media only."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.core.models import JobMode
from backend.storage.daily_execution_azure import AzureExecutionStore
from backend.storage.interface import json_bytes, revision_key
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import BlobPointer, Stage
from backend.workflows.daily import local_day
from backend.workflows.daily_live_metadata import (
    MetadataReview,
    prepare_live_m8,
    verify_prepared_m8,
)
from backend.workflows.daily_orchestration import DailyLiveDriver
from tests.test_daily_live_driver import ExecutionTable, RuntimeFixture
from tests.test_daily_live_policy import setup
from tests.test_instagram_derivative import media  # noqa: F401
from tests.test_workflow_state import manifest_for

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg tools unavailable"
)


class PackagingFixture(RuntimeFixture):
    def __init__(self, c, tmp_path, policy, video, *, block=False, review_block=False):
        super().__init__(c, tmp_path)
        self.policy, self.video, self.block, self.review_block = policy, video, block, review_block
        self.model_calls = self.judge_calls = self.derivative_calls = 0

    async def produce(self, state):
        claim = uuid4()
        state = await self.c.claim(
            state.episode_id, state.revision, state.active_run_id, JobMode.PRODUCE, claim
        )
        for stage in (Stage.M4, Stage.M5, Stage.M6):
            state = await self.c.publish_stage(await manifest_for(self.c, state, stage), claim)
        manifest = await manifest_for(self.c, state, Stage.M7)
        ref = await self.c.artifacts.put_bytes(
            revision_key(str(state.episode_id), state.revision, "fake-video", "fixture.mp4"),
            self.video,
            content_type="video/mp4",
        )
        video = BlobPointer(
            key=ref.key, sha256=ref.sha256, size=ref.size, content_type=ref.content_type
        )
        # Explicit fixture QC verdict; not asserted as a real render test.
        report = await self.c.artifacts.put_bytes(
            revision_key(str(state.episode_id), state.revision, "fake-video", "report.json"),
            json_bytes(
                {
                    "status": "ready_for_review",
                    "publication_blocked": self.block,
                    "sha256": video.sha256,
                    "audio_sync": {"silent_source": False},
                }
            ),
            content_type="application/json",
        )
        manifest.outputs = {
            "video": video,
            "render_report": BlobPointer(
                key=report.key,
                sha256=report.sha256,
                size=report.size,
                content_type=report.content_type,
            ),
        }
        await self.c.publish_stage(manifest, claim)

    def _guard(self, *args):
        outer = self

        class Guard:
            limits = SimpleNamespace(render_ceiling_microusd=100, max_render_seconds=60)

            async def reserve(self, *args):
                outer.derivative_calls += 1
                return object()

            async def unknown(self, *args, **kwargs):
                pass

        return Guard()

    def _model(self, stream, *args):
        outer = self

        class Model:
            async def complete(self, messages, **kwargs):
                outer.model_calls += 1
                payload = json.loads(messages[-1]["content"])
                first, last = payload["segments"][0], payload["segments"][-1]
                return SimpleNamespace(
                    content=json.dumps(
                        {
                            "title": "A quieter way to notice your mind",
                            "caption": "Pause and reflect on what shapes attention.",
                            "hashtags": ["#Yoga", "#Attention", "#Reflection"],
                            "grounding": [
                                {
                                    "field": field,
                                    "segment_id": seg["id"],
                                    "source_excerpt": seg["narration"],
                                    "evidence_ids": seg["evidence_ids"],
                                }
                                for field, seg in (("title", first), ("caption", last))
                            ],
                        }
                    )
                )

            async def aclose(self):
                pass

        return Model()

    async def _json(self, model, system, payload, output, name):
        self.judge_calls += 1
        return MetadataReview(
            metadata_sha256=payload["metadata_sha256"],
            script_sha256=payload["script_sha256"],
            video_sha256=payload["video_sha256"],
            fidelity=4,
            hook_quality=4,
            tags_relevance=4,
            blockers=("fixture rejects",) if self.review_block else (),
            rationale="Synthetic independent semantic verdict, not an actual evaluation.",
        )


@pytest.mark.parametrize("block,review_block", [(False, False), (True, False), (False, True)])
async def test_package_and_verify_exact_intent(tmp_path, media, block, review_block):  # noqa: F811
    c, owner, policy, _, _ = setup(tmp_path)
    runtime = PackagingFixture(c, tmp_path, policy, media, block=block, review_block=review_block)
    result = await DailyLiveDriver(
        AzureExecutionStore(ExecutionTable(), live=True, owner=policy.owner),
        c,
        runtime,
        runtime,
        runtime,
    ).run(
        policy,
        local_day(datetime.now(UTC)),
    )
    state = await c.read_owned(result.episode_id, owner)
    if block or review_block:
        with pytest.raises(StateConflict):
            await prepare_live_m8(runtime, state)
        assert not await c.artifacts.exists(
            revision_key(str(state.episode_id), state.revision, "m8", "prepared-index.json")
        )
        return
    prepared, pointer = await prepare_live_m8(runtime, state)
    assert prepared.intent.source_video.sha256 == result.final_video_sha256
    assert await verify_prepared_m8(c, state, prepared)
    assert await prepare_live_m8(runtime, state) == (prepared, pointer)
    assert (runtime.model_calls, runtime.judge_calls, runtime.derivative_calls) == (1, 1, 1)
    with pytest.raises(StateConflict):
        await verify_prepared_m8(
            c, state, prepared.model_copy(update={"caption": "changed caption"})
        )
