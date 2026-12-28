"""Dragon HD Omni-specific direction and SSML; no legacy Neural controls."""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from backend.agents.audio import (
    MSTTS_NS,
    SSML_NS,
    XML_NS,
    AudioContext,
    AudioDirection,
    AudioFailed,
    _segment_separators,
)
from backend.agents.audio_director import (
    AudioDirectorFailed,
    LlmDirectionResult,
    _build_structured_payload,
    _model_name,
    _provider_name,
    _research_payload,
)
from backend.providers.azure_llm import LanguageModel, LlmError, Usage, strict_json_schema

OMNI_MODEL = "dragon_omni"
OMNI_DEFAULT = "en-us-ava:DragonHDOmniLatestNeural"
OMNI_FREEFORM_VOICES = (OMNI_DEFAULT, "en-US-Andrew:DragonHDOmniLatestNeural")
# Exact Indian female names from Microsoft's published Omni-specific JSON catalog.
# Catalog listing is not proof of availability in the user's resource/region.
OMNI_INDIAN_VOICES = (
    "en-in-neerja:DragonHDOmniLatestNeural",
    "en-in-ananya:DragonHDOmniLatestNeural",
    "en-in-aarti:DragonHDOmniLatestNeural",
    "en-in-aashi:DragonHDOmniLatestNeural",
    "en-in-kavya:DragonHDOmniLatestNeural",
)
OMNI_VOICES = (*OMNI_FREEFORM_VOICES, *OMNI_INDIAN_VOICES)


# One source of truth: provider JSON enum, local validation and capability registry.
class IndianOmniStyle(StrEnum):
    CALM = "calm"
    REFLECTIVE = "reflective"
    CURIOUS = "curious"
    SERIOUS = "serious"
    REASSURING = "reassuring"
    ENCOURAGING = "encouraging"
    SYMPATHETIC = "sympathetic"
    CONCERNED = "concerned"
    QUIET = "quiet"
    SLOW = "slow"
    CONFIDENT = "confident"
    OPTIMISTIC = "optimistic"


OMNI_PRESET_STYLES = tuple(style.value for style in IndianOmniStyle)
CLASSIC_MODEL = "classic"
PROMPT_VERSION = "tao-m5-dragon-omni-v1"
PROMPT_PATH = (
    Path(__file__).resolve().parents[2] / "docs/Tao_M5/10_Dragon_Omni_Voice_Director_Prompt.md"
)
FREEFORM_ACTOR_PROMPT_PATH = (
    Path(__file__).resolve().parents[2] / "docs/Tao_M5/11_Omni_Freeform_Voice_Actor_Prompt.md"
)


def resolve_voice(model: str, voice: str | None) -> str:
    raw = (voice or "").strip()
    if model == CLASSIC_MODEL:
        if "dragonhd" in raw.lower():
            raise ValueError("Dragon HD voice requires explicit supported model selection")
        return raw or "en-IN-NeerjaNeural"
    if model != OMNI_MODEL:
        raise ValueError(f"Unknown speech model: {model}")
    if not raw:
        return OMNI_DEFAULT
    for allowed in OMNI_VOICES:
        if raw.casefold() == allowed.casefold():
            return allowed
    raise ValueError(f"Unsupported Omni voice {raw!r}; choose one of {OMNI_VOICES}")


