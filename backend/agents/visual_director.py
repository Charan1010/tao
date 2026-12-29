"""M6 creative direction: complete-episode context, strict asset coverage and targeted repair."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator

from backend.agents.visual_context import DOCS, VisualContext, VisualFailed, canonical_bytes, sha256
from backend.agents.visual_style import selected_style, style_instruction
from backend.providers.azure_llm import LanguageModel, Message, Usage, safe_llm_diagnostic

PROMPT_VERSION = "tao-m6-visual-director-v5"
SCHEMA = json.loads((DOCS / "visual_direction.schema.json").read_text(encoding="utf-8"))
PROMPT = (DOCS / "03_VISUAL_DIRECTOR_PROMPT.md").read_text(encoding="utf-8")
STYLE = (DOCS / "M4_Director_Style_Guide.md").read_text(encoding="utf-8")
SYSTEM = PROMPT + "\n\n" + STYLE
SCHEMA_VALIDATOR = Draft202012Validator(SCHEMA)
PATCH_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"asset_directions": SCHEMA["properties"]["asset_directions"]},
    "required": ["asset_directions"],
}
PATCH_VALIDATOR = Draft202012Validator(PATCH_SCHEMA)


# Production cinematic director writes each fact only once. Persisted plans
# retain the existing downstream shape, but the model cannot write membership
# or reference links independently of the authoritative anchor registry.
CINEMATIC_SCHEMA = copy.deepcopy(SCHEMA)
_cinematic_row = CINEMATIC_SCHEMA["properties"]["asset_directions"]["items"]
for field in ("continuity_ids", "references"):
    _cinematic_row["properties"].pop(field)
    _cinematic_row["required"].remove(field)
CINEMATIC_PATCH_SCHEMA = {
    **PATCH_SCHEMA,
    "properties": {"asset_directions": CINEMATIC_SCHEMA["properties"]["asset_directions"]},
}
CINEMATIC_VALIDATOR = Draft202012Validator(CINEMATIC_SCHEMA)
CINEMATIC_PATCH_VALIDATOR = Draft202012Validator(CINEMATIC_PATCH_SCHEMA)
CINEMATIC_PROMPT_VERSION = "tao-m6-cinematic-director-v4"
CINEMATIC_SYSTEM = (
    SYSTEM
    + """
