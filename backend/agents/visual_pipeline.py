"""M6 orchestration: persistent immutable requests, bounded repairs and exact shot links."""

from __future__ import annotations

import asyncio
import copy
import io
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from PIL import Image, ImageDraw
from pydantic import BaseModel, Field

from backend.agents.visual_cinematic import (
    assess_sequence,
    base_cues,
    correct_compiled_prompt,
    cut_candidates,
    enforce_anchors,
    final_image_prompt,
    final_prompt_errors,
    reference_prompt,
)
from backend.agents.visual_context import VisualContext, VisualFailed, canonical_bytes, sha256
from backend.agents.visual_director import (
    DirectionResult,
    direct_visuals,
    repair_visual_asset,
    validate_direction,
)
from backend.agents.visual_review import (
    replacement_improves,
    revalidate_existing_review,
    review_image,
)
from backend.agents.visual_style import (
    selected_style,
    style_exemplar,
    style_matches,
    style_prompt_errors,
    style_submission_errors,
)
from backend.providers.azure_image import (
    ImageFailed,
    ImageProvider,
    ImageRequest,
    ImageResult,
    ReferenceImage,
    validate_image,
)
from backend.providers.azure_llm import LanguageModel, Usage
from backend.storage.interface import ArtifactExists, ArtifactNotFound, ArtifactStore, revision_key


class VisualLimits(BaseModel):
    max_images: int = Field(default=13, ge=0, le=60)
    max_repairs: int = Field(default=0, ge=0, le=4)
    width: int = 1152
    height: int = 2048


@dataclass
class VisualResult:
    report: dict
    manifest: dict
    shot_manifest: dict


@dataclass
class ResumeVisual:
    store: ArtifactStore
    plan: dict
    records: dict[str, dict]
    run_id: str
    style: dict | None = None


def _provider_config(provider: ImageProvider) -> dict:
    return {
        "provider": provider.provider,
        "model": provider.model,
        "endpoint": getattr(provider, "url", None),
    }


async def prepare_resume(
    context: VisualContext,
    previous: ArtifactStore,
    provider: ImageProvider,
    *,
    run_id: str,
    mode: str,
    prior_attempt: int = 1,
) -> ResumeVisual | None:
    """Reuse prior immutable plan and cache only with the exact pinned input identity."""
    if not run_id.isdigit():
        raise VisualFailed("Resume requires a numeric prior M6 run ID")
    prefix = revision_key(
        context.episode_id, context.revision, "attempts", f"visual-{prior_attempt:02d}"
    )
    try:
        prior_context = json.loads(await previous.get_bytes(prefix + "/visual_context.json"))
        report = json.loads(await previous.get_bytes(prefix + "/visual_report.json"))
        style = selected_style(context)
        if not style_matches(prior_context.get("visual_style"), style) or not style_matches(
            report.get("visual_style"), style
        ):
            raise VisualFailed("Resume artifact visual style mismatch")
        # A verified prior direction failure generated no plan or images; only
        # this episode starts fresh while successful siblings remain reusable.
        if (
            prior_context["source"] == context.payload["source"]
            and report.get("status") == "failed"
            and report.get("reason") == "direction_validation"
            and report.get("new_images") == 0
            and report.get("director", {}).get("mode") == mode
        ):
            return None
        plan = json.loads(await previous.get_bytes(prefix + "/visual_direction_applied.json"))
        manifest = json.loads(await previous.get_bytes(prefix + "/asset_manifest.json"))
    except (ArtifactNotFound, FileNotFoundError, KeyError) as exc:
        raise VisualFailed("Previous M6 artifact is missing plan/results") from exc
    if (
        prior_context["source"] != context.payload["source"]
        or manifest["source"] != context.payload["source"]
        or not style_matches(manifest.get("visual_style"), style)
        or report["director"]["mode"] != mode
        or report["image_provider"] != provider.provider
        or report["image_model"] != provider.model
    ):
        raise VisualFailed("Resume artifact source, director, or image deployment mismatch")
    errors, missing = validate_direction(plan, context)
    if errors or missing:
        raise VisualFailed("Previous applied visual direction is no longer valid")
    expected = [r["asset_id"] for r in context.assets]
    if [r["asset_id"] for r in manifest["assets"]] != expected:
        raise VisualFailed("Resume asset manifest differs from source")
    records = {}
    for row, asset in zip(plan["asset_directions"], manifest["assets"], strict=True):
        aid = row["asset_id"]
        if not asset.get("file"):
            continue
        file = asset["file"]
        parent = file.rsplit("/", 1)[0]
        if not parent.startswith(f"{prefix}/assets/{aid}/attempt-"):
            raise VisualFailed("Resume asset file is not in the expected attempt")
        request = json.loads(await previous.get_bytes(parent + "/request.json"))
        if (
            request["source"] != context.payload["source"]
            or not style_matches(request.get("visual_style"), style)
            or request["direction_sha256"] != sha256(canonical_bytes(row))
            or request["provider"] != provider.provider
            or request["model"] != provider.model
        ):
            raise VisualFailed(f"Resume request mismatch for {aid}")
        key = asset["request_key"]
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise VisualFailed("Invalid cached image key")
        cache = revision_key(context.episode_id, context.revision, "visual-cache", key)
        reservation = json.loads(await previous.get_bytes(cache + "/reservation.json"))
        meta = json.loads(await previous.get_bytes(cache + "/result.json"))
        if (
            reservation["config"] != _provider_config(provider)
            or not style_matches(reservation.get("visual_style"), style)
            or reservation["request"]["prompt"] != request["prompt"]
        ):
            raise VisualFailed("Resume FLUX configuration differs from original")
        image = await previous.get_bytes(cache + "/image")
        if (
            meta["status"] != "generated"
            or sha256(image) != asset["sha256"]
            or meta["sha256"] != asset["sha256"]
            or sha256(await previous.get_bytes(file)) != asset["sha256"]
        ):
            raise VisualFailed(f"Resume image hash mismatch for {aid}")
        records[aid] = {
            "seed": request["seed"],
            "prompt": request["prompt"],
            "request_key": key,
            "sha256": asset["sha256"],
            "review": asset.get("review", {}),
            "reference_hashes": reservation["request"]["references"],
            "direction_sha256": request["direction_sha256"],
        }
    return ResumeVisual(previous, plan, records, run_id, style)


