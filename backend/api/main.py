"""FastAPI: authenticated request/approval/inspection; finite jobs run in other processes."""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path as FilePath
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import Field

from backend.api.auth import owner_for, require_mutation_origin
from backend.api.execution import JobStarter, LocalJobStarter
from backend.api.studio import (
    ArtifactDelivery,
    LocalArtifactDelivery,
    episode_summary,
    episode_view,
    resolve_artifact,
    resolve_visual_preview,
)
from backend.core.config import (
    APP_VERSION,
    ExecutorKind,
    Settings,
    StorageKind,
    StudioMode,
    get_settings,
)
from backend.core.logs import configure_logging
from backend.core.models import JobMode, StrictModel
from backend.storage.interface import ArtifactNotFound
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore, StateConflict, StateNotFound
from backend.workflows.contracts import EpisodeInput, EpisodeState, RunPhase, Stage
from backend.workflows.coordinator import WorkflowCoordinator

log = logging.getLogger(__name__)


class ApproveInput(StrictModel):
    revision: int = Field(ge=1, le=9999)
    script_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    authorize_paid_calls: bool = False


async def _launch(c: WorkflowCoordinator, starter: JobStarter, state: EpisodeState) -> None:
    try:
        result = await starter.start(state)
    except Exception as exc:
        # An error/timeout is not proof the external job failed to start.
        log.warning("Job launch outcome unknown (%s)", type(exc).__name__)
        await c.mark_start_unknown(state.episode_id, state.revision, state.active_run_id)
        return
    if result.outcome == "accepted":
        assert result.execution_ref
        await c.record_execution(
            state.episode_id, state.revision, state.active_run_id, result.execution_ref
        )
    elif result.outcome == "rejected":
        await c.mark_launch_failed(state.episode_id, state.revision, state.active_run_id)
    else:
        if result.operation_ref:
            await c.record_operation(
                state.episode_id, state.revision, state.active_run_id, result.operation_ref
            )
        await c.mark_start_unknown(state.episode_id, state.revision, state.active_run_id)


async def _reconcile_exit(
    coordinator: WorkflowCoordinator, starter: JobStarter, state: EpisodeState
) -> EpisodeState:
    run = state.active_run
    if run.phase not in {RunPhase.RESERVED, RunPhase.START_UNKNOWN, RunPhase.CLAIMED}:
        return state
    if run.operation_ref and not run.execution_ref:
        resolved = await starter.resolve_execution(state)
        if resolved:
            state = await coordinator.record_execution(
                state.episode_id, state.revision, run.run_id, resolved
            )
    code = await starter.observed_exit_code(state)
    if code is None:
        return state  # not proof of failure; never automatically re-dispatch
    # Re-read exact state after observed process exit. A successfully completed job may
    # have committed its final status while the caller was reading the earlier snapshot.
    latest = await coordinator.read_owned(state.episode_id, state.owner)
    if latest.active_run_id != run.run_id or latest.revision != state.revision:
        return latest
    phase = latest.active_run.phase
    if phase in {RunPhase.RESERVED, RunPhase.START_UNKNOWN}:
        return await coordinator.mark_launch_failed(latest.episode_id, latest.revision, run.run_id)
    if phase == RunPhase.CLAIMED and latest.active_run.claim_id is not None:
        try:
            return await coordinator.fail(
                latest.episode_id,
                latest.revision,
                run.run_id,
                latest.active_run.claim_id,
                safe_error="job_exited_before_checkpoint",
            )
        except StateConflict:
            return await coordinator.read_owned(latest.episode_id, latest.owner)
    return latest


def _validate_request(settings: Settings, inputs: EpisodeInput) -> None:
    if inputs.mode not in settings.supported_studio_modes():
        raise HTTPException(409, "Request mode does not match configured studio mode")
    if inputs.mode == StudioMode.DEMO:
        from backend.workflows.offline_replay import corpus_for_question

        try:
            from backend.workflows.recorded_replay import available_questions

            if inputs.question not in available_questions():
                corpus_for_question(inputs.question)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    elif settings.studio_executor == ExecutorKind.LOCAL and settings.missing_settings_for("draft"):
        raise HTTPException(503, "Draft provider is not configured")


