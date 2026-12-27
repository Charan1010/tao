"""Optional sequence-level refinement using actual accepted stills and M5 cut cues."""

from __future__ import annotations

import base64
import copy
import io
import json
import re
from dataclasses import dataclass
from typing import Literal

from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from backend.agents.visual_context import DOCS, VisualContext, VisualFailed, canonical_bytes
from backend.agents.visual_director import requests_generated_text, validate_direction
from backend.agents.visual_review import image_part
from backend.providers.azure_llm import (
    JSON_OBJECT_RESPONSE,
    LanguageModel,
    LlmError,
    Message,
    Usage,
    safe_llm_diagnostic,
    strict_json_schema,
)

SEQUENCE_PROMPT = (DOCS / "08_CINEMATIC_SEQUENCE_PROMPT.md").read_text(encoding="utf-8")
SCENE_PROMPT = (DOCS / "10_FIRST_PASS_CONTINUITY_PROMPT.md").read_text(encoding="utf-8")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Rect(Strict):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def contained(self) -> Rect:
        if self.x + self.width > 1.000001 or self.y + self.height > 1.000001:
            raise ValueError("Rectangle outside image")
        return self


class Geometry(Strict):
    asset_id: str
    focal_x: float = Field(ge=0, le=1)
    focal_y: float = Field(ge=0, le=1)
    subject_rect: Rect
    caption_safe_rect: Rect | None
    safe_crop_margin_pct: float = Field(ge=0, le=10)
    screen_direction: Literal["left", "right", "up", "down", "center", "none", "uncertain"]
    confidence: Literal["high", "medium", "low"]
    notes: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def focal_inside(self) -> Geometry:
        r = self.subject_rect
        if not (r.x <= self.focal_x <= r.x + r.width and r.y <= self.focal_y <= r.y + r.height):
            raise ValueError("Focal point outside estimated subject rectangle")
        return self


class Transition(Strict):
    from_cue_id: str
    to_cue_id: str
    bridge: str = Field(min_length=1, max_length=300)
    recommended_transition: Literal["cut", "dissolve", "fade"]
    risk: Literal["low", "medium", "high"]
    notes: str = Field(min_length=1, max_length=500)


class RepairTarget(Strict):
    asset_id: str
    reason: str = Field(min_length=1, max_length=500)
    revised_image_prompt: str = Field(min_length=10, max_length=1800)


class InsertChoice(Strict):
    parent_shot_id: str
    cut_id: str
    image_prompt: str = Field(min_length=10, max_length=1800)
    reason: str = Field(min_length=1, max_length=500)
    framing: str = Field(min_length=3, max_length=400)
    motion: Literal[
        "static",
        "slow_push",
        "slow_pull",
        "slow_pan_left",
        "slow_pan_right",
        "slow_pan_up",
        "slow_pan_down",
    ]


class SequenceAssessment(Strict):
    geometry: list[Geometry] = Field(max_length=50)
    transitions: list[Transition] = Field(max_length=70)
    material_repairs: list[RepairTarget] = Field(max_length=2)
    inserts: list[InsertChoice] = Field(max_length=2)
    summary: str = Field(min_length=1, max_length=1500)


@dataclass
class AssessmentResult:
    assessment: SequenceAssessment | None
    attempts: list[dict]
    usage: Usage