def dimensions(context: VisualContext, limits: VisualLimits) -> tuple[int, int]:
    w, h = limits.width, limits.height
    return (h, w) if context.payload["profile"]["aspect_ratio"] == "16:9" else (w, h)


async def _save_json(store: ArtifactStore, path: str, payload: dict | list) -> None:
    await store.put_bytes(path, canonical_bytes(payload), content_type="application/json")


def _contact_sheet(images: list[tuple[str, bytes]]) -> bytes:
    cols = 3
    rows = max(1, (len(images) + cols - 1) // cols)
    sheet = Image.new("RGB", (cols * 210, rows * 395), "#232528")
    draw = ImageDraw.Draw(sheet)
    for i, (label, value) in enumerate(images):
        x, y = (i % cols) * 210, (i // cols) * 395
        with Image.open(io.BytesIO(value)) as im:
            im.thumbnail((194, 355))
            sheet.paste(im.convert("RGB"), (x + (210 - im.width) // 2, y + 8))
        draw.text((x + 8, y + 365), label, fill="white")
    out = io.BytesIO()
    sheet.save(out, format="PNG")
    return out.getvalue()


async def _generate_or_reuse(
    store: ArtifactStore,
    context: VisualContext,
    provider: ImageProvider,
    request: ImageRequest,
    source_key: str,
    *,
    can_generate: bool,
    previous: ArtifactStore | None = None,
) -> tuple[ImageResult, bool, str]:
    """Cache verified immutable original bytes only. Pending submit blocks blind retries."""
    configuration = _provider_config(provider)
    style = selected_style(context)
    key = sha256(
        canonical_bytes(
            {
                "config": configuration,
                "source": source_key,
                "request": request.metadata(),
                **({"visual_style": style} if style["mode"] != "0" else {}),
            }
        )
    )
    prefix = revision_key(context.episode_id, context.revision, "visual-cache", key)
    result_key = prefix + "/result.json"
    image_key = prefix + "/image"
    reservation = prefix + "/reservation.json"
    # Restore only the exact cache entry requested by the current plan; verify the
    # reservation and bytes before reuse. Never copy arbitrary old artifacts.
    if previous is not None and not await store.exists(reservation):
        if await previous.exists(reservation):
            claim = json.loads(await previous.get_bytes(reservation))
            if (
                claim["config"] != configuration
                or claim["request"] != request.metadata()
                or not style_matches(claim.get("visual_style"), style)
            ):
                raise ImageFailed("Previous reservation differs from current request")
            await _save_json(store, reservation, claim)
            if await previous.exists(result_key):
                old = json.loads(await previous.get_bytes(result_key))
                if old["status"] == "generated":
                    raw = await previous.get_bytes(image_key)
                    props = validate_image(raw, expected=(request.width, request.height))
                    if props["sha256"] != old["sha256"]:
                        raise ImageFailed("Previous cache hash mismatch")
                    await store.put_bytes(image_key, raw, content_type=props["mime"])
                await _save_json(store, result_key, old)
    if await store.exists(result_key):
        meta = json.loads(await store.get_bytes(result_key))
        if meta["status"] != "generated":
            raise ImageFailed(
                "Previous exact request failed; inspect before retrying",
                request_id=meta.get("request_id"),
                uncertain=meta.get("uncertain", False),
            )
        data = await store.get_bytes(image_key)
        props = validate_image(data, expected=(request.width, request.height))
        if props["sha256"] != meta["sha256"]:
            raise ImageFailed("Cached image hash mismatch")
        return (
            ImageResult(
                data,
                provider.provider,
                provider.model,
                meta.get("request_id"),
                meta["elapsed_seconds"],
                meta["response_shape"],
                meta["synthetic"],
                meta.get("usage"),
            ),
            True,
            key,
        )
    if await store.exists(reservation):
        raise ImageFailed("Pending prior image submission; no automatic duplicate", uncertain=True)
    if not can_generate:
        raise ImageFailed("Image budget exhausted")
    # Random claim ensures racing workers cannot both create an identical reservation.
    try:
        await _save_json(
            store,
            reservation,
            {
                "reservation_id": str(uuid.uuid4()),
                "request": request.metadata(),
                "config": configuration,
                "visual_style": style,
            },
        )
    except ArtifactExists as exc:
        raise ImageFailed("Another writer reserved this image request", uncertain=True) from exc
    try:
        result = await provider.generate(request)
        props = validate_image(result.data, expected=(request.width, request.height))
    except ImageFailed as exc:
        exc.submission_attempted = True
        await _save_json(
            store,
            result_key,
            {
                "status": "failed",
                "error": str(exc),
                "request_id": exc.request_id,
                "uncertain": exc.uncertain,
            },
        )
        raise
    await store.put_bytes(image_key, result.data, content_type=props["mime"])
    await _save_json(
        store,
        result_key,
        {
            "status": "generated",
            **props,
            "request_id": result.request_id,
            "elapsed_seconds": result.elapsed_seconds,
            "response_shape": result.response_shape,
            "synthetic": result.synthetic,
            "usage": result.usage,
        },
    )
    return result, False, key


async def run_visual_pipeline(
    context: VisualContext,
    store: ArtifactStore,
    *,
    director: LanguageModel | None,
    provider: ImageProvider,
    mode: str = "llm",
    review_model: LanguageModel | None = None,
    limits: VisualLimits | None = None,
    attempt: int = 1,
    resume: ResumeVisual | None = None,
    cinematic_refine: bool = False,
    on_candidate_review: Callable[[str, int, str], Awaitable[None]] | None = None,
    on_asset_selected: Callable[[dict], Awaitable[None]] | None = None,
    on_asset_preview: Callable[[dict], Awaitable[None]] | None = None,
) -> VisualResult:
    limits = limits or VisualLimits()
    style = selected_style(context)
    exemplar = style_exemplar(context)  # verify bundled pixels before any model call
    if style["mode"] != "0" and mode != "llm":
        raise VisualFailed("Selected visual style requires LLM direction")
    if resume and not style_matches(resume.style, style):
        raise VisualFailed("Resume artifact visual style mismatch")
    adaptive_first_pass = cinematic_refine and resume is None
    if cinematic_refine and (review_model is None or director is None or mode != "llm"):
        raise VisualFailed("Cinematic generation needs measured M5, LLM direction and review")
    if cinematic_refine:
        cut_candidates(context)  # Fail preflight before any billed director call.
    if attempt < 1:
        raise VisualFailed("Attempt must be positive")
    if limits.max_repairs and (review_model is None or director is None or mode != "llm"):
        raise VisualFailed("Automatic repair requires explicit image critic and LLM director")
    prefix = revision_key(context.episode_id, context.revision, "attempts", f"visual-{attempt:02d}")
    w, h = dimensions(context, limits)
    # Validate image dimensions preflight before the paid director executes.
    ImageRequest("preflight", "preflight", w, h, 0)
    source_key = sha256(canonical_bytes(context.payload["source"]))
    await _save_json(store, prefix + "/visual_context.json", context.payload)
    for name, raw in context.raw_files.items():
        await store.put_bytes(prefix + "/source/" + name, raw, content_type="application/json")
    outcome = (
        DirectionResult(
            resume.plan, [{"mode": "resumed", "prior_run_id": resume.run_id}], Usage(), mode
        )
        if resume
        else await direct_visuals(context, director, mode=mode, canonical_anchors=cinematic_refine)
    )
    await _save_json(
        store, prefix + "/visual_direction_attempts.json", {"attempts": outcome.attempts}
    )
    await _save_json(store, prefix + "/visual_direction_report.json", outcome.report)
    if outcome.plan is None:
        report = {
            "status": "failed",
            "reason": "direction_validation",
            "director": outcome.report,
            "new_images": 0,
            "episode_id": context.episode_id,
            "visual_style": style,
        }
        await _save_json(store, prefix + "/visual_report.json", report)
        return VisualResult(report, {}, {})
    plan = outcome.plan
    usage = Usage()
    cinematic_plan = None
    cinematic_changes = []
    sequence_repair_results = []
    scene_continuity_fallbacks = []
    candidates = []
    if cinematic_refine:
        candidates = cut_candidates(context)
    # The director's single authoritative registry already supplies factual
    # reference bindings. Resume preserves the exact earlier accepted plan.
    replacement_attempted: set[str] = set()
    warnings: list[dict] = []
    geometry_invalidated: set[str] = set()
    await _save_json(store, prefix + "/visual_direction.json", plan)
    assets: dict[str, dict] = {}
    image_data: dict[str, bytes] = {}
    contact: list[tuple[str, bytes]] = []
    new_images = repairs = cache_hits = attempted_images = 0
    image_results: list[dict] = []
    preview_hashes: dict[str, str] = {}

    async def emit_preview(asset: dict) -> None:
        # Preview is not a quality verdict: only technically verified, stored pixels.
        aid, digest = asset.get("asset_id"), asset.get("sha256")
        if on_asset_preview is not None and digest and preview_hashes.get(aid) != digest:
            await on_asset_preview(asset)
            preview_hashes[aid] = digest

    # Canonical order is topological by validation. Review anchors before their descendants.
    async def render_asset(
        base_row: dict, *, sequence_repair: bool = False, reason: str = ""
    ) -> bool:
        nonlocal plan, new_images, repairs, cache_hits, attempted_images
        aid = base_row["asset_id"]
        row = base_row
        refs = row["references"]
        blocked = [r["asset_id"] for r in refs if r["asset_id"] not in image_data]
        if blocked:
            assets[aid] = {"asset_id": aid, "status": "blocked", "missing_refs": blocked}
            return False
        original_asset = assets.get(aid) if sequence_repair else None
        original_image = image_data.get(aid) if sequence_repair else None
        original_row = None

        def neighbor_pixels() -> list[tuple[str, bytes]]:
            ids = []
            for index, shot in enumerate(context.shots):
                if shot["asset_id"] != aid:
                    continue
                for neighbor in (
                    next(
                        (
                            s
                            for s in reversed(context.shots[:index])
                            if s["asset_id"] in image_data and s["asset_id"] != aid
                        ),
                        None,
                    ),
                    next(
                        (
                            s
                            for s in context.shots[index + 1 :]
                            if s["asset_id"] in image_data and s["asset_id"] != aid
                        ),
                        None,
                    ),
                ):
                    if (
                        neighbor
                        and neighbor["asset_id"] in image_data
                        and neighbor["asset_id"] != aid
                    ):
                        candidate = neighbor["asset_id"]
                        if candidate not in ids:
                            ids.append(candidate)
            return [(i, image_data[i]) for i in ids]

        for trial in range(2, 3) if sequence_repair else range(2):
            ap = f"{prefix}/assets/{aid}/attempt-{trial + 1:02d}"
            effective_refs = row["references"]
            withheld = []
            cached = resume.records.get(aid) if resume else None
            if cinematic_refine and cached and trial == 0:
                # Replay actual previously submitted references, including omissions.
                actual_ids = {r["asset_id"] for r in cached["reference_hashes"]}
                withheld = [
                    r["asset_id"] for r in effective_refs if r["asset_id"] not in actual_ids
                ]
                effective_refs = [r for r in effective_refs if r["asset_id"] in actual_ids]
            elif cinematic_refine:
                for ref in effective_refs:
                    ref_review = assets[ref["asset_id"]].get("review", {})
                    if any(
                        x["severity"] in {"major", "critical"}
                        and x["code"] in {"text", "source", "safety", "continuity"}
                        for x in ref_review.get("issues", [])
                    ):
                        withheld.append(ref["asset_id"])
                effective_refs = [r for r in effective_refs if r["asset_id"] not in withheld]
            ref_bytes = tuple(
                ReferenceImage(r["asset_id"], r["role"], image_data[r["asset_id"]])
                for r in effective_refs
            )
            if exemplar:
                effective_refs = [exemplar[0], *effective_refs]
                ref_bytes = (
                    ReferenceImage(exemplar[0]["asset_id"], "style", exemplar[1]),
                    *ref_bytes,
                )
            prior = resume.records.get(aid) if resume else None
            current_refs = [
                {"asset_id": r.asset_id, "role": r.role, "sha256": r.sha256} for r in ref_bytes
            ]
            exact_prior = (
                trial == 0
                and prior is not None
                and prior["reference_hashes"] == current_refs
                and prior["direction_sha256"] == sha256(canonical_bytes(row))
            )
            # Keep exact previously accepted provider requests cacheable. Fresh or
            # changed rows only receive deterministic fixed-role instructions.
            if exact_prior:
                prompt = prior["prompt"]
            else:
                prompt = final_image_prompt(row["image_prompt"], effective_refs, context)
            errors = (
                final_prompt_errors(row["image_prompt"])
                + final_prompt_errors(prompt)
                + style_prompt_errors(context, row["image_prompt"])
                + style_submission_errors(context, prompt, effective_refs)
            )
            if errors:
                corrected = None
                if (
                    director is not None
                    and mode == "llm"
                    and (not cinematic_refine or (trial == 0 and original_asset is None))
                ):
                    corrected, details, correction_usage = await correct_compiled_prompt(
                        context,
                        aid,
                        row["image_prompt"],
                        effective_refs,
                        director,
                        compiled=prompt,
                        errors=errors,
                    )
                    usage.add(correction_usage)
                    await _save_json(store, ap + "/compiled_prompt_correction.json", details)
                if corrected is None:
                    failure = {
                        "asset_id": aid,
                        "status": "failed",
                        "error": "compiled_prompt_validation",
                        "errors": errors,
                        "submission_attempted": False,
                    }
                    await _save_json(store, ap + "/result.json", failure)
                    assets[aid] = failure
                    break
                row["image_prompt"] = reference_prompt(corrected, row["references"])
                prompt = final_image_prompt(row["image_prompt"], effective_refs, context)
            # The creative prompt itself is never shortened by Python.
            if not cinematic_refine and not exact_prior and row["references"]:
                row["image_prompt"] = reference_prompt(row["image_prompt"], row["references"])
            if (
                final_prompt_errors(prompt)
                or style_prompt_errors(context, row["image_prompt"])
                or style_submission_errors(context, prompt, effective_refs)
            ):
                failure = {
                    "asset_id": aid,
                    "status": "failed",
                    "error": "compiled_prompt_validation",
                    "errors": final_prompt_errors(prompt)
                    + style_prompt_errors(context, row["image_prompt"])
                    + style_submission_errors(context, prompt, effective_refs),
                    "submission_attempted": False,
                }
                await _save_json(store, ap + "/result.json", failure)
                assets[aid] = failure
                break
            seed_parts = [source_key, aid, trial]
            if resume and trial > 0:
                seed_parts.append(resume.run_id)
            seed = int(sha256(canonical_bytes(seed_parts))[:8], 16) % 2**31
            if trial == 0 and prior:
                seed = prior["seed"]
            request = ImageRequest(aid, prompt, w, h, seed, ref_bytes)
            await _save_json(
                store,
                ap + "/request.json",
                {
                    **request.metadata(),
                    "provider": provider.provider,
                    "model": provider.model,
                    "source": context.payload["source"],
                    "visual_style": style,
                    "direction_sha256": sha256(canonical_bytes(row)),
                },
            )
            try:
                # Every attempted uncached submission (even uncertain) reserves capacity.
                result, cache_hit, key = await _generate_or_reuse(
                    store,
                    context,
                    provider,
                    request,
                    sha256(canonical_bytes([source_key, row])),
                    can_generate=attempted_images < limits.max_images,
                    previous=resume.store if resume else None,
                )
                cache_hits += int(cache_hit)
                attempted_images += int(not cache_hit)
                new_images += int(not cache_hit)
            except ImageFailed as exc:
                attempted_images += int(exc.submission_attempted)
                failure = {
                    "asset_id": aid,
                    "status": "failed",
                    "error": str(exc),
                    "request_id": exc.request_id,
                    "uncertain": exc.uncertain,
                }
                await _save_json(store, ap + "/result.json", failure)
                assets[aid] = failure
                break
            props = validate_image(result.data, expected=(w, h))
            ext = "png" if props["format"] == "PNG" else "jpg"
            image_key = ap + f"/image.{ext}"
            await store.put_bytes(image_key, result.data, content_type=props["mime"])
            metadata = {
                "asset_id": aid,
                "status": "generated",
                "file": image_key,
                **props,
                "provider": result.provider,
                "model": result.model,
                "request_id": result.request_id,
                "response_shape": result.response_shape,
                "elapsed_seconds": result.elapsed_seconds,
                "synthetic": result.synthetic,
                "usage": result.usage,
                "cache_hit": cache_hit,
                "request_key": key,
                "prompt_sha256": sha256(prompt.encode()),
                "reference_hashes": [
                    {"asset_id": r.asset_id, "role": r.role, "sha256": r.sha256} for r in ref_bytes
                ],
                "source_field_paths": row["source_field_paths"],
                "withheld_reference_ids": withheld,
            }
            image_results.append(metadata)
            await _save_json(store, ap + "/result.json", metadata)
            if aid not in preview_hashes:
                await emit_preview(metadata)
            reused = (
                revalidate_existing_review(prior["review"])
                if prior
                and prior["sha256"] == props["sha256"]
                and prior["request_key"] == key
                and review_model is not None
                else None
            )
            if reused is not None:
                review = reused
            elif review_model is not None and not result.synthetic:
                review, review_usage = await review_image(
                    context,
                    plan,
                    row,
                    result.data,
                    [(r.asset_id, r.data) for r in ref_bytes],
                    review_model,
                    allow_repair_prompt=(
                        cinematic_refine
                        and not sequence_repair
                        and trial == 0
                        and aid not in replacement_attempted
                        and repairs < limits.max_repairs
                        and attempted_images
                        + sum(
                            a["asset_id"] not in assets
                            and a["asset_id"] != aid
                            and (resume is None or a["asset_id"] not in resume.records)
                            for a in context.assets
                        )
                        < limits.max_images
                    ),
                    neighbor_images=neighbor_pixels() if cinematic_refine else None,
                    comparison=(original_image, original_asset.get("review", {}), reason)
                    if cinematic_refine and original_image is not None and original_asset
                    else None,
                )
                usage.add(review_usage)
            else:
                review = {
                    "status": "synthetic_fixture" if result.synthetic else "human_pending",
                    "requires_human_review": True,
                }
            await _save_json(store, ap + "/review.json", review)
            # Expose the actual persisted decision before any bounded replacement.
            # This callback is observational and never chooses a repair.
            if on_candidate_review is not None:
                await on_candidate_review(aid, trial + 1, str(review["status"]))
            if cinematic_refine:
                candidate = {
                    **metadata,
                    "status": (
                        "ready_for_review"
                        if review["status"] in {"critic_pass", "synthetic_fixture"} and not withheld
                        else "needs_review"
                    ),
                    "review": review,
                }
                if original_asset is not None:
                    improved = (
                        result.synthetic
                        or replacement_improves(original_asset.get("review", {}), review)
                    ) and not withheld
                    if improved:
                        assets[aid], image_data[aid] = candidate, result.data
                        warnings[:] = [w for w in warnings if w["asset_id"] != aid]
                        if candidate["status"] != "ready_for_review":
                            warnings.append({"asset_id": aid, "reason": "improved_but_unresolved"})
                    else:
                        assets[aid], image_data[aid] = original_asset, original_image
                        if original_row is not None:
                            plan["asset_directions"] = [
                                original_row if r["asset_id"] == aid else r
                                for r in plan["asset_directions"]
                            ]
                        warnings.append(
                            {
                                "asset_id": aid,
                                "reason": "replacement_not_better",
                                "replacement_review": review.get("status"),
                            }
                        )
                    return improved
                # Distinct quality failure: preserve actual usable pixels, not an
                # accepted verdict; they remain eligible for technical M7 handoff.
                assets[aid], image_data[aid] = candidate, result.data
                if candidate["status"] != "ready_for_review":
                    warnings.append(
                        {
                            "asset_id": aid,
                            "reason": review["status"],
                            "withheld_reference_ids": withheld,
                        }
                    )
                revised_prompt = review.get("revised_image_prompt")
                if (
                    review["status"] == "critic_reject"
                    and revised_prompt
                    and aid not in replacement_attempted
                    and repairs < limits.max_repairs
                    and attempted_images
                    + sum(
                        a["asset_id"] not in assets
                        and (resume is None or a["asset_id"] not in resume.records)
                        for a in context.assets
                    )
                    < limits.max_images
                    and not final_prompt_errors(revised_prompt)
                    and not style_prompt_errors(context, revised_prompt)
                    and not final_prompt_errors(
                        final_image_prompt(revised_prompt, effective_refs, context)
                    )
                    and "reference conditioning:" not in revised_prompt.lower()
                ):
                    original_asset, original_image, original_row = (
                        candidate,
                        result.data,
                        copy.deepcopy(row),
                    )
                    reason = review.get("summary", "Material visual defect")
                    row["image_prompt"] = revised_prompt
                    replacement_attempted.add(aid)
                    repairs += 1
                    continue
                return candidate["status"] == "ready_for_review"
            if review["status"] == "critic_reject":
                assets[aid] = {**metadata, "status": "needs_review", "review": review}
                if (
                    trial == 0
                    and repairs < limits.max_repairs
                    # Preserve capacity for every not-yet-attempted base still on
                    # a fresh run; optional repairs never eat the base budget.
                    and attempted_images
                    + sum(
                        a["asset_id"] not in assets
                        and (resume is None or a["asset_id"] not in resume.records)
                        for a in context.assets
                    )
                    < limits.max_images
                    and director is not None
                ):
                    repairs += 1
                    revised, details, repair_usage = await repair_visual_asset(
                        context,
                        plan,
                        aid,
                        {k: v for k, v in review.items() if k != "review_attempts"},
                        director,
                    )
                    usage.add(repair_usage)
                    await _save_json(store, ap + "/repair_direction.json", details)
                    if revised is not None:
                        if cinematic_refine:
                            revised, _ = enforce_anchors(context, revised, [])
                        revised_row = next(
                            r for r in revised["asset_directions"] if r["asset_id"] == aid
                        )
                        if all(r["asset_id"] in image_data for r in revised_row["references"]):
                            if cinematic_refine and revised_row["references"]:
                                revised_row["image_prompt"] = reference_prompt(
                                    revised_row["image_prompt"], revised_row["references"]
                                )
                            plan, row = revised, revised_row
                            continue
                contact.append((aid + " REJECTED", result.data))
                break
            if review["status"] == "critic_unavailable":
                assets[aid] = {**metadata, "status": "needs_review", "review": review}
                # A malformed/unavailable review is not evidence of a bad image.
                # Permit technically verified conditioning, but never call it accepted.
                image_data[aid] = result.data
                contact.append((aid + " REVIEW", result.data))
                break
            assets[aid] = {**metadata, "status": "ready_for_review", "review": review}
            # Technical candidate is a conditioning anchor only; human review is pending.
            image_data[aid] = result.data
            contact.append((aid, result.data))
            break

        if cinematic_refine and original_asset is not None:
            assets[aid], image_data[aid] = original_asset, original_image
            if original_row is not None:
                plan["asset_directions"] = [
                    original_row if r["asset_id"] == aid else r for r in plan["asset_directions"]
                ]
            warnings.append({"asset_id": aid, "reason": "replacement_failed_original_retained"})
            return False
        return False

    async def emit_selected(asset: dict) -> None:
        # Replace the initial preview only when the pipeline retains different pixels.
        if asset.get("file") and asset.get("sha256"):
            await emit_preview(asset)
        # A passed critic response alone is not enough: emit only the actual retained
        # candidate, after all per-image repair/selection decisions have settled.
        if (
            on_asset_selected is not None
            and asset.get("status") == "ready_for_review"
            and asset.get("review", {}).get("status") in {"critic_pass", "synthetic_fixture"}
        ):
            await on_asset_selected(asset)

    for aid in [r["asset_id"] for r in plan["asset_directions"]]:
        await render_asset(next(r for r in plan["asset_directions"] if r["asset_id"] == aid))
        await emit_selected(assets[aid])

    # Fresh runs do their actual-image sequence critique and optional targeted
    # repair in this SAME workflow. No fresh image batch or separate dispatch.
    if cinematic_refine and len(image_data) == len(context.assets):
        assert review_model is not None
        assessed = await assess_sequence(
            context, plan, base_cues(context), image_data, review_model, final=False
        )
        usage.add(assessed.usage)
        await _save_json(
            store, prefix + "/cinematic_planning_attempts.json", {"attempts": assessed.attempts}
        )
        cinematic_plan = assessed.assessment
        if cinematic_plan is not None:
            for target in cinematic_plan.material_repairs:
                aid = target.asset_id
                # A post-batch replacement must not invalidate the actual bytes
                # which previously conditioned selected descendants. Preserve the
                # anchor and surface the unresolved defect instead of claiming
                # stale-reference continuity (a resumed pass can re-render the chain).
                dependents = [
                    other_id
                    for other_id, asset in assets.items()
                    if other_id != aid
                    and other_id in image_data
                    and any(
                        ref["asset_id"] == aid and ref["sha256"] == assets[aid]["sha256"]
                        for ref in asset.get("reference_hashes", [])
                    )
                ]
                if dependents:
                    sequence_repair_results.append(
                        {
                            "asset_id": aid,
                            "status": "deferred_dependency",
                            "dependent_asset_ids": dependents,
                            "reason": target.reason,
                        }
                    )
                    continue
                if (
                    aid in replacement_attempted
                    or repairs >= limits.max_repairs
                    or attempted_images >= limits.max_images
                ):
                    sequence_repair_results.append(
                        {
                            "asset_id": aid,
                            "status": "deferred_budget_or_mode",
                            "reason": target.reason,
                        }
                    )
                    continue
                # Keep accepted bytes if a proposed replacement is worse or fails.
                previous_plan = plan
                previous_asset = assets[aid]
                previous_image = image_data[aid]
                revised = copy.deepcopy(plan)
                target_row = next(r for r in revised["asset_directions"] if r["asset_id"] == aid)
                target_row["image_prompt"] = target.revised_image_prompt
                if final_prompt_errors(
                    final_image_prompt(
                        target_row["image_prompt"],
                        ([exemplar[0]] if exemplar else []) + target_row["references"],
                        context,
                    )
                ) or style_prompt_errors(context, target_row["image_prompt"]):
                    sequence_repair_results.append(
                        {"asset_id": aid, "status": "invalid_prompt", "reason": target.reason}
                    )
                    continue
                plan = revised
                replacement_attempted.add(aid)
                repairs += 1
                replaced = await render_asset(
                    target_row, sequence_repair=True, reason=target.reason
                )
                if replaced:
                    await emit_selected(assets[aid])
                    geometry_invalidated.add(aid)
                    sequence_repair_results.append(
                        {
                            "asset_id": aid,
                            "status": "replaced"
                            if assets[aid]["status"] == "ready_for_review"
                            else "replaced_needs_review",
                        }
                    )
                else:
                    sequence_repair_results.append(
                        {"asset_id": aid, "status": "retained_original", "reason": target.reason}
                    )
                    plan = previous_plan
                    assets[aid] = previous_asset
                    image_data[aid] = previous_image
            await _save_json(
                store,
                prefix + "/cinematic_plan.json",
                {
                    "sequence_assessment": cinematic_plan.model_dump(),
                    "changes": cinematic_changes,
                    "measured_cut_candidates": candidates,
                    "source": context.payload["source"],
                    "visual_style": style,
                },
            )
    insert_rows = []
    final_cues = base_cues(context)
    final_sequence_ok = not cinematic_refine or cinematic_plan is not None
    if cinematic_plan is not None:
        assert review_model is not None
        candidate_map = {c["cut_id"]: c for c in candidates}
        for idx, proposal in enumerate(cinematic_plan.inserts, 1):
            cut = candidate_map[proposal.cut_id]
            parent_cue = next(c for c in final_cues if c["cue_id"] == proposal.parent_shot_id)
            parent_id = parent_cue["asset_id"]
            iid = f"I{idx:03d}"
            ip = f"{prefix}/assets/{iid}/attempt-01"
            entry = {
                "asset_id": iid,
                "parent_shot_id": proposal.parent_shot_id,
                "cut_id": proposal.cut_id,
                "start_sample": cut["start_sample"],
                "end_sample": cut["parent_end_sample"],
                "sample_rate_hz": cut["sample_rate_hz"],
                "reason": proposal.reason,
                "motion": proposal.motion,
                "framing": proposal.framing,
                "source_span_id": cut["span_id"],
                "status": "not_generated",
            }
            if parent_id not in image_data:
                entry["reason"] = "Parent asset not available"
                insert_rows.append(entry)
                continue
            parent = next(r for r in plan["asset_directions"] if r["asset_id"] == parent_id)
            references = [
                {
                    "asset_id": parent_id,
                    "role": "identity",
                    "preserve": "Same person/object, location and coherent palette from parent",
                    "change": "A distinct closer angle and the selected narration's visual action",
                }
            ]
            provider_refs = ([exemplar[0]] if exemplar else []) + references
            prompt = final_image_prompt(proposal.image_prompt, provider_refs, context)
            errors = (
                final_prompt_errors(proposal.image_prompt)
                + final_prompt_errors(prompt)
                + style_prompt_errors(context, proposal.image_prompt)
                + style_submission_errors(context, prompt, provider_refs)
            )
            if errors:
                corrected = None
                if director is not None and mode == "llm" and not cinematic_refine:
                    corrected, details, correction_usage = await correct_compiled_prompt(
                        context,
                        iid,
                        proposal.image_prompt,
                        references,
                        director,
                        compiled=prompt,
                        errors=errors,
                    )
                    usage.add(correction_usage)
                    await _save_json(store, ip + "/compiled_prompt_correction.json", details)
                if corrected is None:
                    entry.update(
                        {
                            "status": "failed",
                            "error": "compiled_prompt_validation",
                            "errors": errors,
                            "submission_attempted": False,
                        }
                    )
                    insert_rows.append(entry)
                    await _save_json(store, ip + "/result.json", entry)
                    continue
                proposal = proposal.model_copy(update={"image_prompt": corrected})
                prompt = final_image_prompt(proposal.image_prompt, provider_refs, context)
            if (
                final_prompt_errors(prompt)
                or style_prompt_errors(context, proposal.image_prompt)
                or style_submission_errors(context, prompt, provider_refs)
            ):
                entry.update(
                    {
                        "status": "failed",
                        "error": "compiled_prompt_validation",
                        "errors": final_prompt_errors(prompt),
                        "submission_attempted": False,
                    }
                )
                insert_rows.append(entry)
                await _save_json(store, ip + "/result.json", entry)
                continue
            ref_bytes = (ReferenceImage(parent_id, "identity", image_data[parent_id]),)
            if exemplar:
                ref_bytes = (
                    ReferenceImage(exemplar[0]["asset_id"], "style", exemplar[1]),
                    *ref_bytes,
                )
            request = ImageRequest(
                iid,
                prompt,
                w,
                h,
                int(sha256(canonical_bytes([source_key, iid, proposal.cut_id]))[:8], 16) % 2**31,
                ref_bytes,
            )
            insert_key = sha256(canonical_bytes([source_key, proposal.model_dump(), cut]))
            await _save_json(
                store,
                ip + "/request.json",
                {
                    **request.metadata(),
                    "source": context.payload["source"],
                    "visual_style": style,
                    "proposal": proposal.model_dump(),
                    "cut": cut,
                },
            )
            try:
                result, hit, key = await _generate_or_reuse(
                    store,
                    context,
                    provider,
                    request,
                    insert_key,
                    can_generate=attempted_images < limits.max_images,
                    previous=resume.store if resume else None,
                )
            except ImageFailed as exc:
                attempted_images += int(exc.submission_attempted)
                entry.update({"status": "failed", "error": str(exc), "uncertain": exc.uncertain})
                insert_rows.append(entry)
                await _save_json(store, ip + "/result.json", entry)
                continue
            cache_hits += int(hit)
            attempted_images += int(not hit)
            new_images += int(not hit)
            props = validate_image(result.data, expected=(w, h))
            file = ip + ("/image.png" if props["format"] == "PNG" else "/image.jpg")
            await store.put_bytes(file, result.data, content_type=props["mime"])
            review_row = {
                **parent,
                "asset_id": iid,
                "image_prompt": prompt,
                "purpose": proposal.reason,
                "references": references,
                "composition": {**parent["composition"], "framing": proposal.framing},
            }
            if result.synthetic:
                review = {"status": "synthetic_fixture", "requires_human_review": True}
            else:
                review, ru = await review_image(
                    context,
                    plan,
                    review_row,
                    result.data,
                    [(parent_id, image_data[parent_id])],
                    review_model,
                )
                usage.add(ru)
            await _save_json(store, ip + "/review.json", review)
            ready = review["status"] in {"critic_pass", "synthetic_fixture"}
            entry.update(
                {
                    **props,
                    "file": file,
                    "status": "ready_for_review" if ready else "needs_review",
                    "review": review,
                    "request_key": key,
                    "cache_hit": hit,
                    "provider": result.provider,
                    "model": result.model,
                    "usage": result.usage,
                }
            )
            await _save_json(store, ip + "/result.json", entry)
            image_results.append(entry)
            insert_rows.append(entry)
            if ready:
                await emit_selected(entry)
                image_data[iid] = result.data
                parent_cue["start_sample"] = cut["parent_start_sample"]
                parent_cue["end_sample"] = cut["start_sample"]
                parent_cue["sample_rate_hz"] = cut["sample_rate_hz"]
                offset = final_cues.index(parent_cue)
                final_cues.insert(
                    offset + 1,
                    {
                        "cue_id": proposal.parent_shot_id + "-" + iid,
                        "parent_shot_id": proposal.parent_shot_id,
                        "asset_id": iid,
                        "start_sample": cut["start_sample"],
                        "end_sample": cut["parent_end_sample"],
                        "sample_rate_hz": cut["sample_rate_hz"],
                        "motion": proposal.motion,
                        "transition": "cut",
                        "verse_overlay": None,
                        "insert_intent": proposal.reason,
                        "source_span_id": cut["span_id"],
                    },
                )
        # Include exact measured ranges for all non-insert parent cues, including verse cards.
        timeline = json.loads(context.raw_files["audio_timeline.json"])
        times = {r["shot_id"]: r for r in timeline["shots"]}
        for cue in final_cues:
            if "start_sample" not in cue:
                t = times[cue["parent_shot_id"]]
                cue.update(
                    {
                        "start_sample": t["start_sample"],
                        "end_sample": t["end_sample"],
                        "sample_rate_hz": timeline["audio"]["sample_rate_hz"],
                    }
                )
        assets_by_id = {**assets, **{r["asset_id"]: r for r in insert_rows}}
        for cue in final_cues:
            asset = assets_by_id.get(cue["asset_id"], {})
            cue["asset_file"] = asset.get("file") if cue["asset_id"] in image_data else None
            cue["asset_sha256"] = asset.get("sha256") if cue["asset_id"] in image_data else None
            cue["asset_status"] = asset.get("status", "programmatic_card")
        await _save_json(
            store,
            prefix + "/insert_manifest.json",
            {"source": context.payload["source"], "visual_style": style, "inserts": insert_rows},
        )
        # The one whole-sequence review describes the actual pre-repair
        # sequence. A targeted replacement was individually compared to its
        # original and actual neighbors. Never claim old geometry for new pixels.
        geometry_invalidated.update(
            r["asset_id"] for r in insert_rows if r["status"] == "ready_for_review"
        )
        assessment = cinematic_plan.model_dump()
        assessment["geometry"] = [
            g for g in assessment["geometry"] if g["asset_id"] not in geometry_invalidated
        ]
        changed_cues = {c["cue_id"] for c in final_cues if c["asset_id"] in geometry_invalidated}
        changed_cues.update(c["parent_shot_id"] for c in final_cues if c.get("insert_intent"))
        assessment["transitions"] = [
            t
            for t in assessment["transitions"]
            if t["from_cue_id"] not in changed_cues and t["to_cue_id"] not in changed_cues
        ]
        final_sequence_ok = all(item["status"] == "replaced" for item in sequence_repair_results)
        await _save_json(
            store,
            prefix + "/cinematic_sequence_manifest.json",
            {
                "source": context.payload["source"],
                "visual_style": style,
                "visual_cues": final_cues,
                "assessment": assessment,
                "assessment_scope": "pre_targeted_replacements",
                "geometry_invalidated_asset_ids": sorted(geometry_invalidated),
                "transition_guidance_invalidated_cue_ids": sorted(changed_cues),
                "geometry_is_advisory": True,
                "status": "ready_for_review" if final_sequence_ok else "needs_review",
            },
        )
        contact = [
            (c["cue_id"] + " " + c["asset_id"], image_data[c["asset_id"]])
            for c in final_cues
            if c["asset_id"] in image_data
        ]
    if cinematic_refine and cinematic_plan is None:
        timeline = json.loads(context.raw_files["audio_timeline.json"])
        times = {r["shot_id"]: r for r in timeline["shots"]}
        for cue in final_cues:
            t = times[cue["parent_shot_id"]]
            asset = assets.get(cue["asset_id"], {})
            cue.update(
                {
                    "start_sample": t["start_sample"],
                    "end_sample": t["end_sample"],
                    "sample_rate_hz": timeline["audio"]["sample_rate_hz"],
                    "asset_file": asset.get("file") if cue["asset_id"] in image_data else None,
                    "asset_sha256": asset.get("sha256") if cue["asset_id"] in image_data else None,
                    "asset_status": asset.get("status", "programmatic_card"),
                }
            )
        await _save_json(
            store,
            prefix + "/cinematic_sequence_manifest.json",
            {
                "source": context.payload["source"],
                "visual_style": style,
                "visual_cues": final_cues,
                "status": "needs_review" if len(image_data) == len(context.assets) else "partial",
                "assessment": None,
                "geometry_is_advisory": True,
            },
        )
    if cinematic_refine:
        contact = [
            (c["cue_id"] + " " + c["asset_id"], image_data[c["asset_id"]])
            for c in final_cues
            if c["asset_id"] in image_data
        ]
        for cue in final_cues:
            asset = assets.get(cue["asset_id"]) or next(
                (r for r in insert_rows if r["asset_id"] == cue["asset_id"]), None
            )
            cue["asset_status"] = asset["status"] if asset else "programmatic_card"
    await _save_json(store, prefix + "/visual_direction_applied.json", plan)
    manifest = {
        "schema_version": "1",
        "source": context.payload["source"],
        "visual_style": style,
        "assets": [assets[a["asset_id"]] for a in context.assets],
    }
    shot_rows = []
    for shot in context.shots:
        aid = shot["asset_id"]
        asset = assets.get(aid) if aid else None
        status = "programmatic_card" if aid is None else asset["status"]
        shot_rows.append(
            {
                **shot,
                "media_kind": "programmatic_card" if aid is None else "still",
                "asset_status": status,
                "asset_file": asset.get("file") if asset and aid in image_data else None,
                "asset_sha256": asset.get("sha256") if asset and aid in image_data else None,
            }
        )
    shot_manifest = {
        "schema_version": "1",
        "source": context.payload["source"],
        "visual_style": style,
        "timing_kind": (
            context.payload["optional_audio"]["timing_kind"]
            if context.payload["optional_audio"]
            else "M4 estimated"
        ),
        "shots": shot_rows,
        **(
            {
                "visual_cues": final_cues,
                "technical_handoff_ready": all(a["asset_id"] in image_data for a in context.assets),
                "publication_blocked": not final_sequence_ok
                or any(a["status"] != "ready_for_review" for a in assets.values()),
            }
            if cinematic_refine
            else {}
        ),
    }
    await _save_json(store, prefix + "/asset_manifest.json", manifest)
    await _save_json(store, prefix + "/shot_visual_manifest.json", shot_manifest)
    if contact:
        sheet = await asyncio.to_thread(_contact_sheet, contact)
        await store.put_bytes(prefix + "/contact_sheet.png", sheet, content_type="image/png")
    ready_count = sum(a["status"] == "ready_for_review" for a in assets.values())
    technical_ready = len(image_data.keys() & {a["asset_id"] for a in context.assets}) == len(
        context.assets
    )
    status = (
        "ready_for_review"
        if ready_count == len(context.assets) and final_sequence_ok
        else "ready_with_warnings"
        if cinematic_refine and technical_ready
        else "partial"
    )
    report = {
        "status": status,
        "episode_id": context.episode_id,
        "revision": context.revision,
        "director": outcome.report,
        "visual_style": style,
        "asset_count": len(context.assets),
        "shot_count": len(context.shots),
        "ready_count": ready_count,
        "technically_usable_count": sum(a in image_data for a in assets),
        "visual_cue_count": len(final_cues),
        "insert_requested_count": len(cinematic_plan.inserts) if cinematic_plan else 0,
        "new_images": new_images,
        "attempted_images": attempted_images,
        "cache_hits": cache_hits,
        "repair_requests": repairs,
        "cinematic_refine": cinematic_refine,
        "cinematic_changed_assets": cinematic_changes,
        "cinematic_first_pass": adaptive_first_pass,
        "cinematic_architecture": "v3" if cinematic_refine else None,
        "scene_rewrite_calls": 0 if cinematic_refine else None,
        "replacement_attempted_asset_ids": sorted(replacement_attempted),
        "technical_handoff_ready": technical_ready,
        "publication_blocked": status != "ready_for_review",
        "quality_warnings": warnings,
        "scene_continuity_fallbacks": scene_continuity_fallbacks,
        "sequence_repairs": sequence_repair_results,
        "insert_count": len([r for r in insert_rows if r["status"] == "ready_for_review"]),
        "cinematic_sequence_review_ready": final_sequence_ok if cinematic_refine else None,
        "cinematic_sequence_review_status": (
            "not_requested"
            if not cinematic_refine
            else "ready_for_human_review"
            if final_sequence_ok
            else "unresolved_material_repairs"
            if any(x["status"] != "replaced" for x in sequence_repair_results)
            else "assessment_unavailable_or_incomplete"
        ),
        "resumed_from_run_id": resume.run_id if resume else None,
        "review_and_repair_usage": vars(usage),
        "synthetic": provider.provider == "fixture",
        "image_provider": provider.provider,
        "image_model": provider.model,
        "image_results": image_results,
        "human_review_required": True,
        "artifact_prefix": prefix,
        "warnings": context.payload["warnings"],
    }
    await _save_json(store, prefix + "/visual_report.json", report)
    lines = [
        f"# M6 visual run — {context.payload['episode']['title']}",
        "",
        f"Status: {status}. Human visual approval pending.",
        "",
        f"Reviewed/ready: {ready_count}/{len(context.assets)}; shots: {len(context.shots)}",
        f"Technically usable: {len(image_data)}",
        f"New images: {new_images}; cache hits: {cache_hits}; repairs: {repairs}",
        "",
        "## Assets",
        "",
    ]
    for a in manifest["assets"]:
        lines += [f"- {a['asset_id']}: {a['status']} — {a.get('file', a.get('error', ''))}"]
    lines += [
        "",
        "See contact_sheet.png for ordered candidate thumbnails; no visual approval implied.",
    ]
    await store.put_bytes(
        prefix + "/visual.md", ("\n".join(lines) + "\n").encode(), content_type="text/markdown"
    )
    return VisualResult(report, manifest, shot_manifest)
