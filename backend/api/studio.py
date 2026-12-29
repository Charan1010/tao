"""Owner-visible view of actual committed stage manifests; no raw filesystem paths."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from fastapi import Request
from fastapi.responses import FileResponse, Response

from backend.core.models import EpisodeStatus as Status
from backend.core.models import JobMode
from backend.providers.azure_image import MAX_IMAGE_BYTES
from backend.storage.interface import get_json, revision_key
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import StateNotFound
from backend.workflows.contracts import STAGES, BlobPointer, EpisodeState, Stage, StageManifest
from backend.workflows.coordinator import WorkflowCoordinator

# Do not expose internal model transcript, raw attempts or renderer logs to the UI.
# Actual MCP receipts are public-source, owner-authorized data, never executable instructions.
_VISIBLE = {
    Stage.M0: {"input"},
    Stage.M1: {"catalog", "compatibility"},
    Stage.M2: {"plan", "evidence", "receipt_index"},
    Stage.M3: {"script", "review", "markdown"},
    Stage.M4: {"storyboard", "report", "markdown", "context"},
    Stage.M5: {
        "narration_master",
        "measured_timeline",
        "waveform",
        "direction",
        "direction_report",
        "report",
        "speech_events",
        "ssml",
        "markdown",
    },
    Stage.M6: {
        "asset_manifest",
        "shot_manifest",
        "contact_sheet",
        "context",
        "report",
        "direction",
        "sequence",
        "inserts",
        "direction_report",
    },
    Stage.M7: {"video", "render_report", "plan", "motion_plan", "editor_report"},
}
_SAFE_TYPES = {
    "application/json",
    "audio/wav",
    "image/png",
    "image/jpeg",
    "video/mp4",
    "text/markdown",
    "text/plain",
    "application/ssml+xml",
}


def visible_role(stage: Stage, role: str, pointer: BlobPointer) -> bool:
    if pointer.content_type not in _SAFE_TYPES:
        return False
    if role in _VISIBLE[stage]:
        return True
    return bool(
        (stage == Stage.M2 and re.fullmatch(r"receipt_R\d{2,3}", role))
        or (stage == Stage.M5 and re.fullmatch(r"recitation-\d{2}_(?:wav|ssml)", role))
        or (stage == Stage.M6 and re.fullmatch(r"asset_[AI]\d+", role))
    )


@dataclass(frozen=True)
class ArtifactView:
    role: str
    sha256: str
    size_bytes: int
    content_type: str
    url: str

    @classmethod
    def from_pointer(
        cls, state: EpisodeState, stage: Stage, role: str, pointer: BlobPointer
    ) -> ArtifactView:
        return cls(
            role,
            pointer.sha256,
            pointer.size,
            pointer.content_type,
            f"/api/episodes/{state.episode_id}/revisions/{state.revision}/stages/{stage.value}"
            f"/artifacts/{role}",
        )


class ArtifactDelivery(Protocol):
    async def respond(self, request: Request, pointer: BlobPointer) -> Response: ...


class LocalArtifactDelivery:
    def __init__(self, store: LocalArtifactStore) -> None:
        self.store = store

    async def respond(self, request: Request, pointer: BlobPointer) -> Response:
        path = await self.store.verified_file(pointer.key, pointer.size, pointer.sha256)
        content_type = pointer.content_type
        if content_type in {"text/markdown", "application/ssml+xml"}:
            content_type = "text/plain"
        return FileResponse(
            path,
            media_type=content_type,
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )


async def stage_manifest(
    coordinator: WorkflowCoordinator, state: EpisodeState, stage: Stage
) -> StageManifest | None:
    if stage in state.stage_manifests:
        return await coordinator.read_manifest(state, stage)
    if state.next_stage == stage and state.review_manifest:
        return await coordinator.read_review_manifest(state)
    if state.next_stage == stage and state.failure_manifest:
        return await coordinator.read_failure_manifest(state)
    return None


async def resolve_artifact(
    coordinator: WorkflowCoordinator, state: EpisodeState, stage: Stage, role: str
) -> BlobPointer:
    manifest = await stage_manifest(coordinator, state, stage)
    pointer = manifest.outputs.get(role) if manifest else None
    if not pointer or not visible_role(stage, role, pointer):
        raise StateNotFound("Artifact not found")
    return pointer


async def resolve_visual_preview(
    coordinator: WorkflowCoordinator, state: EpisodeState, run_id: UUID, sequence: int
) -> BlobPointer:
    """Resolve one immutable, owner-authorized image event (never a raw path)."""
    if run_id != state.active_run_id or state.active_run.mode != JobMode.PRODUCE:
        raise StateNotFound("Preview not found")
    rows = await coordinator.state.list_events(state.episode_id, after=sequence - 1, limit=1)
    if not rows:
        raise StateNotFound("Preview not found")
    event = rows[0]
    if (
        event.sequence != sequence
        or event.episode_id != state.episode_id
        or event.revision != state.revision
        or event.run_id != run_id
        or event.stage != Stage.M6
        or event.kind not in ("visual_asset_selected", "visual_asset_preview")
    ):
        raise StateNotFound("Preview not found")
    payload = event.payload
    aid = payload.get("asset_id")
    attempt = payload.get("attempt")
    content_type = payload.get("content_type")
    size = payload.get("size_bytes")
    expected_review = "synthetic_fixture" if state.input.mode == "demo" else "critic_pass"
    selected = event.kind == "visual_asset_selected"
    if (
        payload.get("status") != ("selected" if selected else "preview")
        or (selected and payload.get("review_status") != expected_review)
        or not isinstance(aid, str)
        or not re.fullmatch(r"[AI]\d{1,6}", aid)
        or type(attempt) is not int
        or not 1 <= attempt <= 3
        or content_type not in ("image/png", "image/jpeg")
        or type(size) is not int
        or not 1 <= size <= MAX_IMAGE_BYTES
    ):
        raise StateNotFound("Preview not found")
    prefix = revision_key(
        str(state.episode_id),
        state.revision,
        "attempts",
        "visual-01",
        "assets",
        aid,
        f"attempt-{attempt:02d}",
    )
    # The path comes only from a scoped event. The generation receipt must agree;
    # a selected event additionally requires the recorded critic verdict.
    if selected:
        review = await get_json(coordinator.artifacts, prefix + "/review.json")
        if not isinstance(review, dict) or review.get("status") != expected_review:
            raise StateNotFound("Preview not found")
    else:
        result = await get_json(coordinator.artifacts, prefix + "/result.json")
        if (
            not isinstance(result, dict)
            or result.get("status") != "generated"
            or result.get("asset_id") != aid
            or result.get("sha256") != payload.get("sha256")
            or result.get("bytes") != size
            or result.get("mime") != content_type
        ):
            raise StateNotFound("Preview not found")
    ext = "png" if content_type == "image/png" else "jpg"
    try:
        return BlobPointer(
            key=prefix + f"/image.{ext}",
            sha256=payload.get("sha256"),
            size=size,
            content_type=content_type,
        )
    except ValueError:
        raise StateNotFound("Preview not found") from None


def episode_summary(state: EpisodeState) -> dict:
    return {
        "episode_id": state.episode_id,
        "revision": state.revision,
        "question": state.input.question,
        "mode": state.input.mode,
        "status": state.status,
        "next_stage": state.next_stage,
        "updated_at": state.updated_at,
        "active_run_id": state.active_run_id,
    }


async def episode_view(coordinator: WorkflowCoordinator, state: EpisodeState) -> dict:
    # State is a consistent persisted snapshot. Any manifest it references is immutable.
    stages = []
    for stage in STAGES:
        manifest = await stage_manifest(coordinator, state, stage)
        if manifest:
            status = "complete" if manifest.status == "ready" else manifest.status
        elif stage == state.next_stage:
            status = (
                "failed"
                if state.status == Status.FAILED
                else "needs_review"
                if state.status == Status.NEEDS_REVIEW
                else "awaiting_approval"
                if state.status == Status.AWAITING_APPROVAL
                else "starting"
                if state.status
                in {Status.STARTING_DRAFT, Status.STARTING_PRODUCTION, Status.START_UNKNOWN}
                else "running"
            )
        else:
            status = "pending"
        artifacts = (
            [
                ArtifactView.from_pointer(state, stage, role, pointer)
                for role, pointer in manifest.outputs.items()
                if visible_role(stage, role, pointer)
            ]
            if manifest
            else []
        )
        stages.append(
            {
                "id": stage.value,
                "status": status,
                "warnings": manifest.warnings if manifest else [],
                "artifacts": artifacts,
            }
        )
    return {
        **episode_summary(state),
        "input": state.input,
        "stages": stages,
        "run": {
            "run_id": state.active_run_id,
            "mode": state.active_run.mode,
            "phase": state.active_run.phase,
            "created_at": state.active_run.created_at,
            "dispatch_recorded": state.active_run.execution_ref is not None,
        },
        "approval": (
            {"revision": state.revision, "script_sha256": state.candidate_script.sha256}
            if state.status == Status.AWAITING_APPROVAL and state.candidate_script
            else None
        ),
        "approved": state.approval is not None,
        "safe_error": state.safe_error,
        "publication": "private_review_only",
    }
