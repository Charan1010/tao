"""M6 orchestration: persistent immutable requests, bounded repairs and exact shot links."""

from __future__ import annotations

import asyncio
import io
import json
import uuid
from dataclasses import dataclass

from PIL import Image, ImageDraw
from pydantic import BaseModel, Field

from backend.agents.visual_context import VisualContext, VisualFailed, canonical_bytes, sha256
from backend.agents.visual_director import direct_visuals, repair_visual_asset
from backend.agents.visual_review import review_image
from backend.providers.azure_image import (
    ImageFailed,
    ImageProvider,
    ImageRequest,
    ImageResult,
    ReferenceImage,
    validate_image,
)
from backend.providers.azure_llm import LanguageModel, Usage
from backend.storage.interface import ArtifactExists, ArtifactStore, revision_key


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
) -> tuple[ImageResult, bool, str]:
    """Cache verified immutable original bytes only. Pending submit blocks blind retries."""
    configuration = {
        "provider": provider.provider,
        "model": provider.model,
        "endpoint": getattr(provider, "url", None),
    }
    key = sha256(
        canonical_bytes(
            {"config": configuration, "source": source_key, "request": request.metadata()}
        )
    )
    prefix = revision_key(context.episode_id, context.revision, "visual-cache", key)
    result_key = prefix + "/result.json"
    image_key = prefix + "/image"
    reservation = prefix + "/reservation.json"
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
) -> VisualResult:
    limits = limits or VisualLimits()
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
    outcome = await direct_visuals(context, director, mode=mode)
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
        }
        await _save_json(store, prefix + "/visual_report.json", report)
        return VisualResult(report, {}, {})
    plan = outcome.plan
    await _save_json(store, prefix + "/visual_direction.json", plan)
    assets: dict[str, dict] = {}
    image_data: dict[str, bytes] = {}
    contact: list[tuple[str, bytes]] = []
    usage = Usage()
    new_images = repairs = cache_hits = attempted_images = 0
    image_results: list[dict] = []
    # Canonical order is topological by validation. Review anchors before their descendants.
    for base_row in list(plan["asset_directions"]):
        aid = base_row["asset_id"]
        row = base_row
        refs = row["references"]
        blocked = [r["asset_id"] for r in refs if r["asset_id"] not in image_data]
        if blocked:
            assets[aid] = {"asset_id": aid, "status": "blocked", "missing_refs": blocked}
            continue
        for trial in range(2):
            ap = f"{prefix}/assets/{aid}/attempt-{trial + 1:02d}"
            ref_bytes = tuple(
                ReferenceImage(r["asset_id"], r["role"], image_data[r["asset_id"]])
                for r in row["references"]
            )
            prompt = row["image_prompt"]
            if not prompt.lower().endswith("no readable writing, text, logos or watermarks."):
                prompt += " No readable writing, text, logos or watermarks."
            seed = int(sha256(canonical_bytes([source_key, aid, trial]))[:8], 16) % 2**31
            request = ImageRequest(aid, prompt, w, h, seed, ref_bytes)
            await _save_json(
                store,
                ap + "/request.json",
                {
                    **request.metadata(),
                    "provider": provider.provider,
                    "model": provider.model,
                    "source": context.payload["source"],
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
            }
            image_results.append(metadata)
            await _save_json(store, ap + "/result.json", metadata)
            if review_model is not None and not result.synthetic:
                review, review_usage = await review_image(
                    context,
                    plan,
                    row,
                    result.data,
                    [(r.asset_id, r.data) for r in ref_bytes],
                    review_model,
                )
                usage.add(review_usage)
            else:
                review = {
                    "status": "synthetic_fixture" if result.synthetic else "human_pending",
                    "requires_human_review": True,
                }
            await _save_json(store, ap + "/review.json", review)
            if review["status"] == "critic_reject":
                assets[aid] = {**metadata, "status": "needs_review", "review": review}
                if (
                    trial == 0
                    and repairs < limits.max_repairs
                    and attempted_images < limits.max_images
                    and director is not None
                ):
                    repairs += 1
                    revised, details, repair_usage = await repair_visual_asset(
                        context, plan, aid, review, director
                    )
                    usage.add(repair_usage)
                    await _save_json(store, ap + "/repair_direction.json", details)
                    if revised is not None:
                        revised_row = next(
                            r for r in revised["asset_directions"] if r["asset_id"] == aid
                        )
                        if all(r["asset_id"] in image_data for r in revised_row["references"]):
                            plan, row = revised, revised_row
                            continue
                contact.append((aid + " REJECTED", result.data))
                break
            if review["status"] == "critic_unavailable":
                assets[aid] = {**metadata, "status": "needs_review", "review": review}
                contact.append((aid + " REVIEW", result.data))
                break
            assets[aid] = {**metadata, "status": "ready_for_review", "review": review}
            # Technical candidate is a conditioning anchor only; human review is pending.
            image_data[aid] = result.data
            contact.append((aid, result.data))
            break
    await _save_json(store, prefix + "/visual_direction_applied.json", plan)
    manifest = {
        "schema_version": "1",
        "source": context.payload["source"],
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
        "timing_kind": (
            context.payload["optional_audio"]["timing_kind"]
            if context.payload["optional_audio"]
            else "M4 estimated"
        ),
        "shots": shot_rows,
    }
    await _save_json(store, prefix + "/asset_manifest.json", manifest)
    await _save_json(store, prefix + "/shot_visual_manifest.json", shot_manifest)
    if contact:
        sheet = await asyncio.to_thread(_contact_sheet, contact)
        await store.put_bytes(prefix + "/contact_sheet.png", sheet, content_type="image/png")
    status = "ready_for_review" if len(image_data) == len(context.assets) else "partial"
    report = {
        "status": status,
        "episode_id": context.episode_id,
        "revision": context.revision,
        "director": outcome.report,
        "asset_count": len(context.assets),
        "shot_count": len(context.shots),
        "ready_count": len(image_data),
        "new_images": new_images,
        "attempted_images": attempted_images,
        "cache_hits": cache_hits,
        "repair_requests": repairs,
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
        f"Assets: {len(image_data)}/{len(context.assets)}; shots: {len(context.shots)}",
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