def cut_candidates(context: VisualContext) -> list[dict]:
    """Only observed M5 span starts inside ordinary long shots. Never invent a time."""
    if (
        not context.payload["optional_audio"]
        or context.payload["optional_audio"]["timing_kind"] != "measured"
    ):
        raise VisualFailed("Cinematic refinement requires actual measured M5 timing")
    timeline = json.loads(context.raw_files["audio_timeline.json"])
    sr = timeline["audio"]["sample_rate_hz"]
    shots = {s["shot_id"]: s for s in context.shots}
    times = {s["shot_id"]: s for s in timeline["shots"]}
    directions = {s["span_id"]: s for s in context.payload["optional_audio"]["directions"]}
    choices: list[dict] = []
    seen = set()
    for span in sorted(timeline["spans"], key=lambda r: r.get("start_sample") or 0):
        sid = span["shot_id"]
        shot, t = shots[sid], times[sid]
        cut = span.get("start_sample")
        if (
            shot["asset_id"] is None
            or shot.get("verse_overlay")
            or t["end_sample"] - t["start_sample"] < 12 * sr
            or not isinstance(cut, int)
            or not t["start_sample"] + 4 * sr <= cut <= t["end_sample"] - 4 * sr
            or (sid, cut) in seen
        ):
            continue
        seen.add((sid, cut))
        direction = directions.get(span["span_id"], {})
        choices.append(
            {
                "cut_id": f"C{len(choices) + 1:03d}",
                "parent_shot_id": sid,
                "span_id": span["span_id"],
                "start_sample": cut,
                "sample_rate_hz": sr,
                "parent_start_sample": t["start_sample"],
                "parent_end_sample": t["end_sample"],
                "text": span["text"],
                "delivery_intent": direction.get("intent"),
            }
        )
    return choices


def reference_prompt(prompt: str, refs: list[dict]) -> str:
    """FLUX accepts reference bytes in order, not role metadata; spell out their function."""
    prompt = prompt.split("\nReference conditioning:", 1)[0].strip()
    if not refs:
        return prompt

    def compile_refs(max_metadata: int) -> str:
        directives = []
        for i, ref in enumerate(refs, 1):
            directives.append(
                f"Reference image {i} is for {ref['role']}. Preserve: "
                f"{ref['preserve'][:max_metadata]}. Change: {ref['change'][:max_metadata]}. "
                "Follow the newly described scene; do not copy "
                "unrequested pose, framing, background, lighting or props."
            )
        return prompt + "\nReference conditioning: " + " ".join(directives)

    compiled = compile_refs(300)
    # Preserve all metadata if it fits. If not, bound only reference annotations;
    # the creative image prompt is never clipped and full annotations stay in the plan.
    return compiled if len(compiled) <= 3000 else compile_refs(160)


def enforce_anchors(
    context: VisualContext, plan: dict, repairs: list[RepairTarget]
) -> tuple[dict, list[dict]]:
    """Enforce actual canonical reference dependencies; retain unchanged valid rows."""
    modified = copy.deepcopy(plan)
    rows = modified["asset_directions"]
    expected = [r["asset_id"] for r in rows]
    fixes = {r.asset_id: r for r in repairs}
    # A director may nominate a visually ideal later hero frame. Generation is
    # sequential: anchor from the earliest consuming asset instead.
    for anchor in modified["episode_look"]["continuity_anchors"]:
        if anchor["kind"] in {"person", "location", "object"}:
            anchor["anchor_asset_id"] = min(anchor["applies_to_asset_ids"], key=expected.index)
    changes = []
    for row in rows:
        aid = row["asset_id"]
        before = copy.deepcopy(row)
        refs = list(row["references"])
        mandatory: list[dict] = []
        for anchor in modified["episode_look"]["continuity_anchors"]:
            anchor_id, kind = anchor["anchor_asset_id"], anchor["kind"]
            if (
                kind not in {"person", "location", "object"}
                or aid == anchor_id
                or aid not in anchor["applies_to_asset_ids"]
            ):
                continue
            role = "identity" if kind == "person" else kind
            if expected.index(anchor_id) >= expected.index(aid):
                raise VisualFailed("Cinematic references require an earlier canonical anchor")
            if any(r["asset_id"] == anchor_id for r in mandatory):
                continue
            existing = next((r for r in refs if r["asset_id"] == anchor_id), None)
            if existing is not None:
                mandatory.append(existing)
                continue
            mandatory.append(
                {
                    "asset_id": anchor_id,
                    "role": role,
                    "preserve": anchor["stable_traits"][:290],
                    "change": "Apply the new shot's action, angle, environment and light; "
                    "do not inherit unrelated pose, props or scene details.",
                }
            )
        # Physical FLUX limit: first preserve actual canonical identities and
        # locations, then discretionary references. Remaining traits are in the
        # director's episode look and prompt, never invented third input images.
        priority = {"identity": 0, "location": 1, "object": 2, "palette": 3, "composition": 4}
        if len(mandatory) > 2:
            mandatory.sort(key=lambda r: priority[r["role"]])
        if all(r in refs for r in mandatory) and len(mandatory) <= 2:
            # Old accepted valid rows should remain byte-for-byte cacheable.
            refs = refs[:2]
        else:
            reserved_ids = {r["asset_id"] for r in mandatory}
            reserved_roles = {r["role"] for r in mandatory}
            refs = (
                mandatory
                + [
                    r
                    for r in refs
                    if r["asset_id"] not in reserved_ids and r["role"] not in reserved_roles
                ]
            )[:2]
        row["references"] = refs
        if aid in fixes:
            row["image_prompt"] = fixes[aid].revised_image_prompt
        if row != before:
            row["image_prompt"] = reference_prompt(row["image_prompt"], refs)
            changes.append(
                {
                    "asset_id": aid,
                    "reference_changed": refs != before["references"],
                    "reason": fixes[aid].reason if aid in fixes else "Canonical anchor enforcement",
                }
            )
    errors, missing = validate_direction(modified, context)
    if errors or missing:
        raise VisualFailed("Cinematic refinement invalid: " + "; ".join(errors))
    return modified, changes


