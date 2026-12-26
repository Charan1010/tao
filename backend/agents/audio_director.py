"""M5 LLM voice-direction planner for immutable narration spans."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from backend.agents.audio import AudioContext, AudioDirection, PerformanceSpan
from backend.providers.azure_llm import LanguageModel, Message, Usage, strict_json_schema

PROMPT_VERSION = "tao-m5-voice-director-v1"
_PROMPT_PATH = (
    Path(__file__).resolve().parents[2] / "docs" / "Tao_M5" / "06_Voice_Director_Prompt.md"
)
_DIRECTION_CACHE: dict[str, dict[str, Any]] = {}
_STYLE_ALLOWLIST = {"empathetic", "cheerful", "newscast"}


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContourPoint(_StrictModel):
    position_pct: int = Field(ge=0, le=100)
    pitch_delta_st: float = Field(ge=-1.5, le=1.5)


class VoiceDirectionSpanDraft(_StrictModel):
    span_id: str
    intent: str = Field(min_length=8, max_length=280)
    style: str | None = None
    styledegree: float | None = Field(default=None, ge=0.6, le=1.4)
    rate_pct: int = Field(ge=-12, le=12)
    pitch_st: float = Field(ge=-2.0, le=2.0)
    range_pct: int = Field(ge=-20, le=25)
    volume_pct: int = Field(ge=-8, le=6)
    contour: list[ContourPoint] = Field(default_factory=list, max_length=4)
    additional_pause_after_ms: int = Field(ge=0, le=350)
    reason: str = Field(min_length=8, max_length=600)


class VoiceDirectionDraft(_StrictModel):
    spans: list[VoiceDirectionSpanDraft]


class AudioDirectorFailed(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        diagnostics: dict[str, Any],
        report: dict[str, Any],
        attempts: list[dict[str, Any]],
    ) -> None:
        super().__init__(message)
        self.diagnostics = diagnostics
        self.report = report
        self.attempts = attempts


@dataclass(frozen=True)
class LlmDirectionResult:
    direction: AudioDirection
    report: dict[str, Any]
    attempts: list[dict[str, Any]]


def _prompt_text() -> str:
    text = _PROMPT_PATH.read_text(encoding="utf-8").strip()
    if not text:
        raise RuntimeError(f"M5 voice-director prompt is empty: {_PROMPT_PATH}")
    return text


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _compact_episode_context(context: AudioContext) -> dict[str, Any]:
    caps = context.source.get("voice_capabilities") or {}
    return {
        "voice": {"name": context.voice, "locale": context.locale, "capabilities": caps},
        "policy_bounds": {
            "styledegree": [0.6, 1.4],
            "rate_pct": [-12, 12],
            "pitch_st": [-2.0, 2.0],
            "range_pct": [-20, 25],
            "volume_pct": [-8, 6],
            "contour_points": {"max_points": 4, "pitch_delta_st": [-1.5, 1.5]},
            "additional_pause_after_ms": [0, 350],
            "additional_pause_budget_ms": 2000,
            "supported_styles": sorted(
                _STYLE_ALLOWLIST.intersection(set(caps.get("styles") or []))
            ),
        },
        "episode": context.director_context.get("episode") or {},
        "treatment": context.director_context.get("treatment") or {},
    }


def _research_payload(context: AudioContext) -> dict[str, Any]:
    research = context.director_context.get("research") or {}
    return {
        "research_findings": research.get("research_findings") or [],
        "claim_mappings": research.get("claim_mappings") or [],
        "evidence_candidates": research.get("evidence_candidates") or [],
        "graph_context": research.get("graph_context") or [],
        "supplementary_context": research.get("supplementary_context") or [],
    }


def _is_reading_hold_shot(shot: Any) -> bool:
    return bool(getattr(shot, "requested_quote_hold_ms", 0) > 0)


def _build_structured_payload(
    context: AudioContext, direction: AudioDirection
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    shots_by_id = {shot.shot_id: shot for shot in context.shots}
    beats_by_id = {beat.beat_id: beat for beat in context.beats}
    enriched_shots = {
        str(row.get("shot_id")): row for row in (context.director_context.get("shots") or [])
    }
    enriched_beats = {
        str(row.get("beat_id")): row for row in (context.director_context.get("story_beats") or [])
    }
    canonical_segments = list(context.canonical_spoken_sequence.get("segments") or [])
    beat_contexts: list[dict[str, Any]] = []
    for beat in context.beats:
        beat_row = enriched_beats.get(beat.beat_id) or {}
        beat_contexts.append(
            {
                "beat_id": beat.beat_id,
                "beat": {
                    "function": beat.function,
                    "purpose": beat.purpose,
                    "narration_kind": beat.narration_kind,
                    "delivery": beat.delivery,
                    "visual_family": beat.visual_family,
                    "visual_mood": beat.visual_mood,
                    "pause_after_ms": beat.pause_after_ms,
                    "quote_hold_ms": beat.quote_hold_ms,
                    "pronunciation_notes": list(beat.pronunciation_notes),
                    "support_evidence_ids": list(beat_row.get("support_evidence_ids") or []),
                    "claims": list(beat_row.get("claims") or []),
                    "quote_reveal": beat_row.get("quote_reveal"),
                    "visual_intent": beat_row.get("visual_intent") or {},
                },
            }
        )

    shot_contexts: list[dict[str, Any]] = []
    for shot in context.shots:
        shot_row = enriched_shots.get(shot.shot_id) or {}
        shot_contexts.append(
            {
                "shot_id": shot.shot_id,
                "shot": {
                    "visual_role": shot.visual_role,
                    "delivery": shot.delivery,
                    "mood": shot.mood,
                    "requested_pause_after_ms": shot.requested_pause_after_ms,
                    "requested_quote_hold_ms": shot.requested_quote_hold_ms,
                    "requested_extra_hold_ms": shot.requested_extra_hold_ms,
                    "verse_overlay": shot.verse_overlay,
                    "framing": shot_row.get("framing"),
                    "motion": shot_row.get("motion"),
                    "transition": shot_row.get("transition"),
                    "hold_reason": shot_row.get("hold_reason"),
                    "timing_estimate": shot_row.get("timing_estimate") or {},
                    "asset": shot_row.get("asset"),
                },
            }
        )

    canonical_segments_payload = [
        {
            "index": idx,
            "beat_id": str(segment.get("beat_id") or ""),
            "kind": str(segment.get("kind") or ""),
            "text": str(segment.get("text") or ""),
        }
        for idx, segment in enumerate(canonical_segments)
    ]

    shot_span_counts: dict[str, int] = {}
    for span in direction.performance_spans:
        shot_span_counts[span.shot_id] = shot_span_counts.get(span.shot_id, 0) + 1
    shot_seen: dict[str, int] = {}
    ordered_spans: list[dict[str, Any]] = []
    for idx, span in enumerate(direction.performance_spans):
        shot = shots_by_id[span.shot_id]
        beat = beats_by_id[span.beat_id]
        segment = (
            canonical_segments[span.parent_segment_index]
            if 0 <= span.parent_segment_index < len(canonical_segments)
            else {}
        )
        shot_seen[span.shot_id] = shot_seen.get(span.shot_id, 0) + 1
        is_last_in_shot = shot_seen[span.shot_id] >= shot_span_counts.get(span.shot_id, 0)
        additional_pause_allowed = (not is_last_in_shot) and (not _is_reading_hold_shot(shot))
        ordered_spans.append(
            {
                "span_id": span.span_id,
                "shot_id": span.shot_id,
                "beat_id": span.beat_id,
                "unit_ids": span.unit_ids,
                "parent_segment_index": span.parent_segment_index,
                "start_char": span.start_char,
                "end_char": span.end_char,
                "kind": str(segment.get("kind") or beat.narration_kind),
                "text": span.text,
                "additional_pause_allowed": additional_pause_allowed,
                "max_additional_pause_ms": 350 if additional_pause_allowed else 0,
                "previous_span_id": (
                    direction.performance_spans[idx - 1].span_id if idx > 0 else None
                ),
                "next_span_id": (
                    direction.performance_spans[idx + 1].span_id
                    if idx + 1 < len(direction.performance_spans)
                    else None
                ),
            }
        )
    return beat_contexts, shot_contexts, canonical_segments_payload, ordered_spans


def _legacy_span_payload(context: AudioContext, direction: AudioDirection) -> list[dict[str, Any]]:
    shots_by_id = {shot.shot_id: shot for shot in context.shots}
    beats_by_id = {beat.beat_id: beat for beat in context.beats}
    enriched_shots = {
        str(row.get("shot_id")): row for row in (context.director_context.get("shots") or [])
    }
    enriched_beats = {
        str(row.get("beat_id")): row for row in (context.director_context.get("story_beats") or [])
    }
    canonical_segments = list(context.canonical_spoken_sequence.get("segments") or [])
    out: list[dict[str, Any]] = []
    for idx, span in enumerate(direction.performance_spans):
        shot = shots_by_id[span.shot_id]
        beat = beats_by_id[span.beat_id]
        shot_row = enriched_shots.get(span.shot_id) or {}
        beat_row = enriched_beats.get(span.beat_id) or {}
        segment = (
            canonical_segments[span.parent_segment_index]
            if 0 <= span.parent_segment_index < len(canonical_segments)
            else {}
        )
        out.append(
            {
                "span_id": span.span_id,
                "shot_id": span.shot_id,
                "beat_id": span.beat_id,
                "unit_ids": span.unit_ids,
                "parent_segment_index": span.parent_segment_index,
                "start_char": span.start_char,
                "end_char": span.end_char,
                "kind": str(segment.get("kind") or beat.narration_kind),
                "text": span.text,
                "canonical_segment": {
                    "index": span.parent_segment_index,
                    "kind": str(segment.get("kind") or beat.narration_kind),
                    "text": str(segment.get("text") or ""),
                },
                "neighbor_prev": direction.performance_spans[idx - 1].text if idx > 0 else None,
                "neighbor_next": (
                    direction.performance_spans[idx + 1].text
                    if idx + 1 < len(direction.performance_spans)
                    else None
                ),
                "beat": {
                    "function": beat.function,
                    "purpose": beat.purpose,
                    "narration_kind": beat.narration_kind,
                    "delivery": beat.delivery,
                    "visual_family": beat.visual_family,
                    "visual_mood": beat.visual_mood,
                    "pause_after_ms": beat.pause_after_ms,
                    "quote_hold_ms": beat.quote_hold_ms,
                    "pronunciation_notes": list(beat.pronunciation_notes),
                    "support_evidence_ids": list(beat_row.get("support_evidence_ids") or []),
                    "claims": list(beat_row.get("claims") or []),
                    "quote_reveal": beat_row.get("quote_reveal"),
                    "visual_intent": beat_row.get("visual_intent") or {},
                },
                "shot": {
                    "visual_role": shot.visual_role,
                    "delivery": shot.delivery,
                    "mood": shot.mood,
                    "requested_pause_after_ms": shot.requested_pause_after_ms,
                    "requested_quote_hold_ms": shot.requested_quote_hold_ms,
                    "requested_extra_hold_ms": shot.requested_extra_hold_ms,
                    "verse_overlay": shot.verse_overlay,
                    "framing": shot_row.get("framing"),
                    "motion": shot_row.get("motion"),
                    "transition": shot_row.get("transition"),
                    "hold_reason": shot_row.get("hold_reason"),
                    "timing_estimate": shot_row.get("timing_estimate") or {},
                    "asset": shot_row.get("asset"),
                },
            }
        )
    return out


def _messages(
    context: AudioContext, direction: AudioDirection, *, prompt_hash: str
) -> tuple[list[Message], dict[str, int]]:
    beat_contexts, shot_contexts, canonical_segments, ordered_spans = _build_structured_payload(
        context, direction
    )
    payload = {
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": prompt_hash,
        "source_hashes": context.source_hashes,
        "episode_context": _compact_episode_context(context),
        "research": _research_payload(context),
        "beat_contexts": beat_contexts,
        "shot_contexts": shot_contexts,
        "canonical_segments": canonical_segments,
        "ordered_spans": ordered_spans,
    }
    legacy_payload = {
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": prompt_hash,
        "source_hashes": context.source_hashes,
        "episode_context": {
            **_compact_episode_context(context),
            "research": _research_payload(context),
        },
        "ordered_spans": _legacy_span_payload(context, direction),
    }
    payload_sizes = {
        "legacy_bytes": len(json.dumps(legacy_payload, ensure_ascii=False).encode("utf-8")),
        "deduplicated_bytes": len(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
    }
    return (
        [
            {"role": "system", "content": _prompt_text()},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        payload_sizes,
    )


def _cache_key(
    *,
    context: AudioContext,
    direction: AudioDirection,
    prompt_hash: str,
    provider: str | None,
    model: str | None,
) -> str:
    signature = {
        "source_hashes": context.source_hashes,
        "voice": context.voice,
        "locale": context.locale,
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": prompt_hash,
        "provider": provider,
        "model": model,
        "spans": [
            {
                "span_id": row.span_id,
                "shot_id": row.shot_id,
                "beat_id": row.beat_id,
                "text": row.text,
                "unit_ids": row.unit_ids,
                "start_char": row.start_char,
                "end_char": row.end_char,
            }
            for row in direction.performance_spans
        ],
        "policy": "bounds-v1",
    }
    return _sha256_text(json.dumps(signature, ensure_ascii=False, sort_keys=True))


def _repair_messages(
    base_messages: list[Message], raw_output: str, issues: list[str]
) -> list[Message]:
    return [
        *base_messages,
        {"role": "assistant", "content": raw_output},
        {
            "role": "user",
            "content": (
                "Your previous JSON failed validation. Return the same schema with fixes only.\n"
                + "\n".join(f"- {item}" for item in issues)
            ),
        },
    ]


def _normalize_draft_payload(
    *, payload: dict[str, Any], direction: AudioDirection, context: AudioContext
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    spans = payload.get("spans")
    if not isinstance(spans, list):
        return payload, ["spans must be an array"], []

    expected_ids = [row.span_id for row in direction.performance_spans]
    got_ids = [str(row.get("span_id")) if isinstance(row, dict) else "" for row in spans]
    if got_ids != expected_ids:
        return payload, ["Span IDs must exactly match immutable span IDs and order"], []

    shot_span_ids: dict[str, list[str]] = {}
    spans_by_id = {row.span_id: row for row in direction.performance_spans}
    for row in direction.performance_spans:
        shot_span_ids.setdefault(row.shot_id, []).append(row.span_id)
    last_span_ids = {ids[-1] for ids in shot_span_ids.values() if ids}
    reading_hold_shot_ids = {
        shot.shot_id for shot in context.shots if getattr(shot, "requested_quote_hold_ms", 0) > 0
    }

    issues: list[str] = []
    adjustments: list[dict[str, Any]] = []
    remaining_budget = 2000
    for row in spans:
        if not isinstance(row, dict):
            issues.append("Each span draft must be an object")
            continue
        span_id = str(row.get("span_id") or "")
        immutable = spans_by_id.get(span_id)
        if immutable is None:
            issues.append(f"Unknown span_id: {span_id}")
            continue
        requested_pause = row.get("additional_pause_after_ms")
        style = row.get("style")
        styledegree = row.get("styledegree")
        adjustment: dict[str, Any] = {"span_id": span_id, "requested_pause": requested_pause}
        reasons: list[str] = []
        if style is None and styledegree is not None:
            row["styledegree"] = None
            reasons.append("styledegree_cleared_for_null_style")
        if isinstance(requested_pause, bool) or not isinstance(requested_pause, int):
            issues.append(f"additional_pause_after_ms must be an integer @ {span_id}")
            adjustment["applied_pause"] = requested_pause
            adjustment["reasons"] = reasons or ["invalid_pause_type"]
            adjustments.append(adjustment)
            continue

        applied_pause = max(0, min(350, requested_pause))
        if applied_pause != requested_pause:
            reasons.append("clamped_to_policy_range")
        pause_allowed = (span_id not in last_span_ids) and (
            immutable.shot_id not in reading_hold_shot_ids
        )
        if not pause_allowed and applied_pause > 0:
            applied_pause = 0
            reasons.append("pause_disallowed_for_shot_boundary_or_hold")
        if applied_pause > remaining_budget:
            applied_pause = max(0, remaining_budget)
            reasons.append("clamped_to_episode_budget")
        remaining_budget -= applied_pause
        row["additional_pause_after_ms"] = applied_pause
        adjustment["applied_pause"] = applied_pause
        adjustment["reasons"] = reasons
        adjustments.append(adjustment)
    return payload, issues, adjustments


def _validate_draft(
    *, draft: VoiceDirectionDraft, direction: AudioDirection, styles_supported: set[str]
) -> list[str]:
    issues: list[str] = []
    expected_ids = [row.span_id for row in direction.performance_spans]
    got_ids = [row.span_id for row in draft.spans]
    if got_ids != expected_ids:
        issues.append("Span IDs must exactly match immutable span IDs and order")
    seen: set[str] = set()
    total_added_pause = 0
    spans_by_id = {row.span_id: row for row in direction.performance_spans}
    for idx, row in enumerate(draft.spans):
        if row.span_id in seen:
            issues.append(f"Duplicate span_id: {row.span_id}")
        seen.add(row.span_id)
        if row.style is not None and row.style not in styles_supported:
            issues.append(f"Unsupported style for voice: {row.style} @ {row.span_id}")
        if row.style is None and row.styledegree is not None:
            issues.append(f"styledegree must be null when style is null @ {row.span_id}")
        contour_pos = [item.position_pct for item in row.contour]
        if contour_pos != sorted(contour_pos) or len(contour_pos) != len(set(contour_pos)):
            issues.append(f"Contour points must be unique and ordered @ {row.span_id}")
        immutable = spans_by_id.get(row.span_id)
        if immutable is not None:
            later_in_shot = [
                other
                for other in direction.performance_spans[idx + 1 :]
                if other.shot_id == immutable.shot_id
            ]
            if row.additional_pause_after_ms > 0 and not later_in_shot:
                issues.append(
                    f"additional_pause_after_ms is forbidden on last span of shot @ {row.span_id}"
                )
        total_added_pause += row.additional_pause_after_ms
    if total_added_pause > 2000:
        issues.append("Total additional_pause_after_ms must be <= 2000 per episode")
    return issues


def _hydrate_direction(base: AudioDirection, draft: VoiceDirectionDraft) -> AudioDirection:
    by_id = {row.span_id: row for row in draft.spans}
    spans: list[PerformanceSpan] = []
    for immutable in base.performance_spans:
        row = by_id[immutable.span_id]
        spans.append(
            immutable.model_copy(
                update={
                    "intent": row.intent,
                    "style": row.style,
                    "styledegree": row.styledegree,
                    "effective_rate_pct": row.rate_pct,
                    "pitch_st": row.pitch_st,
                    "range_pct": row.range_pct,
                    "contour": [(p.position_pct, p.pitch_delta_st) for p in row.contour],
                    "volume_pct": row.volume_pct,
                    "additional_pause_after_ms": row.additional_pause_after_ms,
                    "reason": row.reason,
                }
            )
        )
    styles_applied = sorted({row.style for row in spans if row.style})
    return base.model_copy(
        update={
            "mode": "llm",
            "performance_spans": spans,
            "applied_controls": {
                **base.applied_controls,
                "styles_applied": styles_applied,
                "llm_directed": True,
            },
        }
    )


class LLMVoiceDirector:
    def __init__(self, *, max_attempts: int = 2, max_output_tokens: int = 4500) -> None:
        self._max_attempts = max(1, max_attempts)
        self._max_output_tokens = max_output_tokens

    async def direct(
        self, *, context: AudioContext, base_direction: AudioDirection, llm: LanguageModel
    ) -> LlmDirectionResult:
        prompt = _prompt_text()
        prompt_hash = _sha256_text(prompt)
        provider = _provider_name(llm)
        model = _model_name(llm)
        cache_key = _cache_key(
            context=context,
            direction=base_direction,
            prompt_hash=prompt_hash,
            provider=provider,
            model=model,
        )
        cached = _DIRECTION_CACHE.get(cache_key)
        if cached:
            return LlmDirectionResult(
                direction=AudioDirection.model_validate(cached["direction"]),
                report={
                    **cached["report"],
                    "mode_requested": "llm",
                    "mode_applied": "llm",
                    "cache_hit": True,
                },
                attempts=list(cached["attempts"]),
            )

        schema = ("m5_voice_direction", strict_json_schema(VoiceDirectionDraft))
        styles_supported = set(
            (context.source.get("voice_capabilities") or {}).get("styles") or []
        ).intersection(_STYLE_ALLOWLIST)
        base_messages, payload_sizes = _messages(context, base_direction, prompt_hash=prompt_hash)
        messages = list(base_messages)
        usage = Usage()
        attempts: list[dict[str, Any]] = []
        parse_error = "no response"

        for attempt in range(1, self._max_attempts + 1):
            try:
                response = await llm.complete(
                    messages,
                    response_schema=schema,
                    max_output_tokens=self._max_output_tokens,
                )
            except Exception as exc:  # noqa: BLE001
                attempts.append(
                    {
                        "attempt": attempt,
                        "finish_reason": "error",
                        "usage": {"calls": 0, "input_tokens": 0, "output_tokens": 0},
                        "parse_failure": str(exc),
                        "validation_errors": [],
                        "raw_output": "",
                    }
                )
                parse_error = f"llm call failed: {exc}"
                break
            usage.add(response.usage)
            raw_content = response.content or ""
            parse_failure: str | None = None
            draft: VoiceDirectionDraft | None = None
            validation_errors: list[str] = []
            normalization_adjustments: list[dict[str, Any]] = []
            try:
                payload = json.loads(raw_content)
                if not isinstance(payload, dict):
                    raise ValueError("JSON root must be an object")
                (
                    adjusted_payload,
                    normalization_errors,
                    normalization_adjustments,
                ) = _normalize_draft_payload(
                    payload=payload,
                    direction=base_direction,
                    context=context,
                )
                draft = VoiceDirectionDraft.model_validate(adjusted_payload)
                validation_errors = [
                    *normalization_errors,
                    *_validate_draft(
                        draft=draft,
                        direction=base_direction,
                        styles_supported=styles_supported,
                    ),
                ]
            except Exception as exc:  # noqa: BLE001
                parse_failure = str(exc)
                parse_error = f"schema parse failed: {exc}"
            attempts.append(
                {
                    "attempt": attempt,
                    "finish_reason": response.finish_reason,
                    "usage": vars(response.usage),
                    "parse_failure": parse_failure,
                    "validation_errors": validation_errors,
                    "normalization_adjustments": normalization_adjustments,
                    "raw_output": raw_content,
                }
            )
            if draft is not None and not validation_errors:
                directed = _hydrate_direction(base_direction, draft)
                report = {
                    "mode_requested": "llm",
                    "mode_applied": "llm",
                    "prompt_version": PROMPT_VERSION,
                    "prompt_sha256": prompt_hash,
                    "cache_key": cache_key,
                    "cache_hit": False,
                    "provider": provider,
                    "model": model,
                    "usage": vars(usage),
                    "attempt_count": attempt,
                    "payload_sizes": payload_sizes,
                }
                _DIRECTION_CACHE[cache_key] = {
                    "direction": directed.model_dump(mode="json"),
                    "report": report,
                    "attempts": attempts,
                }
                return LlmDirectionResult(direction=directed, report=report, attempts=attempts)
            if attempt >= self._max_attempts:
                break
            repair_issues = [parse_error] if parse_failure else validation_errors
            messages = _repair_messages(base_messages, raw_content, repair_issues)

        raise AudioDirectorFailed(
            "Voice-direction draft failed validation",
            diagnostics={
                "validation_error": parse_error,
                "attempt_count": len(attempts),
                "cache_key": cache_key,
            },
            report={
                "mode_requested": "llm",
                "mode_applied": "failed",
                "prompt_version": PROMPT_VERSION,
                "prompt_sha256": prompt_hash,
                "cache_key": cache_key,
                "cache_hit": False,
                "provider": provider,
                "model": model,
                "usage": vars(usage),
                "payload_sizes": payload_sizes,
            },
            attempts=attempts,
        )


def _model_name(llm: LanguageModel) -> str | None:
    model = getattr(llm, "model", None)
    if isinstance(model, str) and model:
        return model
    inner = getattr(llm, "_inner", None)
    inner_model = getattr(inner, "model", None)
    return inner_model if isinstance(inner_model, str) else None


def _provider_name(llm: LanguageModel) -> str | None:
    provider = getattr(llm, "provider", None)
    if isinstance(provider, str) and provider:
        return provider
    inner = getattr(llm, "_inner", None)
    inner_provider = getattr(inner, "provider", None)
    return inner_provider if isinstance(inner_provider, str) else None
