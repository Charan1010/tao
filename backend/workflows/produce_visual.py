"""M6 actual visual pipeline: only approved, hash-pinned M2–M5, never CI ID defaults."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast
from uuid import uuid4

from backend.agents.visual_context import VisualContext, VisualFailed, prepare_visual_context
from backend.agents.visual_pipeline import VisualLimits, run_visual_pipeline
from backend.agents.visual_style import StyleMode, with_style
from backend.core.config import LlmProvider, Settings, StudioMode
from backend.providers.azure_image import (
    AzureFluxImageProvider,
    ImageFailed,
    ImageProvider,
    ImageRequest,
    ImageResult,
)
from backend.providers.azure_llm import LanguageModel
from backend.providers.llm_factory import build_language_model
from backend.storage.workflow_state import StateConflict
from backend.workflows.boundary import StageBoundary, guarded_model
from backend.workflows.contracts import BlobPointer, EpisodeState, Stage


@dataclass(frozen=True)
class VisualRuntime:
    mode: StudioMode
    director: Callable[[VisualContext], LanguageModel]
    reviewer: Callable[[VisualContext], LanguageModel] | None
    image_provider: Callable[[], ImageProvider]

    @classmethod
    def live(cls, settings: Settings) -> VisualRuntime:
        if (
            settings.studio_mode != StudioMode.LIVE
            or not settings.azure_flux_url
            or not settings.azure_flux_api_key
        ):
            raise StateConflict("Live FLUX runtime is not configured")

        def model(context: VisualContext) -> LanguageModel:
            # Same bounded per-episode budget strategy as the verified M6 workflow.
            n = len(context.assets)
            configured = settings.model_copy(
                update={
                    "llm_max_calls": max(settings.llm_max_calls, 2 * n + 12),
                    "llm_max_total_tokens": max(settings.llm_max_total_tokens, 80_000 + 55_000 * n),
                }
            )
            return build_language_model(configured, provider=LlmProvider.AZURE, authorize_paid=True)

        def image_provider() -> ImageProvider:
            assert settings.azure_flux_url and settings.azure_flux_api_key
            return AzureFluxImageProvider(
                url=settings.azure_flux_url,
                model=settings.azure_flux_deployment,
                api_key=settings.azure_flux_api_key.get_secret_value(),
                authorize_paid=True,
            )

        return cls(StudioMode.LIVE, model, model, image_provider)


class _GuardedImageProvider:
    def __init__(self, inner: ImageProvider, work: StageBoundary) -> None:
        self._inner = inner
        self._work = work
        self.provider = inner.provider
        self.model = inner.model

    async def generate(self, request: ImageRequest) -> ImageResult:
        await self._work.check(Stage.M6)
        meta = {
            "role": "image_generator",
            "provider": str(self.provider)[:60],
            "model": str(self.model)[:80],
            "asset_id": request.asset_id,
            "call_id": str(uuid4()),
        }
        await self._work.event(Stage.M6, "model_activity", {**meta, "phase": "started"})
        try:
            result = await self._inner.generate(request)
        except Exception:
            await self._work.event(Stage.M6, "model_activity", {**meta, "phase": "failed"})
            raise
        await self._work.event(Stage.M6, "model_activity", {**meta, "phase": "completed"})
        await self._work.event(
            Stage.M6,
            "image_candidate",
            {
                "asset_id": request.asset_id,
                "provider": result.provider,
                "synthetic": result.synthetic,
                "bytes": len(result.data),
            },
        )
        return result


async def _source_inputs(work: StageBoundary) -> tuple[EpisodeState, VisualContext]:
    c = work.coordinator
    state = await work.start(Stage.M6)
    m2 = await c.read_manifest(state, Stage.M2, verify_outputs=True)
    m3 = await c.read_manifest(state, Stage.M3, verify_outputs=True)
    m4 = await c.read_manifest(state, Stage.M4, verify_outputs=True)
    m5 = await c.read_manifest(state, Stage.M5, verify_outputs=True)
    if state.approval is None or state.approval.script != m3.outputs["script"]:
        raise StateConflict("M6 script must match approval")
    source = {
        "m2_evidence.json": m2.outputs["evidence"],
        "m2_research_plan.json": m2.outputs["plan"],
        "m2_mcp_receipts_index.json": m2.outputs["receipt_index"],
        "script.json": m3.outputs["script"],
        "script_context.json": m3.outputs["context"],
        "script_report.json": m3.outputs["review"],
        "storyboard.json": m4.outputs["storyboard"],
        "storyboard_context.json": m4.outputs["context"],
        "storyboard_report.json": m4.outputs["report"],
        "audio_timeline.json": m5.outputs["measured_timeline"],
        "audio_direction.json": m5.outputs["direction"],
    }
    context = prepare_visual_context(
        {name: await work.load_bytes(ref) for name, ref in source.items()},
        episode_id=str(work.episode_id),
        revision=work.revision,
        m2_run_id=str(m2.run_id),
        m3_run_id=str(m3.run_id),
        m4_run_id=str(m4.run_id),
        m5_run_id=str(m5.run_id),
        source_id_kind="application",
        fixture=state.input.mode == "demo",
    )
    return state, with_style(context, cast(StyleMode, str(state.input.visual_style)))


async def run_visual_stage(work: StageBoundary, runtime: VisualRuntime) -> EpisodeState:
    c = work.coordinator
    state = await work.check(Stage.M6)
    if state.input.mode != runtime.mode.value:
        raise StateConflict("M6 runtime mode does not match the approved episode")
    demo = runtime.mode == StudioMode.DEMO
    prefix = work.key("attempts", "visual-01")
    outputs: dict[str, BlobPointer] = {}
    try:
        state, context = await _source_inputs(work)
        if len(context.assets) > state.input.max_images:
            raise VisualFailed("Image budget below required unique base assets")
        limits = VisualLimits(
            max_images=state.input.max_images,
            max_repairs=0 if demo else 2,
            **({"width": 576, "height": 1024} if demo else {}),
        )

        async def candidate_review(asset_id: str, attempt: int, status: str) -> None:
            await work.event(
                Stage.M6,
                "visual_candidate_review",
                {"asset_id": asset_id, "attempt": attempt, "status": status, "phase": "completed"},
            )

        async def publish_preview(asset: dict, *, selected: bool) -> None:
            await work.check(Stage.M6)
            aid = asset["asset_id"]
            match = re.fullmatch(
                re.escape(prefix) + r"/assets/([AI]\d{1,6})/attempt-(0[123])/image\.(png|jpg)",
                asset["file"],
            )
            if not match or match[1] != aid:
                raise StateConflict("Selected preview path is outside the visual attempt")
            content_type = "image/png" if match[3] == "png" else "image/jpeg"
            # The bytes were decoded, validated, and stored immutably before publication.
            await work.event(
                Stage.M6,
                "visual_asset_selected" if selected else "visual_asset_preview",
                {
                    "asset_id": aid,
                    "status": "selected" if selected else "preview",
                    **({"review_status": asset["review"]["status"]} if selected else {}),
                    "attempt": int(match[2]),
                    "sha256": asset["sha256"],
                    "size_bytes": asset["bytes"],
                    "content_type": content_type,
                },
            )

        async def selected_preview(asset: dict) -> None:
            await publish_preview(asset, selected=True)

        async def image_preview(asset: dict) -> None:
            await publish_preview(asset, selected=False)

        provider = _GuardedImageProvider(runtime.image_provider(), work)
        if (provider.provider == "fixture") != demo:
            raise StateConflict("Synthetic fixture image provider is demo-only")
        async with guarded_model(
            runtime.director(context), work, Stage.M6, role="visual_director"
        ) as director:
            if demo:
                # A synthetic audio clock is never accepted as real cinematic input.
                result = await run_visual_pipeline(
                    context,
                    c.artifacts,
                    director=director,
                    provider=provider,
                    mode="llm",
                    limits=limits,
                    cinematic_refine=False,
                    on_candidate_review=candidate_review,
                    on_asset_selected=selected_preview,
                    on_asset_preview=image_preview,
                )
            else:
                if runtime.reviewer is None:
                    raise StateConflict("Live cinematic generation requires review model")
                async with guarded_model(
                    runtime.reviewer(context), work, Stage.M6, role="visual_reviewer"
                ) as reviewer:
                    result = await run_visual_pipeline(
                        context,
                        c.artifacts,
                        director=director,
                        provider=provider,
                        review_model=reviewer,
                        mode="llm",
                        limits=limits,
                        cinematic_refine=True,
                        on_candidate_review=candidate_review,
                        on_asset_selected=selected_preview,
                        on_asset_preview=image_preview,
                    )
        # Pin the exact M7 inputs, including raw duplicates that the existing compiler
        # verifies against its original source hashes, not all rejected candidate images.
        json_names = {
            "asset_manifest": "asset_manifest.json",
            "shot_manifest": "shot_visual_manifest.json",
            "context": "visual_context.json",
            "report": "visual_report.json",
            "direction": "visual_direction_applied.json",
            "sequence": "cinematic_sequence_manifest.json",
            "inserts": "insert_manifest.json",
            "direction_report": "visual_direction_report.json",
        }
        for role, name in json_names.items():
            key = prefix + "/" + name
            if await c.artifacts.exists(key):
                outputs[role] = await work.pointer(key)
        for name, expected in context.payload["source"]["sha256"].items():
            key = prefix + "/source/" + name
            ref = await work.pointer(key)
            if ref.sha256 != expected:
                raise StateConflict("M6 saved raw source differs from approved input")
            outputs["source_" + name.removesuffix(".json")] = ref
        if await c.artifacts.exists(prefix + "/contact_sheet.png"):
            outputs["contact_sheet"] = await work.pointer(
                prefix + "/contact_sheet.png", "image/png"
            )
        selected = list(result.manifest.get("assets", []))
        if "inserts" in outputs:
            inserts = await work.load_json(outputs["inserts"])
            # Only selected usable inserts; failed candidates are not M7 inputs.
            used = {cue["asset_id"] for cue in result.shot_manifest.get("visual_cues", [])}
            selected.extend(a for a in inserts.get("inserts", []) if a["asset_id"] in used)
        for asset in selected:
            name = asset.get("file")
            if not name:
                continue
            if not name.startswith(prefix + "/assets/"):
                raise StateConflict("Visual asset path is outside this attempt")
            content_type = "image/png" if name.endswith(".png") else "image/jpeg"
            ref = await work.pointer(name, content_type)
            if ref.sha256 != asset.get("sha256"):
                raise StateConflict("Selected image digest mismatch")
            outputs[f"asset_{asset['asset_id']}"] = ref
            await work.event(
                Stage.M6,
                "visual_review",
                {
                    "asset_id": asset["asset_id"],
                    "status": asset.get("status", "selected"),
                    "phase": "completed",
                },
            )
        if (
            not result.report.get("technical_handoff_ready")
            or result.report.get("synthetic") != demo
            or (not demo and not result.shot_manifest.get("technical_handoff_ready"))
        ):
            raise VisualFailed("Required usable visual handoff is incomplete")
    except (VisualFailed, ImageFailed) as exc:
        # Preserve already saved manifest/report if present. Never rerun an ambiguous paid submit.
        reason = (
            "image_submission_unknown"
            if isinstance(exc, ImageFailed) and exc.uncertain
            else "visual_stage_failed"
        )
        outputs["diagnostic"] = await work.json_pointer(
            prefix + "/production_failure.json",
            {"code": reason, "error_type": type(exc).__name__},
        )
        return await work.publish(Stage.M6, outputs, failure_reason=reason)

    return await work.publish(
        Stage.M6,
        outputs,
        warnings=[
            str(warning.get("reason") or warning.get("code") or "visual_review")
            if isinstance(warning, dict)
            else str(warning)
            for warning in result.report.get("quality_warnings", [])
        ][:100],
    )