Production cinematic contract: write continuity exclusively in episode_look.continuity_anchors.
Do NOT write asset-level continuity_ids or references; Python derives them from the registry.
Each factual person, location or object anchor must be intentionally shared in each listed asset's
approved shot context. Do not group unrelated analogy characters or settings,
even to preserve style.
A shared palette/composition is a style choice, not proof of recurring identity. Choose earliest
actual consuming asset as anchor; one explicit membership list for each anchor. The same person,
location or object must be relevant in each listed scene, not merely present in another.
Write every complete, text-free image prompt with subject/action, camera/framing, light, ambiance,
intentional visual variation and bridge into the next planned shot. You own all creative words;
Python may attach actual earlier still pixels with fixed role instructions, not additional creative
metadata. For manuscript shots choose unmarked aged pages, no visible or blurred glyphs.
Protect portrait crop and exact approved beat/shot meaning, not a repetitive pose.
"""
)


def cinematic_wire_plan(plan: dict) -> dict:
    """Serialize a valid persisted plan into the director-only schema (offline fixture helper)."""
    wire = copy.deepcopy(plan)
    for row in wire["asset_directions"]:
        row.pop("continuity_ids", None)
        row.pop("references", None)
    return wire


def derive_canonical_links(plan: dict, context: VisualContext) -> dict:
    """Populate only authoritative registry memberships and at most two earlier factual links."""
    derived = copy.deepcopy(plan)
    order = [a["asset_id"] for a in context.assets]
    anchors = derived["episode_look"]["continuity_anchors"]
    valid = []
    for anchor in anchors:
        members = anchor["applies_to_asset_ids"]
        if members and not set(members) - set(order) and anchor["anchor_asset_id"] in members:
            if anchor["kind"] in {"person", "location", "object"}:
                anchor["anchor_asset_id"] = min(members, key=order.index)
            valid.append(anchor)
    priority = {"person": 0, "location": 1, "object": 2}
    for row in derived["asset_directions"]:
        aid = row["asset_id"]
        row["continuity_ids"] = [
            a["continuity_id"] for a in valid if aid in a["applies_to_asset_ids"]
        ]
        refs = []
        candidates = [
            a
            for a in valid
            if a["kind"] in priority
            and aid in a["applies_to_asset_ids"]
            and a["anchor_asset_id"] != aid
        ]
        for anchor in sorted(candidates, key=lambda a: priority[a["kind"]]):
            ref = anchor["anchor_asset_id"]
            if any(r["asset_id"] == ref for r in refs):
                continue
            refs.append(
                {
                    "asset_id": ref,
                    "role": "identity" if anchor["kind"] == "person" else anchor["kind"],
                    "preserve": anchor["stable_traits"][:160],
                    "change": "Use the current creative prompt, not unrelated scene details.",
                }
            )
            if len(refs) == 2:
                break
        row["references"] = refs
    return derived


def _strict_schema(node: Any) -> Any:
    # Same unsupported-key stripping as strict_json_schema; local validation is authoritative.
    if isinstance(node, dict):
        return {
            k: _strict_schema(v)
            for k, v in node.items()
            if k
            not in {
                "$schema",
                "title",
                "description",
                "minLength",
                "maxLength",
                "minItems",
                "maxItems",
                "minimum",
                "maximum",
                "pattern",
            }
        }
    if isinstance(node, list):
        return [_strict_schema(v) for v in node]
    return node


def _shape_errors(v: Draft202012Validator, obj: Any) -> list[str]:
    return [f"{'/'.join(map(str, e.path))}: {e.message}" for e in v.iter_errors(obj)][:20]


def source_paths(asset: dict) -> list[str]:
    return [
        f"storyboard.assets[{asset['asset_id']}]",
        *[f"storyboard.shots[{i}]" for i in asset["shot_ids"]],
        *[f"script.story_beats[{i}]" for i in asset["beat_ids"]],
    ]


def allowed_evidence(context: VisualContext, asset: dict) -> set[str]:
    ids = set()
    for bid in asset["beat_ids"]:
        b = context.payload["beats"][bid]
        ids.update("M3:" + i for i in b.get("support_evidence_ids", []))
        for claim in b.get("claims", []):
            ids.update("M3:" + i for i in claim.get("support_evidence_ids", []))
    aliases = context.payload["research"]["evidence_aliases"]
    return ids | {aliases[i] for i in ids if i in aliases}


# No readable writing in generated assets. Unlike the M4 permissive warning, these
# explicit affirmative phrases are errors even if the prompt ends "no text".
_TEXT_CONFLICT = re.compile(
    r"\b(?:with|showing|displaying|containing|featuring|include|render|write|printed)\s+"
    r"(?:[\w-]+\s+){0,5}(?:sanskrit text|english overlay|legible text|readable text|"
    r"devanagari script|bilingual text|readable writing|written words|legible writing)\b",
    re.I,
)
_URL = re.compile(r"https?://|data:image/|file://", re.I)


def requests_generated_text(prompt: str) -> bool:
    # A phrase like "with no readable text" is not a request for lettering.
    for match in _TEXT_CONFLICT.finditer(prompt):
        if not re.search(r"\b(no|without|avoid|unmarked|blank)\b", match.group(), re.I):
            return True
    return False


def reconcile_style_labels(plan: dict, context: VisualContext) -> tuple[dict, list[dict]]:
    """Known palette/composition labels express appearance, not factual associations."""
    if _shape_errors(SCHEMA_VALIDATOR, plan):
        return plan, []
    changed = copy.deepcopy(plan)
    anchors = changed["episode_look"]["continuity_anchors"]
    if len({a["continuity_id"] for a in anchors}) != len(anchors):
        return plan, []
    by_id = {a["continuity_id"]: a for a in anchors}
    order = [a["asset_id"] for a in context.assets]
    corrections = []
    for row in changed["asset_directions"]:
        aid = row["asset_id"]
        if aid not in order:
            continue
        for label in row["continuity_ids"]:
            anchor = by_id.get(label)
            if (
                anchor is None
                or anchor["kind"] not in {"palette", "composition"}
                or aid in anchor["applies_to_asset_ids"]
                or set(anchor["applies_to_asset_ids"]) - set(order)
                or anchor["anchor_asset_id"] not in anchor["applies_to_asset_ids"]
            ):
                continue
            anchor["applies_to_asset_ids"].append(aid)
            anchor["applies_to_asset_ids"].sort(key=order.index)
            corrections.append({"asset_id": aid, "continuity_id": label, "kind": anchor["kind"]})
    return changed, corrections


def validate_direction(
    plan: dict, context: VisualContext, *, allow_missing: bool = False
) -> tuple[list[str], list[str]]:
    errors = _shape_errors(SCHEMA_VALIDATOR, plan)
    if errors:
        return errors, []
    if (plan["episode_id"], plan["revision"]) != (context.episode_id, context.revision):
        errors.append("Episode/revision differs from source")
    assets = {row["asset_id"]: row for row in context.assets}
    expected = list(assets)
    rows = plan["asset_directions"]
    actual = [r["asset_id"] for r in rows]
    missing = [i for i in expected if i not in actual]
    if len(actual) != len(set(actual)) or set(actual) - set(expected):
        errors.append("Duplicate or unknown asset IDs")
    if actual != [a for a in expected if a in actual]:
        errors.append("Asset IDs not in canonical order")
    if missing and not allow_missing:
        errors.append("Missing asset IDs: " + ", ".join(missing))
    anchors = plan["episode_look"]["continuity_anchors"]
    anchor_map = {a["continuity_id"]: a for a in anchors}
    if len(anchor_map) != len(anchors):
        errors.append("Duplicate continuity IDs")
    for anchor in anchors:
        aid = anchor["anchor_asset_id"]
        applies = anchor["applies_to_asset_ids"]
        if aid not in assets or aid not in applies or set(applies) - set(assets):
            errors.append("Continuity anchor references unknown asset")
        if len(applies) != len(set(applies)):
            errors.append("Duplicate continuity asset mapping")
    for row in rows:
        aid = row["asset_id"]
        if aid not in assets:
            continue
        a = assets[aid]
        if row["shot_ids"] != a["shot_ids"] or row["beat_ids"] != a["beat_ids"]:
            errors.append(f"{aid}: shot/beat IDs differ from source")
        if set(row["evidence_ids"]) - allowed_evidence(context, a):
            errors.append(f"{aid}: unsupported evidence IDs")
        if set(row["source_field_paths"]) - set(source_paths(a)):
            errors.append(f"{aid}: unknown source field path")
        if f"storyboard.assets[{aid}]" not in row["source_field_paths"]:
            errors.append(f"{aid}: missing original asset source path")
        c = row["composition"]
        r = c["subject_safe_rect"]
        for rect in [r, *c["blank_regions"]]:
            if (
                rect["width"] <= 0
                or rect["height"] <= 0
                or rect["x"] + rect["width"] > 1.000001
                or rect["y"] + rect["height"] > 1.000001
            ):
                errors.append(f"{aid}: invalid composition rectangle")
        if not (
            r["x"] <= c["focal_x"] <= r["x"] + r["width"]
            and r["y"] <= c["focal_y"] <= r["y"] + r["height"]
        ):
            errors.append(f"{aid}: focal point outside safe rectangle")
        refs = [ref["asset_id"] for ref in row["references"]]
        if len(refs) != len(set(refs)) or any(
            ref not in assets or expected.index(ref) >= expected.index(aid) for ref in refs
        ):
            errors.append(f"{aid}: reference must be a unique earlier asset")
        for label in row["continuity_ids"]:
            if label not in anchor_map or aid not in anchor_map[label]["applies_to_asset_ids"]:
                errors.append(f"{aid}: invalid continuity label")
        if _URL.search(row["image_prompt"]) or requests_generated_text(row["image_prompt"]):
            errors.append(f"{aid}: image prompt contains external URL or generated text request")
    return errors, missing


def _baseline_prompt(original: str) -> tuple[str, bool]:
    # Remove affirmative manuscript-writing clause, keeping all other visual intent.
    updated = re.sub(
        r"\s+with\s+(?:Sanskrit|English|Devanagari|bilingual|legible|readable)\b[^,;.]*",
        " with unmarked paper",
        original,
        flags=re.I,
    )
    if requests_generated_text(updated):
        raise VisualFailed("Direct prompt asks for generated writing; use LLM direction")
    return updated, updated != original


def baseline_direction(context: VisualContext) -> dict:
    """Direct M4 comparison / scripted fixture; not a claim of creative LLM direction."""
    p = context.payload
    treatment = p["treatment"]
    rows = []
    for a in p["assets"]:
        prompt, changed = _baseline_prompt(a["image_prompt"])
        shots = [s for s in p["ordered_shots"] if s["shot_id"] in a["shot_ids"]]
        rows.append(
            {
                "asset_id": a["asset_id"],
                "shot_ids": a["shot_ids"],
                "beat_ids": a["beat_ids"],
                "evidence_ids": sorted(allowed_evidence(context, a)),
                "source_field_paths": source_paths(a),
                "purpose": a["continuity_note"],
                "subject_action": prompt,
                "setting": prompt,
                "medium": "Original cinematic illustration",
                "palette": treatment["palette"],
                "lighting": treatment["lighting"],
                "depth_texture": "Quiet depth, tactile detail",
                "composition": {
                    "framing": "; ".join(s["framing"] for s in shots),
                    "viewpoint": "Natural perspective",
                    "focal_x": 0.5,
                    "focal_y": 0.45,
                    "subject_safe_rect": {"x": 0.1, "y": 0.1, "width": 0.8, "height": 0.7},
                    "blank_regions": [],
                    "motion_margin": "Protect subject in crop.",
                },
                "continuity_ids": [],
                "references": [],
                "image_prompt": f"{prompt}. {treatment['palette']}. {shots[0]['framing']}. "
                f"{p['profile']['aspect_ratio']} composition, generous crop margins. "
                "No readable writing, text, logos or watermarks.",
                "generation_preset": "standard",
                "rationale": (
                    "Text-free reconciliation of original manuscript prompt."
                    if changed
                    else "Direct M4 prompt comparison; no new creative choices."
                ),
                "risk_flags": ["Manual visual review required"],
            }
        )
        # Long source prompts are valid; cap only fields that mirror prompt.
        rows[-1]["subject_action"] = prompt[:600]
        rows[-1]["setting"] = prompt[:500]
        rows[-1]["composition"]["framing"] = rows[-1]["composition"]["framing"][:400]
    return {
        "schema_version": "1",
        "episode_id": context.episode_id,
        "revision": context.revision,
        "episode_look": {
            "visual_medium": "Original cinematic illustration",
            "palette": treatment["palette"],
            "lighting_progression": treatment["lighting"],
            "composition_language": treatment["continuity"][:500],
            "motifs": [],
            "continuity_anchors": [],
            "creative_note": treatment["concept"][:800],
        },
        "asset_directions": rows,
    }


@dataclass
class DirectionResult:
    plan: dict | None
    attempts: list[dict]
    usage: Usage
    mode: str
    canonical_anchors: bool = False
    style_suffix: str = ""

    @property
    def report(self) -> dict:
        return {
            "mode": self.mode,
            "prompt_version": CINEMATIC_PROMPT_VERSION
            if self.canonical_anchors
            else PROMPT_VERSION,
            "prompt_sha256": sha256(
                (
                    (CINEMATIC_SYSTEM if self.canonical_anchors else SYSTEM) + self.style_suffix
                ).encode()
            ),
            "schema_sha256": sha256(
                canonical_bytes(CINEMATIC_SCHEMA if self.canonical_anchors else SCHEMA)
            ),
            "usage": vars(self.usage),
            "attempts": len(self.attempts),
            "status": "ready" if self.plan is not None else "failed",
        }


def narration_alignment(context: VisualContext, shot_ids: list[str]) -> list[dict]:
    """Pin each image's exact consuming narration and approved emotional intent."""
    directions = (context.payload.get("optional_audio") or {}).get("directions", [])
    return [
        {
            "shot_id": shot["shot_id"],
            "beat_id": shot["beat_id"],
            "narration_text_exact": shot.get("narration_text_exact", ""),
            "visual_intent": context.payload["beats"][shot["beat_id"]].get("visual_intent"),
            "shot_audio_intent": shot.get("audio_intent"),
            "m5_performance_intents": [
                {key: span.get(key) for key in ("span_id", "intent", "style", "reason")}
                for span in directions
                if span.get("shot_id") == shot["shot_id"]
            ],
        }
        for shot in context.shots
        if shot["shot_id"] in shot_ids
    ]