def create_app(
    settings: Settings | None = None,
    *,
    coordinator: WorkflowCoordinator | None = None,
    job_starter: JobStarter | None = None,
    artifact_delivery: ArtifactDelivery | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    if settings.studio_public_demo_only:
        from backend.api.public_demo import create_public_app

        return create_public_app(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with AsyncExitStack() as stack:
            cloud = (
                settings.studio_storage == StorageKind.AZURE
                or settings.studio_executor == ExecutorKind.AZURE
            )
            if cloud:
                if (
                    settings.studio_storage != StorageKind.AZURE
                    or settings.studio_executor != ExecutorKind.AZURE
                ):
                    raise RuntimeError(
                        "Azure studio requires both durable storage and independent Azure jobs"
                    )
                if settings.studio_auth != "entra":
                    raise RuntimeError("Azure studio requires Entra authentication")
                if coordinator or job_starter or artifact_delivery:
                    if not (coordinator and job_starter and artifact_delivery):
                        raise RuntimeError("All injected cloud adapters must be supplied together")
                    app.state.coordinator = coordinator
                    app.state.starter = job_starter
                    app.state.delivery = artifact_delivery
                else:
                    import httpx2

                    from backend.api.azure_delivery import AzureArtifactDelivery
                    from backend.api.azure_execution import (
                        ARM_SCOPE,
                        AzureJobStarter,
                        AzureJobTarget,
                    )
                    from backend.storage.azure_runtime import azure_storage_runtime

                    runtime = await stack.enter_async_context(azure_storage_runtime(settings))
                    arm = await stack.enter_async_context(
                        httpx2.AsyncClient(trust_env=False, timeout=15)
                    )

                    async def arm_token() -> str:
                        return (await runtime.credential.get_token(ARM_SCOPE)).token

                    app.state.coordinator = runtime.coordinator
                    app.state.delivery = AzureArtifactDelivery(runtime.artifacts)
                    app.state.starter = AzureJobStarter(
                        draft=AzureJobTarget(
                            settings.azure_draft_job_resource_id or "",
                            settings.azure_job_container_name,
                        ),
                        produce=AzureJobTarget(
                            settings.azure_produce_job_resource_id or "",
                            settings.azure_job_container_name,
                        ),
                        token_provider=arm_token,
                        client=arm,
                    )
            else:
                if coordinator is None:
                    state = await asyncio.to_thread(LocalStateStore, settings.studio_data_dir)
                    blob = await asyncio.to_thread(LocalArtifactStore, settings.studio_data_dir)
                    app.state.coordinator = WorkflowCoordinator(state, blob)
                else:
                    app.state.coordinator = coordinator
                app.state.starter = job_starter or await asyncio.to_thread(
                    LocalJobStarter, settings
                )
                if artifact_delivery:
                    app.state.delivery = artifact_delivery
                elif isinstance(app.state.coordinator.artifacts, LocalArtifactStore):
                    app.state.delivery = LocalArtifactDelivery(app.state.coordinator.artifacts)
                else:
                    raise RuntimeError("No authorized artifact delivery adapter")
            yield

    cloud = settings.studio_executor == ExecutorKind.AZURE
    app = FastAPI(
        title="Tao",
        version=APP_VERSION,
        docs_url=None if cloud else "/api/docs",
        openapi_url=None if cloud else "/openapi.json",
        lifespan=lifespan,
    )

    @app.exception_handler(StateNotFound)
    @app.exception_handler(ArtifactNotFound)
    async def not_found(_request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": "Episode or artifact not found"}, status_code=404)

    @app.exception_handler(StateConflict)
    async def conflict(_request: Request, exc: StateConflict) -> JSONResponse:
        # Internal storage diagnostics can include keys; only a safe actionable message here.
        log.info("Studio state conflict (%s)", type(exc).__name__)
        return JSONResponse(
            {"detail": "State conflict; refresh the episode and verify the revision"},
            status_code=409,
        )

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        # In Azure the API deliberately has no inference keys. The exact deployed job
        # template is validated before dispatch, then the worker checks its own settings.
        missing = (
            {}
            if cloud
            else {mode: settings.missing_settings_for(mode) for mode in ("draft", "produce")}
        )
        return {
            "status": "ok",
            "version": APP_VERSION,
            "mode": settings.studio_mode.value,
            "storage": settings.studio_storage.value,
            "executor": settings.studio_executor.value,
            "demo": settings.studio_mode is StudioMode.DEMO,
            "live_ready": None if cloud else {mode: not names for mode, names in missing.items()},
            "provider_readiness": "validated_at_job_dispatch" if cloud else "local_credentials",
            "serving_enabled": settings.studio_serving_enabled,
            "live_missing_settings": missing,
        }

    @app.get("/api/config")
    async def config(request: Request) -> dict:
        owner_for(request, settings)
        samples = []
        recorded_samples = {}
        if "demo" in settings.supported_studio_modes():
            from backend.workflows.offline_replay import QUESTIONS
            from backend.workflows.recorded_replay import available_samples

            recorded_samples = available_samples()
            samples = list(recorded_samples) or list(QUESTIONS.values())
        return {
            "mode": settings.studio_mode.value,
            "supported_modes": settings.supported_studio_modes(),
            "demo_questions": samples,
            "recorded_samples": recorded_samples,
            "max_duration_seconds": min(180, settings.max_target_seconds),
            "private_review_only": True,
        }

    @app.post("/api/episodes", status_code=202)
    async def create(
        request: Request,
        inputs: EpisodeInput,
        idempotency_key: Annotated[str, Header(min_length=1, max_length=128)],
    ) -> dict:
        owner = owner_for(request, settings)
        require_mutation_origin(request, settings)
        _validate_request(settings, inputs)
        if inputs.mode == StudioMode.DEMO:
            from backend.workflows.recorded_replay import available_samples

            duration = available_samples().get(inputs.question)
            if duration is not None:
                inputs = inputs.model_copy(
                    update={"target_seconds": duration, "preview_scale": 0.5, "visual_style": 2}
                )
        if inputs.target_seconds > settings.max_target_seconds:
            raise HTTPException(422, "Requested duration exceeds configured budget")
        c: WorkflowCoordinator = request.app.state.coordinator
        starter: JobStarter = request.app.state.starter
        try:
            reservation = await c.create_episode(owner, inputs, idempotency_key=idempotency_key)
        except ValueError:
            raise HTTPException(400, "Invalid idempotency key or input") from None
        if reservation.should_start:
            await _launch(c, starter, reservation.state)
        state = await c.read_owned(reservation.state.episode_id, owner)
        return episode_summary(state)

    @app.get("/api/episodes")
    async def episodes(
        request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 30
    ) -> list[dict]:
        owner = owner_for(request, settings)
        c: WorkflowCoordinator = request.app.state.coordinator
        states = await c.state.list_owned(owner, limit=limit)
        return [episode_summary(s) for s in states]

    @app.get("/api/episodes/{episode_id}")
    async def episode(request: Request, episode_id: UUID) -> dict:
        owner = owner_for(request, settings)
        c: WorkflowCoordinator = request.app.state.coordinator
        state = await c.read_owned(episode_id, owner)
        state = await _reconcile_exit(c, request.app.state.starter, state)
        return await episode_view(c, state)

    @app.get("/api/episodes/{episode_id}/events")
    async def events(
        request: Request,
        episode_id: UUID,
        after: Annotated[int, Query(ge=0, le=2000)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 100,
    ) -> dict:
        owner = owner_for(request, settings)
        c: WorkflowCoordinator = request.app.state.coordinator
        await c.read_owned(episode_id, owner)
        rows = await c.state.list_events(episode_id, after=after, limit=limit)
        return {
            "events": [event.model_dump(mode="json") for event in rows],
            "cursor": rows[-1].sequence if rows else after,
        }

    @app.post("/api/episodes/{episode_id}/approve", status_code=202)
    async def approve(request: Request, episode_id: UUID, body: ApproveInput) -> dict:
        owner = owner_for(request, settings)
        require_mutation_origin(request, settings)
        c: WorkflowCoordinator = request.app.state.coordinator
        state = await c.read_owned(episode_id, owner)
        if state.input.mode not in settings.supported_studio_modes():
            raise HTTPException(409, "Episode mode does not match configured studio mode")
        if state.input.mode == StudioMode.LIVE:
            if not body.authorize_paid_calls:
                raise HTTPException(400, "Explicit paid production approval required")
            if settings.studio_executor == ExecutorKind.LOCAL and settings.missing_settings_for(
                JobMode.PRODUCE.value
            ):
                raise HTTPException(503, "Production provider is not configured")
        approved = await c.approve(
            episode_id,
            owner,
            body.revision,
            body.script_sha256,
            authorize_paid_calls=body.authorize_paid_calls,
        )
        await _launch(c, request.app.state.starter, approved)
        return episode_summary(await c.read_owned(episode_id, owner))

    @app.api_route(
        "/api/episodes/{episode_id}/revisions/{revision}/stages/{stage}/artifacts/{role}",
        methods=["GET", "HEAD"],
    )
    async def artifact(
        request: Request,
        episode_id: UUID,
        revision: int,
        stage: Stage,
        role: Annotated[str, Path(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")],
    ) -> Response:
        owner = owner_for(request, settings)
        c: WorkflowCoordinator = request.app.state.coordinator
        state = await c.read_owned(episode_id, owner)
        if revision != state.revision:
            raise StateNotFound("Artifact not found")
        pointer = await resolve_artifact(c, state, stage, role)
        return await request.app.state.delivery.respond(request, pointer)

    @app.api_route(
        "/api/episodes/{episode_id}/revisions/{revision}/visual-previews/{run_id}/{sequence}",
        methods=["GET", "HEAD"],
    )
    async def visual_preview(
        request: Request,
        episode_id: UUID,
        revision: int,
        run_id: UUID,
        sequence: Annotated[int, Path(ge=1, le=2000)],
    ) -> Response:
        owner = owner_for(request, settings)
        c: WorkflowCoordinator = request.app.state.coordinator
        state = await c.read_owned(episode_id, owner)
        if revision != state.revision:
            raise StateNotFound("Preview not found")
        pointer = await resolve_visual_preview(c, state, run_id, sequence)
        return await request.app.state.delivery.respond(request, pointer)

    # Same-origin build, no third-party scripts/CDN and no filesystem path from a client.
    studio_dist = FilePath(__file__).resolve().parents[2] / "frontend" / "dist"
    from backend.workflows.music import STILL_WATER

    asset_names = {
        "still-water-loop.mp3": "audio/mpeg",
        "studio.js": "text/javascript",
        "studio.css": "text/css",
        "devanagari.woff2": "font/woff2",
    }
    studio_headers = {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            "img-src 'self'; media-src 'self'; font-src 'self'; connect-src 'self'; "
            "base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'self'"
        ),
        # Easy Auth requires a Referer for same-origin authenticated mutations.
        # Never send the studio URL to another origin.
        "Referrer-Policy": "same-origin",
    }

    @app.get("/", include_in_schema=False)
    async def studio_page(request: Request) -> Response:
        owner_for(request, settings)
        page = studio_dist / "index.html"
        if not await asyncio.to_thread(page.is_file):
            return JSONResponse(
                {"detail": "Studio not built. Run npm ci and npm run build in frontend."},
                status_code=503,
            )
        return FileResponse(page, media_type="text/html", headers=studio_headers)

    @app.get("/studio-assets/{asset_name}", include_in_schema=False)
    async def studio_asset(request: Request, asset_name: str) -> Response:
        owner_for(request, settings)
        if asset_name not in asset_names:
            raise HTTPException(404, "Studio asset not found")
        path = (
            STILL_WATER
            if asset_name == "still-water-loop.mp3"
            else studio_dist / "assets" / asset_name
        )
        if not await asyncio.to_thread(path.is_file):
            raise HTTPException(404, "Studio asset not found")
        return FileResponse(path, media_type=asset_names[asset_name], headers=studio_headers)

    return app


app = create_app()
