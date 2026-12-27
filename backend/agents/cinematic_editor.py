"""One episode-wide cinematographer. Only declarative picture choices may change."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from backend.agents.cinematic_context import build_editor_context
from backend.agents.video_context import Snapshot
from backend.providers.azure_llm import (
    JSON_OBJECT_RESPONSE,
    LanguageModel,
    LlmError,
    ScriptedLanguageModel,
    safe_llm_diagnostic,
    strict_json_schema,
)

PROMPT = Path(__file__).resolve().parents[2] / "docs/Tao_M7/02_CINEMATIC_EDITOR.md"
Mode = Literal["template", "creative"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Keyframe(Strict):
    at: float = Field(ge=0, le=1)
    scale: float = Field(ge=1, le=1.30)
    x: float = Field(ge=-0.15, le=0.15)
    y: float = Field(ge=-0.15, le=0.15)
    ease: Literal["linear", "smooth", "in", "out"]

    @model_validator(mode="after")
    def no_edges(self):
        if max(abs(self.x), abs(self.y)) > (self.scale - 1) / 2 + 1e-8:
            raise ValueError("Pan exceeds available zoom; would expose image edge")
        return self


class Camera(Strict):
    keyframes: list[Keyframe] = Field(min_length=2, max_length=5)

    @model_validator(mode="after")
    def ordered(self):
        keys = self.keyframes
        if (
            keys[0].at != 0
            or keys[-1].at != 1
            or any(a.at >= b.at for a, b in zip(keys, keys[1:], strict=False))
        ):
            raise ValueError("Camera requires strictly increasing positions from 0 to 1")
        return self


class Transition(Strict):
    kind: Literal["cut", "dissolve", "dip", "wipe"]
    frames: int = Field(ge=0, le=30)


class Atmosphere(Strict):
    kind: Literal["vignette", "haze", "light", "grain", "glow", "dust", "gradient"]
    color: Literal["warm", "cool", "neutral"]
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    size: float = Field(ge=0.1, le=1)
    opacity: float = Field(ge=0, le=0.25)
    from_: float = Field(alias="from", ge=0, le=1)
    to: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def ordered(self):
        if self.from_ >= self.to:
            raise ValueError("Atmosphere requires a positive time interval")
        return self


class ShotDirection(Strict):
    cue_id: str
    camera: Camera
    transition: Transition
    atmosphere: list[Atmosphere] = Field(max_length=3)
    caption: Literal["classic", "minimal", "cinematic"]
    verse: Literal["classic", "parchment", "midnight"]
    intention: str = Field(min_length=1, max_length=400)


class FilmDirection(Strict):
    creative_arc: str = Field(min_length=1, max_length=1000)
    cues: list[ShotDirection] = Field(min_length=1, max_length=70)


def _safe_error(exc: ValidationError) -> str:
    # Never echo arbitrary returned text/keys/objects into another prompt.
    return "; ".join(
        f"{'.'.join(re.sub(r'[^a-zA-Z0-9_]', '?', str(x))[:50] for x in e['loc'])}: {e['type']}"
        for e in exc.errors(include_url=False, include_input=False, include_context=False)[:8]
    )


def validate_row(
    row: ShotDirection, cue: dict, previous: dict | None, geometry: dict, mode: Mode
) -> None:
    if mode == "template" and (len(row.camera.keyframes) != 2 or len(row.atmosphere) > 1):
        raise ValueError("Template uses exactly two camera keys and at most one atmosphere")
    tr = row.transition
    if tr.kind == "cut" and tr.frames != 0:
        raise ValueError("Cut must use zero frames")
    if tr.kind != "cut" and (
        tr.frames < 2 or tr.frames > min(30, (cue["end_frame"] - cue["start_frame"]) // 3)
    ):
        raise ValueError("Transition exceeds allowed picture-only duration")
    if tr.kind != "cut" and (not cue["media"] or not previous or not previous["media"]):
        raise ValueError("Verse/first cue requires cut; no overlapping sacred text")
    if cue["verse_group"] is not None:
        if row.atmosphere or any(
            k.scale != 1 or k.x != 0 or k.y != 0 for k in row.camera.keyframes
        ):
            raise ValueError("Verse uses static camera and no atmosphere")
    if sum(a.opacity for a in row.atmosphere) > 0.4:
        raise ValueError("Combined atmosphere intensity must not obscure source image")
    g = geometry.get(cue.get("asset_id"))
    if g and g.get("confidence") in {"high", "medium"}:
        r = g["subject_rect"]
        for key in row.camera.keyframes:
            left = (r["x"] - 0.5) * key.scale + 0.5 + key.x
            right = (r["x"] + r["width"] - 0.5) * key.scale + 0.5 + key.x
            top = (r["y"] - 0.5) * key.scale + 0.5 + key.y
            bottom = (r["y"] + r["height"] - 0.5) * key.scale + 0.5 + key.y
            if min(left, top) < -0.001 or max(right, bottom) > 1.001:
                raise ValueError("Camera would crop M6 known subject rectangle")
    elif any(k.scale > 1.15 or abs(k.x) > 0.035 or abs(k.y) > 0.035 for k in row.camera.keyframes):
        raise ValueError("Unconfirmed subject geometry: use modest zoom <=1.15, pan <=0.035")


def validate_directions(
    data: object,
    plan: dict,
    geometry: dict,
    mode: Mode,
    expected: set[str],
    accepted: dict[str, ShotDirection],
) -> tuple[dict[str, ShotDirection], dict[str, str], str | None]:
    """Retain only independently validated rows; repair exact bad/missing IDs."""
    if not isinstance(data, dict) or set(data) != {"creative_arc", "cues"}:
        return {}, {i: "Expected creative_arc and cues fields only" for i in expected}, None
    arc = data["creative_arc"]
    arc = arc if isinstance(arc, str) and 1 <= len(arc) <= 1000 else None
    rows = data["cues"]
    if not isinstance(rows, list) or len(rows) > 70:
        return {}, {i: "Invalid cue list" for i in expected}, arc
    order = {
        c["cue_id"]: (c, plan["cues"][i - 1] if i else None) for i, c in enumerate(plan["cues"])
    }
    result: dict[str, ShotDirection] = {}
    errors = {i: "Missing expected cue" for i in expected}
    seen: set[str] = set()
    for raw in rows:
        if not isinstance(raw, dict) or not isinstance(raw.get("cue_id"), str):
            continue
        cid = raw["cue_id"]
        if cid not in expected:
            # Repair responses cannot rewrite previously accepted directions.
            continue
        if cid in seen:
            result.pop(cid, None)
            errors[cid] = "Duplicate cue ID"
            continue
        seen.add(cid)
        try:
            row = ShotDirection.model_validate(raw)
            cue, previous = order[cid]
            validate_row(row, cue, previous, geometry, mode)
            result[cid] = row
            errors.pop(cid, None)
        except ValidationError as exc:
            errors[cid] = _safe_error(exc)
        except ValueError as exc:
            errors[cid] = str(exc)
    # Verse group typography is fixed through adjacent cards, including repaired rows.
    verse_kinds = {}
    for cue in plan["cues"]:
        cid, group = cue["cue_id"], cue["verse_group"]
        row = accepted.get(cid) or result.get(cid)
        if group is None or row is None:
            continue
        if group in verse_kinds and verse_kinds[group] != row.verse:
            if cid in result:
                del result[cid]
                errors[cid] = "Use identical typography across all cues in same verse group"
            else:
                for key in list(result):
                    if order[key][0]["verse_group"] == group:
                        del result[key]
                        errors[key] = "Match accepted verse group typography"
        else:
            verse_kinds[group] = row.verse
    if arc is None:
        # Invalid film-level intention does not make a technically safe picture row unsafe,
        # but forces the overall plan to be reported as partial.
        errors["creative_arc"] = "Provide film-wide creative_arc (1-1000 characters)"
    return result, errors, arc


def _write(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


async def direct_episode(
    llm: LanguageModel, m6: Snapshot, plan: dict, out: Path, mode: Mode
) -> dict:
    context, images = build_editor_context(m6, plan, out)
    # Retain original validated plan and response provenance in review output.
    _write(out / "editor_context.json", context)
    all_ids = {c["cue_id"] for c in plan["cues"]}
    accepted: dict[str, ShotDirection] = {}
    errors: dict[str, str] = {i: "Awaiting direction" for i in all_ids}
    arc: str | None = None
    attempts = []
    schema = ("cinematic_editor", strict_json_schema(FilmDirection))
    system = PROMPT.read_text(encoding="utf-8")
    initial = {"mode": mode, "context": context}
    for attempt in range(2):
        expected = all_ids - set(accepted)
        request = (
            initial
            if not attempt
            else {
                **initial,
                "repair": {
                    "expected_cue_ids": sorted(expected),
                    "validation_errors": errors,
                    "accepted_directions": [r.model_dump(by_alias=True) for r in accepted.values()],
                    "instruction": (
                        "Return only missing/invalid cue rows, not accepted rows. "
                        "Match accepted verse styles."
                    ),
                },
            }
        )
        message = [
            {
                "type": "text",
                "text": json.dumps(request, ensure_ascii=False, separators=(",", ":")),
            },
            *images,
        ]
        try:
            response = await llm.complete(
                [{"role": "system", "content": system}, {"role": "user", "content": message}],
                response_schema=schema,
                max_output_tokens=12000,
            )
            data = json.loads(response.content or "")
            valid, errors, new_arc = validate_directions(
                data, plan, context["geometry"], mode, expected, accepted
            )
            accepted.update(valid)
            arc = new_arc or arc
            attempts.append(
                {
                    "attempt": attempt + 1,
                    "accepted": sorted(valid),
                    "errors": errors,
                    "usage": vars(response.usage),
                }
            )
            if not errors and len(accepted) == len(all_ids):
                break
        except LlmError as exc:
            attempts.append({"attempt": attempt + 1, "error": safe_llm_diagnostic(exc, llm)})
            # Known schema rejection is corrected with JSON mode and identical validation.
            # No retry on content filtering, ambiguous billing, network or other failures.
            if attempt == 0 and exc.category == "schema_rejection":
                schema = JSON_OBJECT_RESPONSE
                errors = {
                    i: "Return exact JSON payload matching schema from instructions"
                    for i in expected
                }
                continue
            break
        except json.JSONDecodeError:
            errors = {i: "Malformed JSON response, return only valid JSON" for i in expected}
            attempts.append({"attempt": attempt + 1, "errors": errors})
    compiled = copy.deepcopy(plan)
    source = "scripted" if isinstance(llm, ScriptedLanguageModel) else "llm"
    compiled["editor"] = (
        source if len(accepted) == len(all_ids) and arc else source + "_partial_fallback"
    )
    compiled["motion_mode"] = mode
    # If any verse cue was not successfully directed, the entire verse group uses
    # the baseline styling, not a mid-verse aesthetic jump.
    incomplete_groups = {
        c["verse_group"]
        for c in plan["cues"]
        if c["verse_group"] is not None and c["cue_id"] not in accepted
    }
    for cue in compiled["cues"]:
        row = accepted.get(cue["cue_id"])
        if row is not None and cue["verse_group"] not in incomplete_groups:
            chosen = row.model_dump(by_alias=True)
            del chosen["cue_id"]
            cue["cinematic"] = chosen
    missing = [c["cue_id"] for c in compiled["cues"] if "cinematic" not in c]
    if missing or not arc:
        compiled["editor"] = source + "_partial_fallback"
        compiled["publication_blocked"] = True
        compiled["quality_warnings"].append(
            {"reason": "M7_editor_partial_fallback", "cues": missing}
        )
    summary = {
        "schema_version": "m7-editor-v1",
        "editor": compiled["editor"],
        "mode": mode,
        "creative_arc": arc,
        "attempts": attempts,
        "fallback_cues": missing,
        "accepted_cues": sorted(accepted),
    }
    _write(out / "editor_report.json", summary)
    _write(
        out / "motion_plan.json",
        {
            **summary,
            "cues": [
                {
                    "cue_id": c["cue_id"],
                    "cinematic": c.get("cinematic"),
                    "baseline_camera": c["camera"],
                    "baseline_transition": c["transition"],
                }
                for c in compiled["cues"]
            ],
        },
    )
    _write(out / "render_plan.json", compiled)
    return compiled
