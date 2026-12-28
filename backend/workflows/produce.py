"""Real production job: M4–M7 sequentially on one approved execution claim."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from backend.agents.video_context import VideoFailed
from backend.core.config import Settings, StudioMode
from backend.core.models import EpisodeStatus
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import EpisodeState
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.produce_audio import (
    ProduceAudioRuntime,
    begin_production,
    run_storyboard_and_audio,
)
from backend.workflows.produce_video import VideoRuntime, preflight_renderer, run_video_stage
from backend.workflows.produce_visual import VisualRuntime, run_visual_stage

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProductionRuntime:
    mode: StudioMode
    audio: ProduceAudioRuntime
    visual: VisualRuntime
    video: VideoRuntime

    def __post_init__(self) -> None:
        if {self.audio.mode, self.visual.mode, self.video.mode} != {self.mode}:
            raise ValueError("All production adapters must agree on explicit demo/live mode")

    @classmethod
    def live(cls, settings: Settings) -> ProductionRuntime:
        return cls(
            StudioMode.LIVE,
            ProduceAudioRuntime.live(settings),
            VisualRuntime.live(settings),
            VideoRuntime.live(settings),
        )


async def run_produce(
    coordinator: WorkflowCoordinator,
    *,
    episode_id: UUID,
    revision: int,
    run_id: UUID,
    settings: Settings,
    runtime: ProductionRuntime,
) -> EpisodeState:
    work = await begin_production(
        coordinator,
        episode_id=episode_id,
        revision=revision,
        run_id=run_id,
        settings=settings,
        mode=runtime.mode,
    )
    try:
        if runtime.mode == StudioMode.LIVE:
            try:
                await preflight_renderer()
            except VideoFailed:
                return await coordinator.fail(
                    episode_id,
                    revision,
                    run_id,
                    work.claim_id,
                    safe_error="render_runtime_unavailable",
                )
        state = await run_storyboard_and_audio(work, settings, runtime.audio)
        if state.status == EpisodeStatus.FAILED:
            return state
        state = await run_visual_stage(work, runtime.visual)
        if state.status == EpisodeStatus.FAILED:
            return state
        return await run_video_stage(work, runtime.video)
    except Exception as exc:
        log.warning("Production failed (%s)", type(exc).__name__)
        try:
            await coordinator.fail(
                episode_id,
                revision,
                run_id,
                work.claim_id,
                safe_error="produce_stage_failed",
            )
        except StateConflict:
            # A previous stage may already have committed failure. Never overwrite a
            # completed/foreign run or launch replacement paid work.
            pass
        raise
