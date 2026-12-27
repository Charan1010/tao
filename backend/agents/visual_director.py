"""M6 creative direction: complete-episode context, strict asset coverage and targeted repair."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator

from backend.agents.visual_context import DOCS, VisualContext, VisualFailed, canonical_bytes, sha256
from backend.providers.azure_llm import LanguageModel, Message, Usage, safe_llm_diagnostic

PROMPT_VERSION = "tao-m6-visual-director-v4"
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

    @property
    def report(self) -> dict:
        return {
            "mode": self.mode,
            "prompt_version": PROMPT_VERSION,
            "prompt_sha256": sha256(SYSTEM.encode()),
            "schema_sha256": sha256(canonical_bytes(SCHEMA)),
            "usage": vars(self.usage),
            "attempts": len(self.attempts),
            "status": "ready" if self.plan is not None else "failed",
        }


def _messages(context: VisualContext) -> list[Message]:
    payload = {
        **context.payload,
        "asset_constraints": [
            {
                "asset_id": a["asset_id"],
                "allowed_source_field_paths": source_paths(a),
                "allowed_evidence_ids": sorted(allowed_evidence(context, a)),
            }
            for a in context.assets
        ],
    }
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": canonical_bytes(payload).decode()},
    ]


async def direct_visuals(
    context: VisualContext, llm: LanguageModel | None, *, mode: str
) -> DirectionResult:
    if mode == "deterministic":
        plan = baseline_direction(context)
        errors, _ = validate_direction(plan, context)
        return DirectionResult(None if errors else plan, [{"errors": errors}], Usage(), mode)
    if llm is None or mode != "llm":
        raise VisualFailed("LLM mode requires a configured director")
    messages = _messages(context)
    attempts: list[dict] = []
    usage = Usage()
    previous = None
    missing: list[str] = []
    for idx in range(2):
        targeted = idx == 1 and previous is not None and bool(missing)
        schema = PATCH_SCHEMA if targeted else SCHEMA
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
                errs = _shape_errors(PATCH_VALIDATOR, raw)
                if not errs and [r["asset_id"] for r in raw["asset_directions"]] != missing:
                    errs.append("Repair must return exactly requested IDs in order")
                if errs:
                    attempts.append(
                        {"attempt": idx + 1, "mode": "targeted", "response": raw, "errors": errs}
                    )
                    break
                combined = {r["asset_id"]: r for r in previous["asset_directions"]}
                combined.update({r["asset_id"]: r for r in raw["asset_directions"]})
                plan = {
                    **previous,
                    "asset_directions": [combined[a["asset_id"]] for a in context.assets],
                }
            else:
                plan = raw
            plan, style_corrections = reconcile_style_labels(plan, context)
            errors, missing = validate_direction(plan, context, allow_missing=idx == 0)
            # Reserved compiler header is not creative model output; never strip
            # model-originated wording by mistaking it for an existing machine suffix.
            if isinstance(raw, dict):
                for row in raw.get("asset_directions", []):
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
                return DirectionResult(plan, attempts, usage, mode)
            if idx == 0:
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
    return DirectionResult(None, attempts, usage, mode)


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
