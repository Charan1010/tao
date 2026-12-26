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
    styledegree: float | None = Field(default=None, ge=0.4, le=1.7)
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


def _prompt_text(performance_detail: str = "sentence") -> str:
    text = _PROMPT_PATH.read_text(encoding="utf-8").strip()
    if not text:
        raise RuntimeError(f"M5 voice-director prompt is empty: {_PROMPT_PATH}")
    if performance_detail == "phrase":
        appendix = _PROMPT_PATH.with_name("07_Phrase_Performance_Prompt.md")
        text += "\n\n" + appendix.read_text(encoding="utf-8").strip()
    return text


def _style_bounds(direction: AudioDirection) -> tuple[float, float]:
    if direction.requested_controls.get("performance_detail") == "phrase":
        return (0.4, 1.7)
    return (0.6, 1.4)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _compact_episode_context(context: AudioContext) -> dict[str, Any]:
    caps = context.source.get("voice_capabilities") or {}
    return {
        "voice": {"name": context.voice, "locale": context.locale, "capabilities": caps},
        "policy_bounds": {
            "styledegree": [0.4, 1.7] if context.performance_detail == "phrase" else [0.6, 1.4],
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
    return bool(
        getattr(shot, "requested_quote_hold_ms", 0) > 0
        or getattr(shot, "requested_extra_hold_ms", 0) > 0
    )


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
    if context.performance_detail == "phrase":
        for row, span in zip(ordered_spans, direction.performance_spans, strict=True):
            row["sentence_group_id"] = span.sentence_group_id
            row["is_phrase_fragment"] = span.is_phrase_fragment
            row["contour_allowed"] = not (span.is_phrase_fragment and len(span.text.split()) < 8)
            row["pronunciation"] = [note.model_dump(mode="json") for note in span.pronunciation]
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
            {"role": "system", "content": _prompt_text(context.performance_detail)},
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
        "performance_detail": context.performance_detail,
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
                "pronunciation": [note.model_dump(mode="json") for note in row.pronunciation],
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
    reading_hold_shot_ids = {shot.shot_id for shot in context.shots if _is_reading_hold_shot(shot)}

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
        if (
            context.performance_detail == "phrase"
            and immutable.is_phrase_fragment
            and len(immutable.text.split()) < 8
            and row.get("contour")
        ):
            row["contour"] = []
            reasons.append("contour_omitted_for_short_phrase")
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
        lower, upper = _style_bounds(direction)
        if row.styledegree is not None and not lower <= row.styledegree <= upper:
            issues.append(f"styledegree outside {lower}–{upper} for this mode @ {row.span_id}")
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


def _missing_span_ids(
    payload: dict[str, Any], direction: AudioDirection, styles_supported: set[str]
) -> list[str]:
    """A targeted repair is safe only for an otherwise valid ordered subset."""
    rows = payload.get("spans")
    if set(payload) != {"spans"} or not isinstance(rows, list) or not rows:
        return []
    expected = [span.span_id for span in direction.performance_spans]
    if not all(isinstance(row, dict) and isinstance(row.get("span_id"), str) for row in rows):
        return []
    present = [row["span_id"] for row in rows]
    present_set = set(present)
    if len(present) != len(present_set) or present != [
        span_id for span_id in expected if span_id in present_set
    ]:
        return []
    missing = [span_id for span_id in expected if span_id not in present_set]
    if not missing:
        return []
    for row in rows:
        candidate = dict(row)
        pause = candidate.get("additional_pause_after_ms")
        if isinstance(pause, bool) or not isinstance(pause, int):
            return []
        # Optional pause policy is applied to the complete merged draft later.
        candidate["additional_pause_after_ms"] = max(0, min(350, pause))
        if candidate.get("style") is None:
            candidate["styledegree"] = None
        try:
            draft_row = VoiceDirectionSpanDraft.model_validate(candidate)
        except ValueError:
            return []
        if draft_row.style is not None and draft_row.style not in styles_supported:
            return []
        lower, upper = _style_bounds(direction)
        if draft_row.styledegree is not None and not lower <= draft_row.styledegree <= upper:
            return []
        points = [point.position_pct for point in draft_row.contour]
        if points != sorted(set(points)):
            return []
    return missing


def _missing_span_repair_messages(
    base_messages: list[Message], raw_output: str, missing_ids: list[str]
) -> list[Message]:
    # Keep the full episode input and the accepted neighboring choices for continuity.
    # The system-level override makes the partial-response contract unambiguous.
    repair_system = {
        **base_messages[0],
        "content": str(base_messages[0]["content"])
        + "\n\nMISSING-SPAN REPAIR MODE: The full-episode output rule is overridden only "
        "for this repair. Return direction rows ONLY for the missing span IDs explicitly "
        "listed in the final user message. The entire story and all existing choices "
        "remain context. Do not repeat or revise existing rows.",
    }
    return [
        repair_system,
        *base_messages[1:],
        {"role": "assistant", "content": raw_output},
        {
            "role": "user",
            "content": (
                f"Missing span IDs, in required order: {json.dumps(missing_ids)}. "
                "Return exactly these missing rows in the same JSON schema. "
                "Match the emotional progression, pace and speaking style of the surrounding "
                "accepted directions. Do not copy existing planned pauses; the complete "
                "merged direction will be validated against the episode budget."
            ),
        },
    ]


def _merge_missing_span_repair(
    *,
    previous_payload: dict[str, Any],
    repair_payload: dict[str, Any],
    missing_ids: list[str],
    direction: AudioDirection,
) -> dict[str, Any]:
    rows = repair_payload.get("spans")
    if set(repair_payload) != {"spans"} or not isinstance(rows, list):
        raise ValueError("Missing-span repair must return an object containing only spans")
    if not all(isinstance(row, dict) and isinstance(row.get("span_id"), str) for row in rows):
        raise ValueError("Missing-span repair must return direction objects with string span IDs")
    received = [row["span_id"] for row in rows]
    if received != missing_ids:
        raise ValueError(f"Missing-span repair expected IDs {missing_ids}; received {received}")
    merged = {row["span_id"]: dict(row) for row in previous_payload["spans"]}
    merged.update({row["span_id"]: dict(row) for row in rows})
    return {"spans": [merged[span.span_id] for span in direction.performance_spans]}


class LLMVoiceDirector:
    def __init__(self, *, max_attempts: int = 2, max_output_tokens: int = 4500) -> None:
        self._max_attempts = max(1, max_attempts)
        self._max_output_tokens = max_output_tokens

    async def direct(
        self, *, context: AudioContext, base_direction: AudioDirection, llm: LanguageModel
    ) -> LlmDirectionResult:
        prompt = _prompt_text(context.performance_detail)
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
        partial_payload: dict[str, Any] | None = None
        missing_ids: list[str] = []

        for attempt in range(1, self._max_attempts + 1):
            repair_mode = (
                "missing_spans"
                if partial_payload is not None
                else ("initial" if attempt == 1 else "full_retry")
            )
            requested_missing_ids = list(missing_ids)
            try:
                response = await llm.complete(
                    messages,
                    response_schema=schema,
                    max_output_tokens=(
                        min(
                            6500,
                            max(
                                self._max_output_tokens, 180 * len(base_direction.performance_spans)
                            ),
                        )
                        if context.performance_detail == "phrase" and repair_mode != "missing_spans"
                        else self._max_output_tokens
                    ),
                )
            except Exception as exc:  # noqa: BLE001
                attempts.append(
                    {
                        "attempt": attempt,
                        "repair_mode": repair_mode,
                        "requested_missing_span_ids": requested_missing_ids,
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
            payload: dict[str, Any] | None = None
            try:
                payload = json.loads(raw_content)
                if not isinstance(payload, dict):
                    raise ValueError("JSON root must be an object")
                if partial_payload is not None:
                    payload = _merge_missing_span_repair(
                        previous_payload=partial_payload,
                        repair_payload=payload,
                        missing_ids=missing_ids,
                        direction=base_direction,
                    )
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
            if validation_errors and not parse_failure:
                parse_error = "direction validation failed: " + "; ".join(validation_errors)
            attempts.append(
                {
                    "attempt": attempt,
                    "repair_mode": repair_mode,
                    "requested_missing_span_ids": requested_missing_ids,
                    "finish_reason": response.finish_reason,
                    "usage": vars(response.usage),
                    "parse_failure": parse_failure,
                    "validation_errors": validation_errors,
                    "normalization_adjustments": normalization_adjustments,
                    "raw_output": raw_content,
                }
            )
            if draft is not None and not validation_errors and not parse_failure:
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
            # Repair an ordered subset only when all returned rows are otherwise valid.
            # Other failures use the original whole-draft repair path.
            missing_ids = (
                _missing_span_ids(payload, base_direction, styles_supported)
                if repair_mode != "missing_spans" and isinstance(payload, dict)
                else []
            )
            if missing_ids:
                partial_payload = payload
                messages = _missing_span_repair_messages(base_messages, raw_content, missing_ids)
            else:
                partial_payload = None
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
