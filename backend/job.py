"""Job entrypoint: one execution = one mode (01 §2).

    python -m backend.job --episode-id <uuid> --mode draft|produce --revision 1 --run-id <uuid>

Values come from CLI args, falling back to EPISODE_ID / JOB_MODE / REVISION / RUN_ID env vars
(set per execution by the Azure job start override).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import uuid
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass

from backend.core.config import Settings, StorageKind, StudioMode, get_settings
from backend.core.logs import configure_logging, log_context
from backend.core.models import EpisodeStatus, JobMode
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.draft import DraftRuntime, run_draft
from backend.workflows.produce import ProductionRuntime, run_produce

log = logging.getLogger("backend.job")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_NOT_IMPLEMENTED = 3
EXIT_CONFIG = 4


@dataclass(frozen=True)
class RunArgs:
    episode_id: str
    mode: JobMode
    revision: int
    run_id: str
    demo_replay: bool = False


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a UUID: {value!r}") from exc


def _revision(value: str) -> int:
    try:
        rev = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}") from exc
    if not 1 <= rev <= 9999:
        raise argparse.ArgumentTypeError("revision must be 1..9999")
    return rev


def parse_args(argv: Sequence[str] | None = None) -> RunArgs:
    env = os.environ
    parser = argparse.ArgumentParser(prog="python -m backend.job")
    parser.add_argument("--episode-id", type=_uuid, default=env.get("EPISODE_ID"))
    parser.add_argument("--mode", choices=[m.value for m in JobMode], default=env.get("JOB_MODE"))
    parser.add_argument("--revision", type=_revision, default=env.get("REVISION"))
    parser.add_argument("--run-id", type=_uuid, default=env.get("RUN_ID"))
    parser.add_argument("--demo-replay", action="store_true")
    ns = parser.parse_args(argv)
    missing = [k for k in ("episode_id", "mode", "revision", "run_id") if getattr(ns, k) is None]
    if missing:
        parser.error(f"missing required values: {', '.join(missing)}")
    # Env-var defaults bypass argparse `type=`/`choices`, so validate them here as usage errors.
    if ns.mode not in {m.value for m in JobMode}:
        parser.error(f"invalid mode {ns.mode!r} (choose from draft, produce)")
    try:
        return RunArgs(
            episode_id=_uuid(str(ns.episode_id)),
            mode=JobMode(ns.mode),
            revision=_revision(str(ns.revision)),
            run_id=_uuid(str(ns.run_id)),
            demo_replay=ns.demo_replay,
        )
    except argparse.ArgumentTypeError as exc:
        parser.error(str(exc))


async def job_main(
    run: RunArgs,
    *,
    runtime: DraftRuntime | None = None,
    produce_runtime: ProductionRuntime | None = None,
) -> int:
    settings = get_settings()
    if settings.studio_public_demo_only:
        log.error("Jobs are disabled in public demo mode")
        return EXIT_CONFIG
    if run.demo_replay and settings.studio_mode != StudioMode.DEMO:
        log.error("Offline replay is unavailable in live mode")
        return EXIT_CONFIG
    injected = runtime if run.mode == JobMode.DRAFT else produce_runtime
    hosted_replay = settings.studio_mode == StudioMode.DEMO and settings.studio_replay_enabled
    if (
        injected is None
        and settings.studio_mode == StudioMode.DEMO
        and not (run.demo_replay or hosted_replay)
    ):
        log.error("Demo job requires an explicit offline replay runtime")
        return EXIT_CONFIG
    async with AsyncExitStack() as stack:
        if settings.studio_storage == StorageKind.AZURE:
            from backend.storage.azure_runtime import azure_storage_runtime

            azure = await stack.enter_async_context(azure_storage_runtime(settings))
            coordinator = azure.coordinator
        else:
            store = await asyncio.to_thread(LocalStateStore, settings.studio_data_dir)
            coordinator = WorkflowCoordinator(store, LocalArtifactStore(settings.studio_data_dir))
        return await _execute(
            run,
            settings,
            coordinator,
            runtime=runtime,
            produce_runtime=produce_runtime,
            injected=injected,
        )


async def _execute(
    run: RunArgs,
    settings: Settings,
    coordinator: WorkflowCoordinator,
    *,
    runtime: DraftRuntime | None,
    produce_runtime: ProductionRuntime | None,
    injected: DraftRuntime | ProductionRuntime | None,
) -> int:
    if run.demo_replay or (
        settings.studio_mode == StudioMode.DEMO and settings.studio_replay_enabled
    ):
        from backend.workflows.offline_replay import (
            corpus_for_question,
            draft_replay,
            production_replay,
        )

        state = (await coordinator.state.read(uuid.UUID(run.episode_id))).state
        if (
            state.input.mode != "demo"
            or state.active_run_id != uuid.UUID(run.run_id)
            or state.revision != run.revision
            or state.active_run.mode != run.mode
            or injected is not None
        ):
            log.error("Conflicting offline replay mode")
            return EXIT_CONFIG
        from backend.workflows.recorded_replay import run_recorded_replay, selected_question

        if selected_question(state.input.question):
            result = await run_recorded_replay(
                coordinator,
                episode_id=uuid.UUID(run.episode_id),
                revision=run.revision,
                run_id=uuid.UUID(run.run_id),
                mode=run.mode,
                settings=settings,
            )
            return (
                EXIT_OK
                if result.status in {EpisodeStatus.AWAITING_APPROVAL, EpisodeStatus.COMPLETE}
                else EXIT_FAILED
            )
        corpus = corpus_for_question(state.input.question)
        if run.mode == JobMode.DRAFT:
            runtime = draft_replay(corpus)
        else:
            produce_runtime = production_replay()
    if settings.studio_mode == StudioMode.LIVE and settings.studio_replay_enabled:
        state = (await coordinator.state.read(uuid.UUID(run.episode_id))).state
        if state.input.mode != "live" or state.active_run_id != uuid.UUID(run.run_id):
            log.error("Live worker mode does not match persisted reservation")
            return EXIT_CONFIG
    kwargs = {
        "episode_id": uuid.UUID(run.episode_id),
        "revision": run.revision,
        "run_id": uuid.UUID(run.run_id),
        "settings": settings,
    }
    if run.mode == JobMode.DRAFT:
        state = await run_draft(
            coordinator, runtime=runtime or DraftRuntime.live(settings), **kwargs
        )
    else:
        state = await run_produce(
            coordinator, runtime=produce_runtime or ProductionRuntime.live(settings), **kwargs
        )
    return (
        EXIT_OK
        if state.status
        in {
            EpisodeStatus.AWAITING_APPROVAL,
            EpisodeStatus.NEEDS_REVIEW,
            EpisodeStatus.COMPLETE,
        }
        else EXIT_FAILED
    )


def main(argv: Sequence[str] | None = None) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.studio_public_demo_only:
        log.error("Jobs are disabled in public demo mode")
        return EXIT_CONFIG
    try:
        run = parse_args(argv)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code else EXIT_OK
    with log_context(
        episode_id=run.episode_id, revision=run.revision, run_id=run.run_id, mode=run.mode.value
    ):
        log.info("Job execution starting (studio_mode=%s)", settings.studio_mode.value)
        if settings.studio_mode is StudioMode.LIVE:
            missing = settings.missing_settings_for(run.mode.value)
            if missing:
                log.error("Live %s run is missing settings: %s", run.mode.value, ", ".join(missing))
                return EXIT_CONFIG
        try:
            return asyncio.run(job_main(run))
        except Exception:
            log.exception("Job execution failed")
            return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
