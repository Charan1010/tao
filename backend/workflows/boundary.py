"""Shared job stage boundary: exact committed inputs and guarded provider calls."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from backend.providers.azure_llm import LanguageModel, LlmResponse, Message
from backend.storage.interface import put_json, revision_key, sha256_hex
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import BlobPointer, EpisodeState, Stage, StageManifest
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.events import EventKind


class GuardedModel:
    """Recheck ownership before each planner/research/script model call, including retries."""

    def __init__(
        self, inner: LanguageModel, boundary: StageBoundary, stage: Stage, role: str
    ) -> None:
        self._inner_model = inner
        self._boundary = boundary
        self._stage = stage
        self._role = role

    def set_role(self, role: str) -> None:
        self._role = role

    def __getattr__(self, name: str) -> Any:
        # Existing Usage/provider/model introspection remains available.
        return getattr(self._inner_model, name)

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
        response_schema: tuple[str, dict[str, Any]] | None = None,
        max_output_tokens: int | None = None,
    ) -> LlmResponse:
        await self._boundary.check(self._stage)
        call_id = str(uuid4())
        metadata = {
            "call_id": call_id,
            "role": self._role,
            "provider": str(getattr(self._inner_model, "provider", "replay"))[:60],
            "model": str(getattr(self._inner_model, "model", "scripted"))[:80],
            "schema": response_schema[0][:80] if response_schema else None,
        }
        await self._boundary.event(self._stage, "model_activity", {**metadata, "phase": "started"})
        try:
            result = await self._inner_model.complete(
                messages,
                tools=tools,
                response_schema=response_schema,
                max_output_tokens=max_output_tokens,
            )
        except Exception:
            await self._boundary.event(
                self._stage, "model_activity", {**metadata, "phase": "failed"}
            )
            raise
        await self._boundary.event(
            self._stage, "model_activity", {**metadata, "phase": "completed"}
        )
        return result


@asynccontextmanager
async def guarded_model(
    model: LanguageModel, work: StageBoundary, stage: Stage, role: str = "model"
) -> AsyncIterator[GuardedModel]:
    try:
        yield GuardedModel(model, work, stage, role)
    finally:
        close = getattr(model, "aclose", None)
        if close is not None:
            await close()


@dataclass
class StageBoundary:
    coordinator: WorkflowCoordinator
    episode_id: UUID
    revision: int
    run_id: UUID
    claim_id: UUID

    def key(self, *parts: str) -> str:
        return revision_key(str(self.episode_id), self.revision, *parts)

    async def check(self, stage: Stage) -> EpisodeState:
        return await self.coordinator.assert_stage_owner(
            self.episode_id, self.revision, self.run_id, self.claim_id, stage
        )

    async def event(self, stage: Stage, kind: EventKind, payload: dict | None = None) -> None:
        # A telemetry outage does not invalidate an otherwise valid artifact. Stale ownership,
        # however, must still stop the worker. Stage manifests remain the completion authority.
        try:
            await self.coordinator.state.append_event(
                self.episode_id,
                self.revision,
                self.run_id,
                self.claim_id,
                stage,
                kind,
                payload or {},
            )
        except StateConflict:
            raise
        except Exception as exc:
            logging.getLogger(__name__).warning("Public event unavailable (%s)", type(exc).__name__)

    async def start(self, stage: Stage) -> EpisodeState:
        state = await self.check(stage)
        await self.event(stage, "stage_started")
        return state

    async def pointer(self, key: str, content_type: str = "application/json") -> BlobPointer:
        raw = await self.coordinator.artifacts.get_bytes(key)
        return BlobPointer(
            key=key, sha256=sha256_hex(raw), size=len(raw), content_type=content_type
        )

    async def publish(
        self,
        stage: Stage,
        outputs: dict[str, BlobPointer],
        *,
        warnings: list[str] | None = None,
        review_reason: str | None = None,
        failure_reason: str | None = None,
    ) -> EpisodeState:
        state = await self.check(stage)
        return await self.coordinator.publish_stage(
            StageManifest(
                episode_id=self.episode_id,
                revision=self.revision,
                run_id=self.run_id,
                stage=stage,
                inputs=state.stage_manifests,
                outputs=outputs,
                warnings=warnings or [],
                status="failed"
                if failure_reason
                else ("needs_review" if review_reason else "ready"),
                review_reason=review_reason,
                failure_reason=failure_reason,
            ),
            self.claim_id,
        )

    async def json_pointer(self, key: str, payload: Any) -> BlobPointer:
        ref = await put_json(self.coordinator.artifacts, key, payload)
        return BlobPointer(
            key=ref.key, sha256=ref.sha256, size=ref.size, content_type=ref.content_type
        )

    async def load_bytes(self, pointer: BlobPointer) -> bytes:
        raw = await self.coordinator.artifacts.get_bytes(pointer.key)
        if len(raw) != pointer.size or sha256_hex(raw) != pointer.sha256:
            raise StateConflict("Committed input bytes changed")
        return raw

    async def load_json(self, pointer: BlobPointer) -> dict[str, Any]:
        doc = json.loads(await self.load_bytes(pointer))
        if not isinstance(doc, dict):
            raise StateConflict("Stage JSON artifact is not an object")
        return doc