def _messages(context: VisualContext) -> list[Message]:
    selected_style(context)  # validate profile before sending any model request
    payload = {
        **context.payload,
        "asset_constraints": [
            {
                "asset_id": a["asset_id"],
                "allowed_source_field_paths": source_paths(a),
                "narration_alignment": narration_alignment(context, a["shot_ids"]),
                "allowed_evidence_ids": sorted(allowed_evidence(context, a)),
            }
            for a in context.assets
        ],
    }
    return [
        {"role": "system", "content": SYSTEM + style_instruction(context)},
        {"role": "user", "content": canonical_bytes(payload).decode()},
    ]


async def direct_visuals(
    context: VisualContext,
    llm: LanguageModel | None,
    *,
    mode: str,
    canonical_anchors: bool = False,
) -> DirectionResult:
    if mode == "deterministic":
        if selected_style(context)["mode"] != "0":
            raise VisualFailed("Selected visual style requires LLM direction")
        plan = baseline_direction(context)
        errors, _ = validate_direction(plan, context)
        return DirectionResult(None if errors else plan, [{"errors": errors}], Usage(), mode)
    if llm is None or mode != "llm":
        raise VisualFailed("LLM mode requires a configured director")
    messages = _messages(context)
    if canonical_anchors:
        messages[0] = {"role": "system", "content": CINEMATIC_SYSTEM + style_instruction(context)}
    attempts: list[dict] = []
    usage = Usage()
    previous = None
    missing: list[str] = []
    max_attempts = 3 if canonical_anchors else 2
    for idx in range(max_attempts):
        targeted = idx > 0 and previous is not None and bool(missing)
        schema = (
            (CINEMATIC_PATCH_SCHEMA if targeted else CINEMATIC_SCHEMA)
            if canonical_anchors
            else (PATCH_SCHEMA if targeted else SCHEMA)
        )
        try:
            response = await llm.complete(
                messages,
                response_schema=(
                    "visual_patch" if targeted else "visual_direction",
                    _strict_schema(schema),
                ),
                max_output_tokens=9000,
            )
            usage.add(response.usage)
            raw = json.loads(response.content or "")
            if targeted:
                errs = _shape_errors(
                    CINEMATIC_PATCH_VALIDATOR if canonical_anchors else PATCH_VALIDATOR, raw
                )
                if not errs and [r["asset_id"] for r in raw["asset_directions"]] != missing:
                    errs.append("Repair must return exactly requested IDs in order")
                if errs:
                    attempts.append(
                        {"attempt": idx + 1, "mode": "targeted", "response": raw, "errors": errs}
                    )
                    if canonical_anchors and idx + 1 < max_attempts:
                        messages += [
                            {"role": "assistant", "content": response.content or ""},
                            {
                                "role": "user",
                                "content": "Correct only requested rows: " + "; ".join(errs),
                            },
                        ]
                        continue
                    break
                combined = {r["asset_id"]: r for r in previous["asset_directions"]}
                combined.update({r["asset_id"]: r for r in raw["asset_directions"]})
                plan = {
                    **previous,
                    "asset_directions": [combined[a["asset_id"]] for a in context.assets],
                }
            else:
                plan = raw
            if canonical_anchors:
                if not targeted:
                    wire_errors = _shape_errors(CINEMATIC_VALIDATOR, raw)
                    if wire_errors:
                        attempts.append(
                            {
                                "attempt": idx + 1,
                                "mode": "full",
                                "response": raw,
                                "errors": wire_errors,
                            }
                        )
                        previous = None
                        messages += [
                            {"role": "assistant", "content": response.content or ""},
                            {
                                "role": "user",
                                "content": "Correct wire schema: " + "; ".join(wire_errors),
                            },
                        ]
                        continue
                plan = derive_canonical_links(plan, context)
                style_corrections = []
            else:
                plan, style_corrections = reconcile_style_labels(plan, context)
            errors, missing = validate_direction(
                plan, context, allow_missing=idx + 1 < max_attempts
            )
            # Reserved compiler header is not creative model output; never strip
            # model-originated wording by mistaking it for an existing machine suffix.
            if isinstance(raw, dict):
                for row in raw.get("asset_directions", []):
                    if (
                        canonical_anchors
                        and isinstance(row, dict)
                        and len(str(row.get("image_prompt", ""))) > 2400
                    ):
                        errors.append(
                            f"{row.get('asset_id')}: creative prompt exceeds 2400 characters"
                        )
                    if (
                        isinstance(row, dict)
                        and "reference conditioning:" in str(row.get("image_prompt", "")).lower()
                    ):
                        errors.append(
                            f"{row.get('asset_id')}: creative prompt uses reserved compiler header"
                        )
            attempts.append(
                {
                    "attempt": idx + 1,
                    "mode": "targeted" if targeted else "full",
                    "response": raw,
                    "errors": errors,
                    "missing_ids": missing,
                    "style_label_reconciliations": style_corrections,
                }
            )
            if not errors and not missing:
                return DirectionResult(
                    plan, attempts, usage, mode, canonical_anchors, style_instruction(context)
                )
            if idx + 1 < max_attempts:
                # A valid global plan with local row errors can be corrected without
                # disturbing successful rows. Global errors still need full correction.
                invalid = {e.split(":", 1)[0] for e in errors}
                asset_ids = {a["asset_id"] for a in context.assets}
                if errors and invalid <= asset_ids:
                    missing = [
                        a["asset_id"]
                        for a in context.assets
                        if a["asset_id"] in invalid or a["asset_id"] in missing
                    ]
                    previous = {
                        **plan,
                        "asset_directions": [
                            r for r in plan["asset_directions"] if r["asset_id"] not in missing
                        ],
                    }
                else:
                    previous = plan if not errors and missing else None
                messages += [
                    {"role": "assistant", "content": response.content or ""},
                    {
                        "role": "user",
                        "content": (
                            "Only return asset_directions for these missing IDs: "
                            + ", ".join(missing)
                            + ". Correct these specific errors: "
                            + "; ".join(errors)
                            + ". If manuscript lettering is requested, use unmarked aged pages, "
                            "no glyphs or suggested script. "
                            "Keep prior global/asset decisions unchanged; "
                            "the full episode context remains available."
                            if previous is not None
                            else "Return the complete corrected JSON. Errors: " + "; ".join(errors)
                        ),
                    },
                ]
        except (ValueError, TypeError, KeyError) as exc:
            attempts.append(
                {
                    "attempt": idx + 1,
                    "mode": "targeted" if targeted else "full",
                    "errors": [f"Invalid JSON structure: {type(exc).__name__}"],
                }
            )
            previous = None
            messages.append(
                {"role": "user", "content": "Return valid complete JSON matching schema."}
            )
        except Exception as exc:  # noqa: BLE001
            # Transport outcome can be billed. Do not retry an uncertain call.
            attempts.append(
                {
                    "attempt": idx + 1,
                    "errors": [f"LLM call failed: {type(exc).__name__}"],
                    **safe_llm_diagnostic(exc, llm),
                }
            )
            break
    return DirectionResult(
        None, attempts, usage, mode, canonical_anchors, style_instruction(context)
    )