def base_cues(context: VisualContext) -> list[dict]:
    return [
        {
            "cue_id": s["shot_id"],
            "parent_shot_id": s["shot_id"],
            "asset_id": s["asset_id"],
            "motion": s["motion"],
            "transition": s["transition"],
            "verse_overlay": s.get("verse_overlay"),
        }
        for s in context.shots
    ]


def _issues(
    assessment: SequenceAssessment,
    cues: list[dict],
    image_ids: list[str],
    candidates: list[dict],
    *,
    final: bool,
) -> list[str]:
    errors = []
    if [g.asset_id for g in assessment.geometry] != image_ids:
        errors.append("Geometry must cover actual image IDs exactly in supplied order")
    pairs = [(a["cue_id"], b["cue_id"]) for a, b in zip(cues, cues[1:], strict=False)]
    if [(t.from_cue_id, t.to_cue_id) for t in assessment.transitions] != pairs:
        errors.append("Transitions must cover ordered adjacent cues exactly")
    ids = [r.asset_id for r in assessment.material_repairs]
    if len(ids) != len(set(ids)) or set(ids) - set(image_ids):
        errors.append("Invalid or repeated repair targets")
    if any(requests_generated_text(r.revised_image_prompt) for r in assessment.material_repairs):
        errors.append("Repair includes generated text")
    cuts = {c["cut_id"]: c for c in candidates}
    parents = [i.parent_shot_id for i in assessment.inserts]
    if len(parents) != len(set(parents)):
        errors.append("Only one insert per parent shot")
    for i in assessment.inserts:
        if i.cut_id not in cuts or cuts[i.cut_id]["parent_shot_id"] != i.parent_shot_id:
            errors.append("Insert selected invalid measured cut")
        if requests_generated_text(i.image_prompt) or re.search(
            r"https?://|file://|data:image/", i.image_prompt, re.I
        ):
            errors.append("Insert includes generated text")
    if final and (assessment.material_repairs or assessment.inserts):
        errors.append("Final review must report geometry/transition only, no regeneration requests")
    return errors