class OmniShotControls(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    shot_id: str
    temperature: float = Field(ge=0.3, le=1.0)
    top_p: float = Field(ge=0.3, le=1.0)
    top_k: int = Field(ge=1, le=50)
    cfg_scale: float = Field(ge=1.0, le=2.0)


class OmniSpanDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    span_id: str
    style_description: str = Field(min_length=3, max_length=280)
    reason: str = Field(min_length=8, max_length=500)


class OmniDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shots: list[OmniShotControls]
    spans: list[OmniSpanDraft]


class IndianOmniSpanDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    span_id: str
    style: IndianOmniStyle
    reason: str = Field(min_length=8, max_length=500)


class IndianOmniDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shots: list[OmniShotControls]
    spans: list[IndianOmniSpanDraft]


def _fixed_object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def fixed_omni_schema(
    shot_ids: list[str],
    span_ids: list[str],
    *,
    freeform: bool,
) -> dict[str, Any]:
    """Require every Python-owned ID at decoding time, without repeating shared fields.

    Azure strict structured outputs allow up to 100 object properties and $defs.
    Do not expand repeated property schemas or use unsupported array length constraints.
    """
    if len(set(shot_ids)) != len(shot_ids) or len(set(span_ids)) != len(span_ids):
        raise ValueError("Duplicate immutable source IDs")
    shot = strict_json_schema(OmniShotControls)["properties"]
    shot.pop("shot_id")
    span = strict_json_schema(OmniSpanDraft if freeform else IndianOmniSpanDraft)["properties"]
    span.pop("span_id")
    if 2 + len(shot_ids) + len(span_ids) + len(shot) + len(span) > 100:
        raise ValueError(
            "Omni direction exceeds Azure strict schema property limit; reduce span detail"
        )
    schema = _fixed_object(
        {
            "shots": _fixed_object({key: {"$ref": "#/$defs/shot"} for key in shot_ids}),
            "spans": _fixed_object({key: {"$ref": "#/$defs/span"} for key in span_ids}),
        }
    )
    schema["$defs"] = {"shot": _fixed_object(shot), "span": _fixed_object(span)}
    return schema


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _decode_fixed_draft(
    raw: str,
    shot_ids: list[str],
    span_ids: list[str],
    *,
    freeform: bool,
) -> OmniDraft | IndianOmniDraft:
    payload = json.loads(raw, object_pairs_hook=_unique_json_object)
    if not isinstance(payload, dict) or set(payload) != {"shots", "spans"}:
        raise ValueError("Return exactly two objects: shots and spans")
    errors = []
    for name, expected in (("shots", shot_ids), ("spans", span_ids)):
        rows = payload[name]
        if not isinstance(rows, dict):
            # Diagnose old-format/partial output without accepting or reassigning it.
            received = (
                [
                    r.get("shot_id" if name == "shots" else "span_id")
                    for r in rows
                    if isinstance(r, dict)
                ]
                if isinstance(rows, list)
                else []
            )
            errors.append(f"{name} must be an ID-keyed object, not a list")
        else:
            received = list(rows)
        missing = [key for key in expected if key not in received]
        extra = [key for key in received if key not in expected]
        duplicate = [key for i, key in enumerate(received) if key in received[:i]]
        if missing or extra or duplicate:
            errors.append(
                f"{name}: expected {len(expected)}, received {len(received)}; "
                f"missing {missing}; extra {extra}; duplicate {duplicate}"
            )
    if errors:
        raise ValueError("; ".join(errors))
    # Bind direction to its named source, not arrival order. Prevent shadow ID fields.
    normalized: dict[str, Any] = {}
    for name, id_field, expected in (
        ("shots", "shot_id", shot_ids),
        ("spans", "span_id", span_ids),
    ):
        rows = []
        for key in expected:
            value = payload[name][key]
            if not isinstance(value, dict) or id_field in value:
                raise ValueError(
                    f"{name}.{key} must contain only direction controls, not {id_field}"
                )
            rows.append({**value, id_field: key})
        normalized[name] = rows
    return (OmniDraft if freeform else IndianOmniDraft).model_validate(normalized)


def capabilities(voice: str) -> dict[str, Any]:
    voice = resolve_voice(OMNI_MODEL, voice)
    indian = voice in OMNI_INDIAN_VOICES
    return {
        "voice": voice,
        "locale": "en-IN" if indian else "en-US",
        "model": OMNI_MODEL,
        "natural_language_style": not indian,
        "catalog_verified": True,
        "availability": "sample_catalog_listed_preflight_required" if indian else "catalog_listed",
        "preset_styles": list(OMNI_PRESET_STYLES) if indian else [],
        "word_boundaries": True,
        "parameters": {
            "temperature": {"min": 0.3, "max": 1.0, "default": 0.7},
            "top_p": {"min": 0.3, "max": 1.0, "default": 0.7},
            "top_k": {"min": 1, "max": 50, "default": 22, "integer": True},
            "cfg_scale": {"min": 1.0, "max": 2.0, "default": 1.4},
        },
        "unsupported": [
            "prosody",
            "pitch",
            "rate",
            "range",
            "contour",
            "volume",
            "styledegree",
            "emphasis",
            "phoneme",
            "break",
            "bookmark",
            "mstts:silence",
            "mstts:audioduration",
            "audio",
            "mstts:backgroundaudio",
        ],
    }


def validate_style(voice: str, style: str) -> None:
    if any(char in style for char in ("<", ">", "[", "]", "\n", "\r")):
        raise ValueError("Style must be plain performance guidance")
    cap = capabilities(voice)
    if not cap["natural_language_style"] and style not in cap["preset_styles"]:
        raise ValueError(f"Indian Omni voice requires a supported preset style: {style!r}")


def default_draft(base: AudioDirection, context: AudioContext) -> OmniDraft | IndianOmniDraft:
    shots = [
        OmniShotControls(shot_id=shot.shot_id, temperature=0.7, top_p=0.7, top_k=22, cfg_scale=1.4)
        for shot in context.shots
    ]
    if not capabilities(context.voice)["natural_language_style"]:
        return IndianOmniDraft(
            shots=shots,
            spans=[
                IndianOmniSpanDraft(
                    span_id=span.span_id,
                    style=IndianOmniStyle.REFLECTIVE,
                    reason="Conservative deterministic Omni audition",
                )
                for span in base.performance_spans
            ],
        )
    return OmniDraft(
        shots=shots,
        spans=[
            OmniSpanDraft(
                span_id=span.span_id,
                style_description="Warm, reflective narration with clear, natural phrasing",
                reason="Conservative deterministic Omni audition",
            )
            for span in base.performance_spans
        ],
    )


def _span_style(row: OmniSpanDraft | IndianOmniSpanDraft) -> str:
    return row.style.value if isinstance(row, IndianOmniSpanDraft) else row.style_description


def apply_draft(
    context: AudioContext, base: AudioDirection, draft: OmniDraft | IndianOmniDraft
) -> AudioDirection:
    if capabilities(context.voice)["natural_language_style"] != isinstance(draft, OmniDraft):
        raise ValueError("Omni director must use the voice-specific response contract")
    if [row.shot_id for row in draft.shots] != [row.shot_id for row in context.shots]:
        raise ValueError("Shot IDs must match immutable shot IDs exactly in order")
    if [row.span_id for row in draft.spans] != [row.span_id for row in base.performance_spans]:
        raise ValueError("Span IDs must match immutable span IDs exactly in order")
    for row in draft.spans:
        validate_style(context.voice, _span_style(row))
    spans = [
        span.model_copy(
            update={
                "style": _span_style(row),
                "intent": _span_style(row),
                "reason": row.reason,
                "styledegree": None,
                "effective_rate_pct": 0,
                "pitch_st": 0.0,
                "range_pct": 0,
                "contour": [],
                "volume_pct": 0,
                "additional_pause_after_ms": 0,
                "pronunciation": [],
            }
        )
        for span, row in zip(base.performance_spans, draft.spans, strict=True)
    ]
    return base.model_copy(
        update={
            "performance_spans": spans,
            "requested_controls": {
                "voice_capabilities": capabilities(context.voice),
                "performance_detail": context.performance_detail,
            },
            "applied_controls": {
                "speech_model": OMNI_MODEL,
                "shot_parameters": [row.model_dump() for row in draft.shots],
                "style_descriptions": capabilities(context.voice)["natural_language_style"],
            },
            "warnings": [],
        }
    )


async def direct_omni(
    context: AudioContext, base: AudioDirection, llm: LanguageModel
) -> LlmDirectionResult:
    cap = capabilities(context.voice)
    prompt_path = FREEFORM_ACTOR_PROMPT_PATH if cap["natural_language_style"] else PROMPT_PATH
    prompt = prompt_path.read_text(encoding="utf-8").strip()
    prompt_version = PROMPT_VERSION
    schema_name = "m5_omni_direction" if cap["natural_language_style"] else "m5_indian_omni_enum"
    if not cap["natural_language_style"]:
        # Replace, rather than append a conflicting instruction.
        prompt = prompt.replace(
            "Give every span a concise natural-language express-as description, describing "
            "the desired delivery rather than instructions to change the script or literal "
            "spoken additions.",
            "For every span select the style enum value from the response schema. "
            "Choose exactly one supported preset token from voice_capabilities.preset_styles. "
            "Do not use synonyms, descriptive text or a style_description field. "
            "Use the reason field to explain the performance choice.",
        )
        prompt_version += "-indian-enum-v2"
    else:
        prompt_version += "-freeform-actor-v1"
    prompt_version += "-fixed-ids-v3"
    shot_ids = [shot.shot_id for shot in context.shots]
    span_ids = [span.span_id for span in base.performance_spans]
    schema = fixed_omni_schema(shot_ids, span_ids, freeform=cap["natural_language_style"])
    beats, shots, segments, spans = _build_structured_payload(context, base)
    # The shared classic serializer carries old preset/contour permissions. Remove
    # those before asking the Omni director; keep immutable span IDs and context.
    for span in spans:
        for key in (
            "contour_allowed",
            "additional_pause_allowed",
            "max_additional_pause_ms",
            "pronunciation",
            "deterministic_baseline",
            "baseline",
        ):
            span.pop(key, None)
    payload = {
        "voice_capabilities": capabilities(context.voice),
        "source_hashes": context.source_hashes,
        "episode": context.director_context["episode"],
        "treatment": context.director_context["treatment"],
        "research": _research_payload(context),
        "beat_contexts": beats,
        "shot_contexts": shots,
        "canonical_segments": segments,
        "ordered_spans": spans,
        "required_shot_ids": shot_ids,
        "required_span_ids": span_ids,
    }
    if cap["natural_language_style"]:
        # Preserve the shared M2/M3/M4 payload and add only performance-relevant
        # joins already present in the validated source context. No new creative
        # text or unsupported pronunciation/SSML controls are assembled in Python.
        spans_by_shot: dict[str, list[str]] = {}
        for span in base.performance_spans:
            spans_by_shot.setdefault(span.shot_id, []).append(span.span_id)
        payload["actor_context"] = {
            "performance_detail": context.performance_detail,
            "voice_locale": cap["locale"],
            "shot_sequence": [
                {
                    "shot_id": shot.shot_id,
                    "beat_id": shot.beat_id,
                    "unit_ids": shot.unit_ids,
                    "span_ids": spans_by_shot.get(shot.shot_id, []),
                    "speech_seconds_estimate": shot.speech_seconds_estimate,
                    "previous_shot_id": shot_ids[index - 1] if index else None,
                    "next_shot_id": shot_ids[index + 1] if index + 1 < len(shot_ids) else None,
                }
                for index, shot in enumerate(context.shots)
            ],
            "planned_atmosphere_context_only": context.future_soundscape,
        }
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    attempts: list[dict[str, Any]] = []
    usage = Usage()
    report = {
        "mode_requested": "llm",
        "mode_applied": "llm",
        "prompt_version": prompt_version,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "provider": _provider_name(llm),
        "model": _model_name(llm),
        "cache_hit": False,
    }
    for attempt in (1, 2):
        raw = ""
        try:
            response = await llm.complete(
                messages,
                response_schema=(schema_name, schema),
                max_output_tokens=min(6500, max(4500, len(spans) * 140)),
            )
            raw = response.content or ""
            usage.add(response.usage)
            draft = _decode_fixed_draft(
                raw, shot_ids, span_ids, freeform=cap["natural_language_style"]
            )
            direction = apply_draft(context, base, draft).model_copy(update={"mode": "llm"})
        except Exception as exc:
            error = str(exc)
            attempts.append({"attempt": attempt, "raw_output": raw, "validation_errors": [error]})
            # A provider rejection of the JSON schema cannot be corrected by
            # generating another response under the same schema.
            if isinstance(exc, LlmError) and exc.category == "schema_rejection":
                break
            messages.extend(
                [
                    {"role": "assistant", "content": raw or "{}"},
                    {
                        "role": "user",
                        "content": f"Correct the complete ID-keyed response. Validation: {error}. "
                        f"Required shots ({len(shot_ids)}): {shot_ids}. "
                        f"Required spans ({len(span_ids)}): {span_ids}. "
                        "Use the exact matching text in ordered_spans, not beat-level summaries. "
                        "Return every required key, even if its style repeats.",
                    },
                ]
            )
        else:
            attempts.append({"attempt": attempt, "raw_output": raw, "validation_errors": []})
            return LlmDirectionResult(
                direction=direction, report={**report, "usage": vars(usage)}, attempts=attempts
            )
    raise AudioDirectorFailed(
        "Omni director output invalid after bounded repair",
        diagnostics={"last_validation_errors": attempts[-1]["validation_errors"]},
        report={**report, "mode_applied": None, "usage": vars(usage)},
        attempts=attempts,
    )


def compile_omni_ssml(context: AudioContext, direction: AudioDirection) -> tuple[str, list[str]]:
    ET.register_namespace("", SSML_NS)
    ET.register_namespace("mstts", MSTTS_NS)
    root = ET.Element(
        f"{{{SSML_NS}}}speak",
        {"version": "1.0", f"{{{XML_NS}}}lang": capabilities(context.voice)["locale"]},
    )
    params = [
        OmniShotControls.model_validate(row)
        for row in direction.applied_controls.get("shot_parameters", [])
    ]
    if [row.shot_id for row in params] != [row.shot_id for row in context.shots]:
        raise AudioFailed("Omni compiler requires a parameter row for every ordered shot")
    seq = context.canonical_spoken_sequence["segments"]
    separators = _segment_separators(context.spoken_text, seq)
    for i, (shot, controls) in enumerate(zip(context.shots, params, strict=True)):
        p = controls.model_dump(exclude={"shot_id"})
        voice = ET.SubElement(
            root,
            f"{{{SSML_NS}}}voice",
            {
                "name": resolve_voice(OMNI_MODEL, context.voice),
                "parameters": ";".join(f"{key}={value}" for key, value in p.items()),
            },
        )
        if i > 0:
            prev = context.shots[i - 1].unit_links[-1].parent_segment_index
            curr = shot.unit_links[0].parent_segment_index
            voice.text = "".join(separators.get(j, "") for j in range(prev, curr))
        for span in direction.performance_spans:
            if span.shot_id != shot.shot_id:
                continue
            if (
                span.styledegree is not None
                or span.effective_rate_pct
                or span.pitch_st
                or span.range_pct
                or span.contour
                or span.volume_pct
                or span.additional_pause_after_ms
                or span.pronunciation
            ):
                raise AudioFailed(f"Unsupported Omni legacy controls on {span.span_id}")
            style = span.style or "calm"
            try:
                validate_style(context.voice, style)
            except ValueError as exc:
                raise AudioFailed(str(exc)) from exc
            node = ET.SubElement(voice, f"{{{MSTTS_NS}}}express-as", {"style": style})
            node.text = span.text
    text = ET.tostring(root, encoding="unicode")
    if "".join(ET.fromstring(text).itertext()) != context.spoken_text:
        raise AudioFailed("Compiled Omni SSML must preserve exact canonical narration")
    return text, ["Omni uses measured per-shot PCM assembly; SSML bookmarks not supported"]