async def repair_visual_asset(
    context: VisualContext,
    plan: dict,
    asset_id: str,
    review: dict,
    llm: LanguageModel,
) -> tuple[dict | None, dict, Usage]:
    """One targeted visual quality repair; full global context and other records retained."""
    messages = _messages(context) + [
        {"role": "assistant", "content": canonical_bytes(plan).decode()},
        {
            "role": "user",
            "content": (
                f"Repair only {asset_id} using this actual image review. Preserve episode look "
                "and all other directions. Return one asset_directions record only. "
                + canonical_bytes(review).decode()
            ),
        },
    ]
    try:
        response = await llm.complete(
            messages,
            response_schema=("visual_quality_patch", _strict_schema(PATCH_SCHEMA)),
            max_output_tokens=3000,
        )
    except Exception as exc:  # noqa: BLE001
        return None, {"errors": [f"Repair request failed: {type(exc).__name__}"]}, Usage()
    try:
        raw = json.loads(response.content or "")
        errors = _shape_errors(PATCH_VALIDATOR, raw)
        if not errors and [r["asset_id"] for r in raw["asset_directions"]] != [asset_id]:
            errors.append("Repair targeted wrong asset")
        if (
            not errors
            and "reference conditioning:" in raw["asset_directions"][0]["image_prompt"].lower()
        ):
            errors.append("Creative prompt uses reserved compiler header")
        if not errors:
            merged = {
                **plan,
                "asset_directions": [
                    raw["asset_directions"][0] if r["asset_id"] == asset_id else r
                    for r in plan["asset_directions"]
                ],
            }
            errors, missing = validate_direction(merged, context)
            if not errors and not missing:
                return merged, {"response": raw, "errors": []}, response.usage
        return None, {"errors": errors, "response": raw}, response.usage
    except (ValueError, KeyError, TypeError):
        return None, {"errors": ["Malformed quality-repair result"]}, response.usage
