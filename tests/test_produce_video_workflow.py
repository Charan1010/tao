"""Prove the demo compile guard and that M7 failure cannot mark a film complete."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.agents.video_context import Snapshot, VideoFailed, compile_episode
from backend.core.config import StudioMode
from backend.core.models import EpisodeStatus as S
from backend.workflows.contracts import Stage
from backend.workflows.produce_video import VideoRuntime, run_video_stage
from backend.workflows.produce_visual import run_visual_stage
from tests.test_produce_visual_workflow import prep, visuals


async def test_explicit_demo_plan_and_renderer_failure_keep_prior_artifacts(tmp_path, monkeypatch):
    c, work, _ = await prep(tmp_path, monkeypatch, "yoga")
    state = await run_visual_stage(work, visuals())
    assert state.next_stage == Stage.M7

    async def intentionally_failed_renderer(out: Path, scale: float, concurrency: int):
        plan = json.loads((out / "render_plan.json").read_text())
        assert plan["demo"] and plan["publication_blocked"]
        assert plan["source_id_kind"] == "application"
        assert plan["verse_groups"][0]["locus"] == "ys:1.2"
        snapshot = Snapshot(out.parent / "snapshots")
        with pytest.raises(VideoFailed, match="execution mode"):
            compile_episode(
                snapshot,
                snapshot,
                f"{work.episode_id}/{work.revision}",
                out.parent / "rejected",
                plan["pinned_runs"],
            )
        raise VideoFailed("test-only deliberate render failure")

    failed = await run_video_stage(
        work, VideoRuntime(StudioMode.DEMO, None, render=intentionally_failed_renderer)
    )
    assert failed.status == S.FAILED
    assert failed.next_stage == Stage.M7
    assert Stage.M7 not in failed.stage_manifests
    assert failed.stage_manifests == state.stage_manifests
    diagnostic = await c.read_failure_manifest(failed)
    assert diagnostic.failure_reason == "render_or_verification_failed"
    assert "failed_plan" in diagnostic.outputs


async def test_missing_renderer_is_detected_before_media_calls(tmp_path, monkeypatch):
    from dataclasses import replace
    from uuid import uuid4

    from backend.core.config import Settings
    from backend.storage.local import LocalArtifactStore
    from backend.storage.workflow_state import LocalStateStore
    from backend.workflows import produce
    from backend.workflows.contracts import EpisodeInput
    from backend.workflows.coordinator import WorkflowCoordinator
    from backend.workflows.produce import ProductionRuntime, run_produce
    from tests.test_produce_audio_workflow import runtime
    from tests.test_workflow_state import owner, run_draft

    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    user = owner()
    res = await c.create_episode(
        user,
        EpisodeInput(
            question="How does cosmic order relate to practice?",
            mode="live",
            draft_paid_authorized=True,
        ),
        idempotency_key=uuid4().hex,
    )
    # State-only test setup; no live provider is constructed or invoked.
    draft = await run_draft(c, res.state)
    state = await c.approve(
        draft.episode_id, user, 1, draft.candidate_script.sha256, authorize_paid_calls=True
    )
    calls = []

    def never(*args):
        calls.append(args)
        raise AssertionError("Missing renderer must block paid media/model setup")

    async def missing():
        raise VideoFailed("Chromium binary not installed")

    monkeypatch.setattr(produce, "preflight_renderer", missing)
    adapters = ProductionRuntime(
        StudioMode.LIVE,
        replace(
            runtime(),
            mode=StudioMode.LIVE,
            storyboard_model=never,
            narration_model=never,
            speech=never,
        ),
        replace(
            visuals(), mode=StudioMode.LIVE, director=never, reviewer=never, image_provider=never
        ),
        VideoRuntime(StudioMode.LIVE, never),
    )
    failed = await run_produce(
        c,
        episode_id=state.episode_id,
        revision=1,
        run_id=state.active_run_id,
        settings=Settings(_env_file=None, studio_mode="live"),
        runtime=adapters,
    )
    assert failed.status == S.FAILED
    assert failed.safe_error == "render_runtime_unavailable"
    assert Stage.M4 not in failed.stage_manifests
    assert not calls
