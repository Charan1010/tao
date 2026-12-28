"""M0–M3 real draft job. The coordinator owns identity and every completed handoff.

Production uses existing catalog, planner, research and scriptwriter implementations.
Tests may explicitly inject recorded MCP and scripted model providers; demo mode never
silently calls live inference or substitutes a known-topic script for a different question.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from backend.agents.catalog import CatalogBuilder, build_context_index, persist_context_index
from backend.agents.entity_catalogue import EntityCatalogue
from backend.agents.planner import plan_episode
from backend.agents.researcher import ReceiptLedger, ResearchAgent, ResearchLimits, persist_research
from backend.agents.scriptwriter import (
    ScriptContext,
    Scriptwriter,
    ScriptwriterFailed,
    persist_scriptwriter_result,
    prepare_script_context,
)
from backend.core.config import Settings, StudioMode
from backend.core.models import EpisodeStatus, JobMode
from backend.providers.azure_llm import LanguageModel, LlmResponse, Message
from backend.providers.llm_factory import build_language_model
from backend.providers.visvarupa_mcp import VisvarupaClient
from backend.storage.interface import put_json, revision_key, sha256_hex
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import BlobPointer, EpisodeState, Stage, StageManifest
from backend.workflows.coordinator import WorkflowCoordinator

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DraftRuntime:
    mode: StudioMode
    mcp: Callable[[], AbstractAsyncContextManager[VisvarupaClient]]
    research_model: Callable[[], LanguageModel]
    script_model: Callable[[ScriptContext], LanguageModel]
    entity_catalog: Callable[[], EntityCatalogue] | None = None

    @classmethod
    def live(cls, settings: Settings) -> DraftRuntime:
        if settings.studio_mode != StudioMode.LIVE:
            raise StateConflict("Live providers require explicit live mode")
        return cls(
            mode=StudioMode.LIVE,
            mcp=lambda: VisvarupaClient(
                settings.visvarupa_mcp_url,
                timeout_seconds=settings.mcp_timeout_seconds,
                max_retries=settings.mcp_max_retries,
            ),
            research_model=lambda: build_language_model(
                settings, provider=settings.llm_provider, authorize_paid=True
            ),
            script_model=lambda _: build_language_model(
                settings, provider=settings.llm_provider, authorize_paid=True
            ),
        )


class _GuardedModel:
    """Recheck ownership before each planner/research/script model call, including retries."""

    def __init__(self, inner: LanguageModel, boundary: _DraftBoundary, stage: Stage) -> None:
        self._inner_model = inner
        self._boundary = boundary
        self._stage = stage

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
        return await self._inner_model.complete(
            messages,
            tools=tools,
            response_schema=response_schema,
            max_output_tokens=max_output_tokens,
        )


@asynccontextmanager
async def _model(
    model: LanguageModel, work: _DraftBoundary, stage: Stage
) -> AsyncIterator[_GuardedModel]:
    try:
        yield _GuardedModel(model, work, stage)
    finally:
        close = getattr(model, "aclose", None)
        if close is not None:
            await close()


@dataclass
class _DraftBoundary:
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
                status="needs_review" if review_reason else "ready",
                review_reason=review_reason,
            ),
            self.claim_id,
        )

    async def json_pointer(self, key: str, payload: Any) -> BlobPointer:
        ref = await put_json(self.coordinator.artifacts, key, payload)
        return BlobPointer(
            key=ref.key, sha256=ref.sha256, size=ref.size, content_type=ref.content_type
        )

    async def load_json(self, pointer: BlobPointer) -> dict[str, Any]:
        raw = await self.coordinator.artifacts.get_bytes(pointer.key)
        if len(raw) != pointer.size or sha256_hex(raw) != pointer.sha256:
            raise StateConflict("Committed input bytes changed")
        doc = json.loads(raw)
        if not isinstance(doc, dict):
            raise StateConflict("Stage JSON artifact is not an object")
        return doc


async def run_draft(
    coordinator: WorkflowCoordinator,
    *,
    episode_id: UUID,
    revision: int,
    run_id: UUID,
    settings: Settings,
    runtime: DraftRuntime,
) -> EpisodeState:
    # Validate policy before claiming or constructing any network/provider object.
    state = (await coordinator.state.read(episode_id)).state
    if state.input.mode != runtime.mode.value or settings.studio_mode != runtime.mode:
        raise StateConflict("Reserved run mode, configured mode, and runtime must agree")
    if runtime.mode == StudioMode.LIVE and not state.input.draft_paid_authorized:
        raise StateConflict("Draft does not authorize billed calls")
    claim_id = uuid4()
    state = await coordinator.claim(episode_id, revision, run_id, JobMode.DRAFT, claim_id)
    work = _DraftBoundary(coordinator, episode_id, revision, run_id, claim_id)
    try:
        input_pointer = await work.json_pointer(
            work.key("input.json"),
            {
                "episode_id": str(episode_id),
                "revision": revision,
                "run_id": str(run_id),
                "input": state.input.model_dump(mode="json"),
                "source_mode": runtime.mode.value,
                "provider": settings.llm_provider.value
                if runtime.mode == StudioMode.LIVE
                else "replay",
            },
        )
        await work.publish(Stage.M0, {"input": input_pointer})
        state = await _research(work, settings, runtime)
        if state.status == EpisodeStatus.NEEDS_REVIEW:
            return state
        return await _script(work, settings, runtime)
    except Exception as exc:
        # Once claimed, a failed stage leaves previous committed outputs intact.
        # Never include provider response content or credentials in public state.
        log.warning("Draft failed (%s)", type(exc).__name__)
        try:
            await coordinator.fail(
                episode_id, revision, run_id, claim_id, safe_error="draft_stage_failed"
            )
        except StateConflict:
            log.warning("Draft no longer owns its run; no failure state overwritten")
        raise


async def _research(
    work: _DraftBoundary,
    settings: Settings,
    runtime: DraftRuntime,
) -> EpisodeState:
    c = work.coordinator
    state = await work.check(Stage.M1)
    input_manifest = await c.read_manifest(state, Stage.M0, verify_outputs=True)
    episode_doc = await work.load_json(input_manifest.outputs["input"])
    # M0's committed inputs, not demo constants or filenames, determine the question and duration.
    if episode_doc["input"] != state.input.model_dump(mode="json"):
        raise StateConflict("M0 committed input differs from reserved request")
    question = state.input.question
    async with runtime.mcp() as mcp:
        builder = CatalogBuilder(mcp)
        index = await build_context_index(builder, None, question=question, previous_topics=[])
        keys = await persist_context_index(
            c.artifacts, str(work.episode_id), work.revision, builder, index
        )
        compatibility = await work.json_pointer(
            work.key("mcp_compatibility.json"),
            {
                **mcp.capability_catalog(),
                "changes": mcp.compatibility.changes,
                "excluded": mcp.compatibility.excluded,
                "unreviewed": mcp.compatibility.unreviewed,
                "source_mode": runtime.mode.value,
            },
        )
        catalog_outputs = {
            "catalog": await work.pointer(keys["catalog_snapshot"]),
            "compatibility": compatibility,
        }
        for i, source in enumerate(builder.resources, start=1):
            role = f"catalog_resource_{i:02d}"
            pointer = await work.pointer(keys[role])
            if pointer.sha256 != source.content_sha256:
                raise StateConflict("Catalog resource hash changed")
            catalog_outputs[role] = pointer
        state = await work.publish(
            Stage.M1,
            catalog_outputs,
            warnings=index.document["warnings"],
        )
        await work.check(Stage.M2)
        catalog_manifest = await c.read_manifest(state, Stage.M1, verify_outputs=True)
        catalog = await work.load_json(catalog_manifest.outputs["catalog"])
        async with _model(runtime.research_model(), work, Stage.M2) as llm:
            plan = await plan_episode(
                llm,
                question=question,
                corpus_overview=catalog["overview"],
                target_seconds=state.input.target_seconds,
            )
            plan_pointer = await work.json_pointer(
                work.key("research_plan.json"), plan.model_dump()
            )
            ledger = ReceiptLedger(c.artifacts, str(work.episode_id), work.revision)
            limits = ResearchLimits(
                max_rounds=settings.max_research_rounds, max_tool_calls=settings.max_research_calls
            )
            entity_catalog = (
                runtime.entity_catalog()
                if runtime.entity_catalog
                else EntityCatalogue(c.artifacts, str(work.episode_id), work.revision)
            )
            try:
                result = await ResearchAgent(
                    llm, mcp, ledger, limits, entity_catalog=entity_catalog
                ).run(plan, original_question=question)
            finally:
                await entity_catalog.aclose()
        persisted = await persist_research(
            c.artifacts, str(work.episode_id), work.revision, 1, result
        )
        outputs = {
            "plan": plan_pointer,
            "evidence": await work.pointer(persisted["evidence"]),
            "receipt_index": await work.pointer(persisted["receipts_index"]),
            "transcript": await work.pointer(persisted["transcript"]),
        }
        entity_snapshot = work.key("catalog", "entity_index_snapshot.json")
        if await c.artifacts.exists(entity_snapshot):
            outputs["entity_index"] = await work.pointer(entity_snapshot)
        for receipt in result.receipts:
            pointer = await work.pointer(receipt.result_blob, receipt.content_type)
            if pointer.sha256 != receipt.content_sha256:
                raise StateConflict("Receipt hash does not match recorded source")
            outputs[f"receipt_{receipt.receipt_id}"] = pointer
        return await work.publish(
            Stage.M2,
            outputs,
            review_reason="insufficient_evidence" if not result.sufficient else None,
        )


async def _script(work: _DraftBoundary, settings: Settings, runtime: DraftRuntime) -> EpisodeState:
    c = work.coordinator
    state = await work.check(Stage.M3)
    research = await c.read_manifest(state, Stage.M2, verify_outputs=True)
    evidence = await work.load_json(research.outputs["evidence"])
    receipt_index = await work.load_json(research.outputs["receipt_index"])
    blobs = {}
    for receipt in receipt_index["receipts"]:
        role = f"receipt_{receipt['receipt_id']}"
        pointer = research.outputs.get(role)
        if pointer is None or pointer.key != receipt["result_blob"]:
            raise StateConflict("M2 receipt index does not match committed manifest")
        if pointer.sha256 != receipt["content_sha256"]:
            raise StateConflict("M2 receipt hash does not match committed manifest")
        blobs[receipt["receipt_id"]] = await c.artifacts.get_bytes(pointer.key)
    try:
        context = prepare_script_context(
            evidence,
            receipts_index=receipt_index,
            receipt_blobs=blobs,
            target_seconds_override=state.input.target_seconds,
        )
        context = context.model_copy(
            update={
                "provenance": {
                    **context.provenance,
                    "source_run": str(work.run_id),
                    "source_episode_id": str(work.episode_id),
                    "source_revision": work.revision,
                    "source_evidence_key": research.outputs["evidence"].key,
                    "source_receipts_index_key": research.outputs["receipt_index"].key,
                    "source_receipt_ids": sorted(blobs),
                    "source_m2_manifest_sha256": state.stage_manifests[Stage.M2].sha256,
                }
            }
        )
        async with _model(runtime.script_model(context), work, Stage.M3) as llm:
            result = await Scriptwriter(
                llm, max_output_tokens=settings.llm_max_output_tokens
            ).write(context)
    except ScriptwriterFailed as exc:
        # Private diagnostic artifact, never a fabricated approved script.
        review = await work.json_pointer(
            work.key("attempts", "script-01", "script_failure.json"),
            {"status": "needs_review", "attempts": exc.attempt_records},
        )
        return await work.publish(
            Stage.M3, {"review": review}, review_reason="script_validation_failed"
        )
    keys = await persist_scriptwriter_result(
        c.artifacts,
        str(work.episode_id),
        work.revision,
        1,
        result,
        run_metadata={
            "mode": runtime.mode.value,
            "application_run_id": str(work.run_id),
            "source_episode_id": str(work.episode_id),
            "source_run": str(work.run_id),
        },
    )
    return await work.publish(
        Stage.M3,
        {
            "script": await work.pointer(keys["script_json"]),
            "review": await work.pointer(keys["script_report"]),
            "context": await work.pointer(keys["script_context"]),
            "markdown": await work.pointer(keys["script_markdown"], "text/markdown"),
            "attempts": await work.pointer(keys["script_attempts"]),
        },
        warnings=[f"{issue.code}: {issue.message}" for issue in result.issues][:100],
    )
