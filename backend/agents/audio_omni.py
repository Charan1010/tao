"""Dragon HD Omni-specific direction and SSML; no legacy Neural controls."""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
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
from backend.providers.azure_llm import LanguageModel, Usage, strict_json_schema

OMNI_MODEL = "dragon_omni"
OMNI_DEFAULT = "en-us-ava:DragonHDOmniLatestNeural"
OMNI_VOICES = (OMNI_DEFAULT, "en-US-Andrew:DragonHDOmniLatestNeural")
CLASSIC_MODEL = "classic"
PROMPT_VERSION = "tao-m5-dragon-omni-v1"
PROMPT_PATH = (
    Path(__file__).resolve().parents[2] / "docs/Tao_M5/10_Dragon_Omni_Voice_Director_Prompt.md"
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


def capabilities(voice: str) -> dict[str, Any]:
    return {
        "voice": resolve_voice(OMNI_MODEL, voice),
        "locale": "en-US",
        "model": OMNI_MODEL,
        "natural_language_style": True,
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


def default_draft(base: AudioDirection, context: AudioContext) -> OmniDraft:
    return OmniDraft(
        shots=[
            OmniShotControls(
                shot_id=shot.shot_id, temperature=0.7, top_p=0.7, top_k=22, cfg_scale=1.4
            )
            for shot in context.shots
        ],
        spans=[
            OmniSpanDraft(
                span_id=span.span_id,
                style_description="Warm, reflective narration with clear, natural phrasing",
                reason="Conservative deterministic Omni audition",
            )
            for span in base.performance_spans
        ],
    )


def apply_draft(context: AudioContext, base: AudioDirection, draft: OmniDraft) -> AudioDirection:
    if [row.shot_id for row in draft.shots] != [row.shot_id for row in context.shots]:
        raise ValueError("Shot IDs must match immutable shot IDs exactly in order")
    if [row.span_id for row in draft.spans] != [row.span_id for row in base.performance_spans]:
        raise ValueError("Span IDs must match immutable span IDs exactly in order")
    for row in draft.spans:
        if any(char in row.style_description for char in ("<", ">", "[", "]", "\n", "\r")):
            raise ValueError(f"Style description must be plain performance guidance: {row.span_id}")
    spans = [
        span.model_copy(
            update={
                "style": row.style_description,
                "intent": row.style_description,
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
                "style_descriptions": True,
            },
            "warnings": [],
        }
    )


async def direct_omni(
    context: AudioContext, base: AudioDirection, llm: LanguageModel
) -> LlmDirectionResult:
    prompt = PROMPT_PATH.read_text(encoding="utf-8").strip()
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
        "prompt_version": PROMPT_VERSION,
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
                response_schema=("m5_omni_direction", strict_json_schema(OmniDraft)),
                max_output_tokens=min(6500, max(4500, len(spans) * 140)),
            )
            raw = response.content or ""
            usage.add(response.usage)
            draft = OmniDraft.model_validate_json(raw)
            direction = apply_draft(context, base, draft).model_copy(update={"mode": "llm"})
        except Exception as exc:
            error = str(exc)
            attempts.append({"attempt": attempt, "raw_output": raw, "validation_errors": [error]})
            messages.extend(
                [
                    {"role": "assistant", "content": raw or "{}"},
                    {
                        "role": "user",
                        "content": f"Correct the complete response. Validation: {error}",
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
    root = ET.Element(f"{{{SSML_NS}}}speak", {"version": "1.0", f"{{{XML_NS}}}lang": "en-US"})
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
            node = ET.SubElement(
                voice, f"{{{MSTTS_NS}}}express-as", {"style": span.style or "calm"}
            )
            node.text = span.text
    text = ET.tostring(root, encoding="unicode")
    if "".join(ET.fromstring(text).itertext()) != context.spoken_text:
        raise AudioFailed("Compiled Omni SSML must preserve exact canonical narration")
    return text, ["Omni uses measured per-shot PCM assembly; SSML bookmarks not supported"]
