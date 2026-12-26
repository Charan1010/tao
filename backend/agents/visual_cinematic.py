"""Optional sequence-level refinement using actual accepted stills and M5 cut cues."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from backend.agents.visual_context import DOCS, VisualContext, VisualFailed, canonical_bytes
from backend.agents.visual_director import requests_generated_text, validate_direction
from backend.agents.visual_review import image_part
from backend.providers.azure_llm import LanguageModel, Message, Usage, strict_json_schema

SEQUENCE_PROMPT = (DOCS / "08_CINEMATIC_SEQUENCE_PROMPT.md").read_text(encoding="utf-8")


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
    directives = []
    for i, ref in enumerate(refs, 1):
        directives.append(
            f"Reference image {i} is for {ref['role']}. Preserve: {ref['preserve']}. "
            f"Change: {ref['change']}. Follow the newly described scene; do not copy "
            "unrequested pose, framing, background, lighting or props."
        )
    return prompt + "\nReference conditioning: " + " ".join(directives)


def enforce_anchors(
    context: VisualContext, plan: dict, repairs: list[RepairTarget]
) -> tuple[dict, list[dict]]:
    """Enforce actual canonical reference dependencies; retain unchanged valid rows."""
    modified = copy.deepcopy(plan)
    rows = modified["asset_directions"]
    expected = [r["asset_id"] for r in rows]
    fixes = {r.asset_id: r for r in repairs}
    changes = []
    for row in rows:
        aid = row["asset_id"]
        before = copy.deepcopy(row)
        refs = list(row["references"])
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
            if any(r["asset_id"] == anchor_id for r in refs):
                # Prior image already conditioned by the canonical anchor. Preserve its
                # accepted bytes unless another material issue calls for a repair.
                continue
            refs = [r for r in refs if r["role"] != role]
            refs.append(
                {
                    "asset_id": anchor_id,
                    "role": role,
                    "preserve": anchor["stable_traits"][:290],
                    "change": "Apply the new shot's action, angle, environment and light; "
                    "do not inherit unrelated pose, props or scene details.",
                }
            )
        if len(refs) > 2:
            raise VisualFailed(f"{aid}: canonical anchor set exceeds two verified references")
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
    payload = {
        "episode": context.payload["episode"],
        "research": context.payload["research"],
        "beats": context.payload["beats"],
        "units": context.payload["units"],
        "approved_shots": context.shots,
        "treatment": context.payload["treatment"],
        "direction": plan,
        "ordered_cues": cues,
        "image_ids_in_order": image_ids,
        "measured_cut_candidates": candidates,
        "audio": context.payload["optional_audio"],
        "stage": "final_review" if final else "refinement_plan",
    }
    content = [{"type": "text", "text": canonical_bytes(payload).decode()}]
    for aid in image_ids:
        content.extend(
            [{"type": "text", "text": "Actual selected image " + aid}, image_part(images[aid])]
        )
    messages: list[Message] = [
        {
            "role": "system",
            "content": (SEQUENCE_PROMPT,),
        },
        {"role": "user", "content": content},
    ]
    attempts = []
    usage = Usage()
    for _idx in range(2):
        try:
            resp = await llm.complete(
                messages,
                response_schema=("cinematic_sequence", strict_json_schema(SequenceAssessment)),
                max_output_tokens=8000,
            )
        except Exception as exc:  # noqa: BLE001
            attempts.append({"transport_error": type(exc).__name__})
            break
        usage.add(resp.usage)
        raw = resp.content or ""
        try:
            assessment = SequenceAssessment.model_validate_json(raw)
            errors = _issues(assessment, cues, image_ids, candidates, final=final)
            if not errors:
                attempts.append({"response": raw, "errors": []})
                return AssessmentResult(assessment, attempts, usage)
        except ValidationError as exc:
            errors = [str(e["loc"]) + ": " + e["msg"] for e in exc.errors(include_input=False)]
        attempts.append({"response": raw, "errors": errors})
        messages += [
            {"role": "assistant", "content": raw},
            {
                "role": "user",
                "content": "Correct the same sequence assessment, not images. " + "; ".join(errors),
            },
        ]
    return AssessmentResult(None, attempts, usage)