def sequence_contact_parts(
    image_ids: list[str], images: dict[str, bytes], *, compact: bool = False
) -> list[dict]:
    """Ordered actual stills, labeled in separate margins, never cropped or synthesized.

    At most six stills per sheet; 512px portrait tiles for normal review.
    Individual-image review has already inspected full detail earlier.
    """
    tile_w, tile_h = (384, 680) if compact else (512, 910)
    label_h = 36
    parts = []
    for start in range(0, len(image_ids), 6):
        ids = image_ids[start : start + 6]
        cols = min(3, len(ids))
        rows = (len(ids) + cols - 1) // cols
        sheet = Image.new("RGB", (tile_w * cols, (tile_h + label_h) * rows), "#202124")
        draw = ImageDraw.Draw(sheet)
        for i, aid in enumerate(ids):
            x, y = (i % cols) * tile_w, (i // cols) * (tile_h + label_h)
            with Image.open(io.BytesIO(images[aid])) as im:
                im = im.convert("RGB")
                im.thumbnail((tile_w, tile_h), Image.Resampling.LANCZOS)
                sheet.paste(im, (x + (tile_w - im.width) // 2, y + (tile_h - im.height) // 2))
            draw.text(
                (x + 12, y + tile_h + 8), f"{start + i + 1:02d}  {aid}", fill="white", font_size=20
            )
        buf = io.BytesIO()
        sheet.save(buf, "JPEG", quality=88)
        parts.extend(
            [
                {
                    "type": "text",
                    "text": "Actual selected images in row-major order: " + ", ".join(ids),
                },
                {
                    "type": "image_url",
                    "image_url": {
                        "url": "data:image/jpeg;base64,"
                        + base64.b64encode(buf.getvalue()).decode(),
                        "detail": "high",
                    },
                },
            ]
        )
    return parts


def sequence_payload(
    context: VisualContext,
    plan: dict,
    cues: list[dict],
    image_ids: list[str],
    candidates: list[dict],
    *,
    final: bool,
) -> dict:
    """Compact ID-linked whole-film facts; do not duplicate raw receipts or overlay text."""
    research = context.payload["research"]
    return {
        "episode": context.payload["episode"],
        "research": {
            key: research[key]
            for key in (
                "coverage",
                "evidence_registry",
                "claim_mappings",
                "evidence_aliases",
                "research_findings",
            )
            if key in research
        },
        "beats": context.payload["beats"],
        "units": context.payload["units"],
        "approved_shots": context.shots,
        "treatment": context.payload["treatment"],
        "direction": plan,
        "ordered_cues": [
            {k: v for k, v in c.items() if k not in {"verse_overlay", "asset_file", "asset_sha256"}}
            for c in cues
        ],
        "image_ids_in_order": image_ids,
        "measured_cut_candidates": candidates,
        "audio": context.payload["optional_audio"],
        "stage": "final_review" if final else "refinement_plan",
    }


async def assess_sequence(
    context: VisualContext,
    plan: dict,
    cues: list[dict],
    images: dict[str, bytes],
    llm: LanguageModel,
    *,
    final: bool,
) -> AssessmentResult:
    candidates = [] if final else cut_candidates(context)
    image_ids = list(dict.fromkeys(c["asset_id"] for c in cues if c["asset_id"] in images))
    payload = sequence_payload(context, plan, cues, image_ids, candidates, final=final)
    schema = ("cinematic_sequence", strict_json_schema(SequenceAssessment))

    def review_messages(*, compact: bool, json_mode: bool) -> list[Message]:
        content = [{"type": "text", "text": canonical_bytes(payload).decode()}]
        content.extend(sequence_contact_parts(image_ids, images, compact=compact))
        instructions = (
            SEQUENCE_PROMPT + "\nInspect labeled actual images in row-major order across sheets. "
            "Geometry coordinates are normalized within each original image, not the sheet. "
            "Use conservative confidence where composition cannot be estimated; "
            "never infer hidden details."
        )
        if json_mode:
            instructions += (
                "\nReturn only one JSON object matching exactly this schema: "
                + json.dumps(schema[1])
            )
        return [{"role": "system", "content": instructions}, {"role": "user", "content": content}]

    messages = review_messages(compact=False, json_mode=False)
    active_schema = schema
    fallback_used = False
    validation_corrected = False
    correction_messages: list[Message] = []
    attempts = []
    usage = Usage()
    for _idx in range(3):
        try:
            resp = await llm.complete(
                messages,
                response_schema=active_schema,
                max_output_tokens=8000,
            )
        except Exception as exc:  # noqa: BLE001
            attempts.append(
                {
                    **safe_llm_diagnostic(exc, llm),
                    "stage": payload.get("stage", "scene_continuity"),
                    "text_bytes": len(canonical_bytes(payload)),
                    "image_count": sum(p["type"] == "image_url" for p in messages[1]["content"]),
                    "image_encoded_bytes": sum(
                        len(p["image_url"]["url"])
                        for p in messages[1]["content"]
                        if p["type"] == "image_url"
                    ),
                    "actual_image_ids": image_ids,
                    "review_transport": "json_object"
                    if active_schema == JSON_OBJECT_RESPONSE
                    else "strict",
                }
            )
            break_retry = not (
                not fallback_used
                and _idx < 2
                and isinstance(exc, LlmError)
                and exc.status_code == 400
                and exc.category
                in {
                    "schema_rejection",
                    "request_size_rejection",
                    "image_request_rejection",
                    "invalid_request_rejection",
                }
            )
            if break_retry:
                break
            fallback_used = True
            json_mode = exc.category in {"schema_rejection", "invalid_request_rejection"}
            active_schema = JSON_OBJECT_RESPONSE if json_mode else schema
            messages = review_messages(compact=True, json_mode=json_mode) + correction_messages
            continue
        usage.add(resp.usage)
        raw = resp.content or ""
        try:
            assessment = SequenceAssessment.model_validate_json(raw)
            errors = _issues(assessment, cues, image_ids, candidates, final=final)
            if not errors:
                attempts.append(
                    {
                        "response": raw,
                        "errors": [],
                        "actual_image_ids": image_ids,
                        "contact_sheet": True,
                        "fallback_used": fallback_used,
                    }
                )
                return AssessmentResult(assessment, attempts, usage)
        except ValidationError as exc:
            errors = [str(e["loc"]) + ": " + e["msg"] for e in exc.errors(include_input=False)]
        attempts.append({"response": raw, "errors": errors})
        if validation_corrected:
            break
        validation_corrected = True
        correction_messages = [
            {"role": "assistant", "content": raw},
            {
                "role": "user",
                "content": "Correct the same sequence assessment, not images. " + "; ".join(errors),
            },
        ]
        messages += correction_messages
    return AssessmentResult(None, attempts, usage)


class PreviousReference(Strict):
    asset_id: str
    role: Literal["identity", "location", "palette", "composition", "object"]
    preserve: str = Field(min_length=1, max_length=160)
    change: str = Field(min_length=1, max_length=160)


class SceneDirection(Strict):
    asset_id: str
    image_prompt: str = Field(min_length=10, max_length=1600)
    previous_reference: PreviousReference | None
    bridge_reason: str = Field(min_length=1, max_length=500)


def scene_context(
    context: VisualContext, plan: dict, aid: str, images: dict[str, bytes]
) -> tuple[dict, list[str]]:
    """Ordered consuming shots and adjacent cue intent, plus actual available predecessor."""
    shots = context.shots
    neighbors = []
    predecessors: list[str] = []
    for index, shot in enumerate(shots):
        if shot["asset_id"] != aid:
            continue
        neighbors.append(
            {
                "previous": shots[index - 1] if index else None,
                "current": shot,
                "next": shots[index + 1] if index + 1 < len(shots) else None,
            }
        )
        # A programmatic reading card may separate two generated scenes. Keep its
        # intent in the shot window, but use the preceding actual still if available.
        before = next(
            (s["asset_id"] for s in reversed(shots[:index]) if s["asset_id"] is not None), None
        )
        if before in images and before != aid and before not in predecessors:
            predecessors.append(before)
    relevant = {aid}
    for window in neighbors:
        relevant.update(s["asset_id"] for s in window.values() if s and s["asset_id"])
    evidence_ids = {
        evidence_id
        for direction in plan["asset_directions"]
        if direction["asset_id"] in relevant
        for evidence_id in direction["evidence_ids"]
    }
    # The plan includes all later intended scenes; no future image is fabricated.
    payload = {
        "episode": context.payload["episode"],
        "episode_look": plan["episode_look"],
        "sequence_plan": plan["asset_directions"],
        "ordered_shots": shots,
        "current_asset_id": aid,
        "adjacent_shots": [
            {k: v["shot_id"] if v else None for k, v in n.items()} for n in neighbors
        ],
        "actual_previous_image_ids": predecessors,
        "audio": context.payload["optional_audio"],
        "treatment": context.payload["treatment"],
        "beats": context.payload["beats"],
        "units": context.payload["units"],
        "research": {
            "coverage": context.payload["research"]["coverage"],
            "evidence": {
                i: context.payload["research"]["evidence_registry"][i] for i in sorted(evidence_ids)
            },
        },
    }
    return payload, predecessors


async def refine_scene_before_generation(
    context: VisualContext,
    plan: dict,
    aid: str,
    images: dict[str, bytes],
    llm: LanguageModel,
) -> tuple[dict | None, list[dict], Usage]:
    """One bounded scene adaptation with actual previous-image vision before FLUX."""
    payload, predecessors = scene_context(context, plan, aid, images)
    row = next(r for r in plan["asset_directions"] if r["asset_id"] == aid)
    supplied = list(dict.fromkeys(predecessors + [r["asset_id"] for r in row["references"]]))
    content = [{"type": "text", "text": canonical_bytes(payload).decode()}]
    for previous_id in supplied:
        if previous_id in images:
            content.extend(
                [
                    {"type": "text", "text": "Actual earlier selected image " + previous_id},
                    image_part(images[previous_id]),
                ]
            )
    messages: list[Message] = [
        {"role": "system", "content": SCENE_PROMPT},
        {"role": "user", "content": content},
    ]
    attempts: list[dict] = []
    usage = Usage()
    for _ in range(2):
        try:
            response = await llm.complete(
                messages,
                response_schema=("scene_continuity", strict_json_schema(SceneDirection)),
                max_output_tokens=2000,
            )
        except Exception as exc:  # noqa: BLE001
            attempts.append(
                {
                    **safe_llm_diagnostic(exc, llm),
                    "stage": payload.get("stage", "scene_continuity"),
                    "text_bytes": len(canonical_bytes(payload)),
                    "image_count": sum(p["type"] == "image_url" for p in content),
                    "image_encoded_bytes": sum(
                        len(p["image_url"]["url"]) for p in content if p["type"] == "image_url"
                    ),
                }
            )
            break
        usage.add(response.usage)
        raw = response.content or ""
        try:
            decoded = json.loads(raw)
            if isinstance(decoded, dict) and isinstance(decoded.get("bridge_reason"), str):
                decoded["bridge_reason"] = decoded["bridge_reason"][:500]
            direction = SceneDirection.model_validate(decoded)
            errors = []
            if direction.asset_id != aid:
                errors.append("Wrong current asset ID")
            changed = copy.deepcopy(plan)
            revised = next(r for r in changed["asset_directions"] if r["asset_id"] == aid)
            ref = direction.previous_reference
            if ref is not None:
                if any(
                    r["asset_id"] == ref.asset_id and r["role"] == ref.role
                    for r in revised["references"]
                ):
                    pass  # Existing canonical reference is already attached, keep it unchanged.
                elif (
                    ref.asset_id not in predecessors
                    or ref.asset_id in {r["asset_id"] for r in revised["references"]}
                    or len(revised["references"]) >= 2
                ):
                    errors.append(
                        "Additional reference must be an available unique previous still "
                        "within the two-reference limit"
                    )
                elif ref.role in {"identity", "location", "object"} and not any(
                    anchor["kind"] == ("person" if ref.role == "identity" else ref.role)
                    and {aid, ref.asset_id} <= set(anchor["applies_to_asset_ids"])
                    for anchor in changed["episode_look"]["continuity_anchors"]
                ):
                    errors.append(
                        "Identity/location/object reference needs a declared shared anchor"
                    )
                else:
                    revised["references"].append(ref.model_dump())
            revised["image_prompt"] = reference_prompt(
                direction.image_prompt, revised["references"]
            )
            validation, missing = validate_direction(changed, context)
            errors.extend(validation)
            if missing:
                errors.append("Missing direction rows")
            if not errors:
                attempts.append(
                    {"response": raw, "errors": [], "actual_previous_image_ids": predecessors}
                )
                return changed, attempts, usage
        except ValidationError as exc:
            errors = [str(e["loc"]) + ": " + e["msg"] for e in exc.errors(include_input=False)]
        except (ValueError, TypeError):
            errors = ["Invalid scene JSON"]
        attempts.append(
            {"response": raw, "errors": errors, "actual_previous_image_ids": predecessors}
        )
        messages += [
            {"role": "assistant", "content": raw},
            {
                "role": "user",
                "content": "Correct only the same current asset. " + "; ".join(errors),
            },
        ]
    return None, attempts, usage
