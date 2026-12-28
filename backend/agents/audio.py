"""M5 narration context, expressive direction, SSML synthesis and measured timeline."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import wave
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.providers.azure_speech import (
    FakeSpeechSynthesizer,
    ShotSynthesisPlan,
    SpeechSynthesisError,
    SpeechSynthesizer,
)
from backend.storage.interface import ArtifactStore, put_json, revision_key

if TYPE_CHECKING:
    from backend.providers.azure_llm import LanguageModel

SSML_NS = "http://www.w3.org/2001/10/synthesis"
MSTTS_NS = "https://www.w3.org/2001/mstts"
XML_NS = "http://www.w3.org/XML/1998/namespace"
DEFAULT_VOICE = "en-IN-NeerjaNeural"
DEFAULT_LOCALE = "en-IN"
AUDIO_SCHEMA_VERSION = "1"
_REVIEWED_PRONUNCIATIONS_PATH = (
    Path(__file__).resolve().parents[2] / "docs" / "Tao_M5" / "reviewed_pronunciations.json"
)
_SENTENCE_RE = re.compile(r".+?(?:[.!?](?:\s+|$)|$)", re.DOTALL)


def _normalize_voice(voice: str | None) -> str:
    return (voice or "").strip() or DEFAULT_VOICE


class AudioFailed(RuntimeError):
    """Raised when M5 cannot produce a consistent narration result."""

    def __init__(
        self,
        message: str,
        *,
        partial_result: dict[str, Any] | None = None,
        diagnostics: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.partial_result = partial_result or {}
        self.diagnostics = diagnostics or {}


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AudioUnitLink(_StrictModel):
    unit_id: str
    beat_id: str
    kind: str
    parent_segment_index: int = Field(ge=0)
    start_char: int = Field(ge=0)
    end_char: int = Field(ge=0)
    text: str
    shot_text_start: int = Field(ge=0)
    shot_text_end: int = Field(ge=0)


class AudioShotContext(_StrictModel):
    shot_id: str
    beat_id: str
    unit_ids: list[str]
    asset_id: str | None = None
    visual_role: str
    delivery: str
    mood: str
    narration_text_exact: str
    verse_overlay: dict[str, Any] | None = None
    speech_seconds_estimate: float = Field(ge=0.0)
    requested_extra_hold_ms: int = Field(ge=0)
    requested_pause_after_ms: int = Field(ge=0)
    requested_quote_hold_ms: int = Field(ge=0)
    unit_links: list[AudioUnitLink]
    source_field_paths: list[str] = Field(default_factory=list)


class AudioBeatContext(_StrictModel):
    beat_id: str
    function: str
    purpose: str
    narration_kind: str
    narration: str
    delivery: str
    visual_family: str
    visual_mood: str
    pause_after_ms: int = Field(ge=0)
    quote_hold_ms: int = Field(ge=0)
    pronunciation_notes: list[str] = Field(default_factory=list)


class AudioContext(_StrictModel):
    schema_version: str = AUDIO_SCHEMA_VERSION
    source: dict[str, Any]
    voice: str
    locale: str
    source_hashes: dict[str, str]
    canonical_spoken_sequence: dict[str, Any]
    spoken_text: str
    beats: list[AudioBeatContext]
    shots: list[AudioShotContext]
    director_context: dict[str, Any] = Field(default_factory=dict)
    performance_detail: Literal["sentence", "phrase"] = "sentence"
    future_soundscape: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)


class PronunciationAnnotation(_StrictModel):
    term: str
    alias: str
    source_note: str
    phoneme_ipa: str | None = None


class PerformanceSpan(_StrictModel):
    span_id: str
    shot_id: str
    beat_id: str
    unit_ids: list[str]
    parent_segment_index: int
    start_char: int = Field(ge=0)
    end_char: int = Field(ge=0)
    text: str
    sentence_group_id: str | None = None
    is_phrase_fragment: bool = False
    intent: str
    style: str | None = None
    styledegree: float | None = None
    effective_rate_pct: int
    pitch_st: float
    range_pct: int
    contour: list[tuple[int, float]] = Field(default_factory=list)
    volume_pct: int
    additional_pause_after_ms: int = Field(default=0, ge=0, le=350)
    pronunciation: list[PronunciationAnnotation] = Field(default_factory=list)
    reason: str
    source_field_paths: list[str]


class AudioDirection(_StrictModel):
    schema_version: str = AUDIO_SCHEMA_VERSION
    mode: str = "deterministic"
    source_hashes: dict[str, str]
    voice: str
    locale: str
    base_rate_percent: int = 0
    requested_controls: dict[str, Any]
    applied_controls: dict[str, Any]
    performance_spans: list[PerformanceSpan]
    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_span_ids(self) -> AudioDirection:
        ids = [row.span_id for row in self.performance_spans]
        if len(ids) != len(set(ids)):
            raise ValueError("span_id values must be unique")
        return self


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


def _to_ms(seconds: float) -> int:
    return max(0, int(round(seconds * 1000.0)))


def _split_sentences(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    for match in _SENTENCE_RE.finditer(text):
        start, end = match.span()
        chunk = text[start:end]
        if chunk:
            spans.append((start, end, chunk))
    if not spans and text:
        spans.append((0, len(text), text))
    return spans


def _performance_ranges(
    shot: AudioShotContext, *, phrase_mode: bool
) -> list[tuple[int, int, str, int, bool]]:
    """Split at most once per sentence; never split the canonical spoken quotation."""
    result = []
    for sentence_idx, (start, end, text) in enumerate(
        _split_sentences(shot.narration_text_exact), start=1
    ):
        links = [
            link
            for link in shot.unit_links
            if link.shot_text_end > start and link.shot_text_start < end
        ]
        can_split = (
            phrase_mode
            and len(text.split()) >= 12
            and len({link.parent_segment_index for link in links}) == 1
            and not any(link.kind == "spoken_quote" for link in links)
        )
        boundaries = (
            [
                match.end()
                for match in re.finditer(r"[,;:—–]\s+", text)
                if len(text[: match.end()].split()) >= 5 and len(text[match.end() :].split()) >= 5
            ]
            if can_split
            else []
        )
        if boundaries:
            split = min(boundaries, key=lambda pos: abs(pos - len(text) / 2))
            result.extend(
                [
                    (start, start + split, text[:split], sentence_idx, True),
                    (start + split, end, text[split:], sentence_idx, True),
                ]
            )
        else:
            result.append((start, end, text, sentence_idx, False))
    return result


def _voice_capabilities(voice: str, supplied: dict[str, Any] | None) -> dict[str, Any]:
    voice = _normalize_voice(voice)
    if supplied and supplied.get("voice") == voice:
        return supplied
    return {
        "voice": voice,
        "locale": DEFAULT_LOCALE,
        "styles": ["empathetic", "cheerful", "newscast"] if voice == DEFAULT_VOICE else [],
    }


def _segment_separators(spoken_text: str, segments: list[dict[str, Any]]) -> dict[int, str]:
    separators: dict[int, str] = {}
    cursor = 0
    for idx, seg in enumerate(segments):
        text = str(seg["text"])
        pos = spoken_text.find(text, cursor)
        if pos < 0:
            raise AudioFailed("Canonical spoken_text does not contain segment text in order")
        if idx > 0:
            separators[idx - 1] = spoken_text[cursor:pos]
        cursor = pos + len(text)
    return separators


def _build_shot_text_with_links(
    *,
    shot_id: str,
    unit_ids: list[str],
    units_by_id: dict[str, dict[str, Any]],
    segments: list[dict[str, Any]],
    separators: dict[int, str],
) -> tuple[str, list[AudioUnitLink]]:
    parts: list[str] = []
    links: list[AudioUnitLink] = []
    cursor = 0
    prev_seg: int | None = None
    for unit_id in unit_ids:
        unit = units_by_id.get(unit_id)
        if unit is None:
            raise AudioFailed(f"Shot {shot_id} references unknown unit_id {unit_id}")
        seg_idx = int(unit["parent_segment_index"])
        if seg_idx < 0 or seg_idx >= len(segments):
            raise AudioFailed(f"Unit {unit_id} references invalid parent_segment_index {seg_idx}")
        seg_text = str(segments[seg_idx]["text"])
        start_char = int(unit["start_char"])
        end_char = int(unit["end_char"])
        if not (0 <= start_char <= end_char <= len(seg_text)):
            raise AudioFailed(f"Unit {unit_id} has invalid char range for segment {seg_idx}")
        if prev_seg is not None and seg_idx != prev_seg:
            for gap_idx in range(prev_seg, seg_idx):
                gap = separators.get(gap_idx, "")
                parts.append(gap)
                cursor += len(gap)
        text = str(unit["text"])
        expected = seg_text[start_char:end_char]
        if text != expected:
            raise AudioFailed(f"Unit {unit_id} text does not match canonical segment slice")
        start = cursor
        end = cursor + len(text)
        parts.append(text)
        links.append(
            AudioUnitLink(
                unit_id=unit_id,
                beat_id=str(unit["beat_id"]),
                kind=str(unit["kind"]),
                parent_segment_index=seg_idx,
                start_char=start_char,
                end_char=end_char,
                text=text,
                shot_text_start=start,
                shot_text_end=end,
            )
        )
        cursor = end
        prev_seg = seg_idx
    return "".join(parts), links


def _source_hashes_from_payloads(
    *,
    script_json_bytes: bytes,
    script_context: dict[str, Any],
    script_report: dict[str, Any],
    storyboard_context: dict[str, Any],
    storyboard: dict[str, Any],
    storyboard_report: dict[str, Any] | None,
    source_file_hashes: dict[str, str] | None = None,
) -> dict[str, str]:
    direct = source_file_hashes or {}
    hashes = {
        "script_json_sha256": direct.get("script_json_sha256") or _sha256(script_json_bytes),
        "script_context_sha256": direct.get("script_context_sha256")
        or _sha256(_json_bytes(script_context)),
        "script_report_sha256": direct.get("script_report_sha256")
        or _sha256(_json_bytes(script_report)),
        "storyboard_context_sha256": direct.get("storyboard_context_sha256")
        or _sha256(_json_bytes(storyboard_context)),
        "storyboard_sha256": direct.get("storyboard_sha256") or _sha256(_json_bytes(storyboard)),
    }
    if storyboard_report is not None:
        hashes["storyboard_report_sha256"] = direct.get("storyboard_report_sha256") or _sha256(
            _json_bytes(storyboard_report)
        )
    return hashes


def _build_director_context(
    *,
    script: dict[str, Any],
    script_context: dict[str, Any],
    storyboard: dict[str, Any],
) -> dict[str, Any]:
    assets_by_id = {
        str(row.get("asset_id")): {
            "asset_id": str(row.get("asset_id")),
            "image_prompt": row.get("image_prompt"),
            "continuity_note": row.get("continuity_note"),
        }
        for row in (storyboard.get("assets") or [])
        if row.get("asset_id")
    }
    shots_payload = []
    for row in storyboard.get("shots") or []:
        asset_id = row.get("asset_id")
        shots_payload.append(
            {
                "shot_id": row.get("shot_id"),
                "beat_id": row.get("beat_id"),
                "unit_ids": row.get("unit_ids") or [],
                "asset_id": asset_id,
                "visual_role": row.get("visual_role"),
                "framing": row.get("framing"),
                "motion": row.get("motion"),
                "transition": row.get("transition"),
                "hold_reason": row.get("hold_reason"),
                "timing_estimate": row.get("timing_estimate") or {},
                "verse_overlay": row.get("verse_overlay"),
                "audio_intent": row.get("audio_intent") or {},
                "asset": assets_by_id.get(str(asset_id)),
            }
        )
    return {
        "episode": {
            "title": script.get("title"),
            "central_question": script.get("central_question"),
            "through_line": script.get("through_line"),
            "audience": script.get("audience"),
            "language": script.get("language"),
            "target_seconds": script.get("target_seconds"),
            "editorial_notes": script.get("editorial_notes"),
            "script_context_episode": (script_context.get("episode") or {}),
        },
        "treatment": {
            "concept": (storyboard.get("treatment") or {}).get("concept"),
            "mood": (storyboard.get("treatment") or {}).get("mood"),
            "continuity": (storyboard.get("treatment") or {}).get("continuity"),
            "lighting": (storyboard.get("treatment") or {}).get("lighting"),
            "palette": (storyboard.get("treatment") or {}).get("palette"),
            "editorial_notes": list(storyboard.get("editorial_notes") or []),
        },
        "research": {
            "research_findings": list(script_context.get("research_findings") or []),
            "claim_mappings": list(script_context.get("claim_mappings") or []),
            "evidence_candidates": list(script_context.get("evidence_candidates") or []),
            "graph_context": list(script_context.get("graph_context") or []),
            "supplementary_context": list(script_context.get("supplementary_context") or []),
        },
        "story_beats": list(script.get("story_beats") or []),
        "shots": shots_payload,
    }


def prepare_audio_context(
    *,
    script_json_bytes: bytes,
    script_context: dict[str, Any],
    script_report: dict[str, Any],
    storyboard_context: dict[str, Any],
    storyboard: dict[str, Any],
    storyboard_report: dict[str, Any] | None,
    source: dict[str, Any],
    voice: str = DEFAULT_VOICE,
    locale: str = DEFAULT_LOCALE,
    voice_capabilities: dict[str, Any] | None = None,
    source_file_hashes: dict[str, str] | None = None,
) -> AudioContext:
    voice = _normalize_voice(voice)
    script = json.loads(script_json_bytes)
    script_sha = _sha256(script_json_bytes)
    if str(storyboard_context.get("source", {}).get("source_script_sha256") or "") != script_sha:
        raise AudioFailed(
            "storyboard_context source_script_sha256 does not match script.json bytes"
        )
    script_seq = script.get("canonical_spoken_sequence")
    storyboard_seq = storyboard_context.get("canonical_spoken_sequence")
    if script_seq != storyboard_seq:
        raise AudioFailed("M3/M4 canonical_spoken_sequence mismatch")
    segments = list(script_seq.get("segments") or [])
    spoken_text = str(script_seq.get("spoken_text") or "")
    separators = _segment_separators(spoken_text, segments)

    beats_by_id = {str(row["beat_id"]): row for row in (script.get("story_beats") or [])}
    if not beats_by_id:
        raise AudioFailed("script story_beats is empty")
    units_by_id = {str(row["unit_id"]): row for row in (storyboard_context.get("units") or [])}
    shots = list(storyboard.get("shots") or [])
    if not shots:
        raise AudioFailed("storyboard shots is empty")

    beat_context_rows: list[AudioBeatContext] = []
    for beat_id, row in beats_by_id.items():
        quote_hold_ms = 0
        if isinstance(row.get("quote_reveal"), dict):
            quote_hold_ms = _to_ms(float(row["quote_reveal"].get("desired_hold_seconds") or 0.0))
        beat_context_rows.append(
            AudioBeatContext(
                beat_id=beat_id,
                function=str(row.get("function") or ""),
                purpose=str(row.get("purpose") or ""),
                narration_kind=str(row.get("narration_kind") or ""),
                narration=str(row.get("narration") or ""),
                delivery=str(row.get("audio_intent", {}).get("delivery") or ""),
                visual_family=str(row.get("visual_intent", {}).get("family") or ""),
                visual_mood=str(row.get("visual_intent", {}).get("mood") or ""),
                pause_after_ms=int(row.get("audio_intent", {}).get("pause_after_ms") or 0),
                quote_hold_ms=quote_hold_ms,
                pronunciation_notes=[
                    str(item)
                    for item in (row.get("audio_intent", {}).get("pronunciation_notes") or [])
                ],
            )
        )

    shot_rows: list[AudioShotContext] = []
    quote_hold_seen: set[str] = set()
    for shot in shots:
        shot_id = str(shot["shot_id"])
        beat_id = str(shot["beat_id"])
        beat = beats_by_id.get(beat_id)
        if beat is None:
            raise AudioFailed(f"Shot {shot_id} references unknown beat_id {beat_id}")
        unit_ids = [str(item) for item in (shot.get("unit_ids") or [])]
        if not unit_ids:
            raise AudioFailed(f"Shot {shot_id} has empty unit_ids")
        reconstructed, links = _build_shot_text_with_links(
            shot_id=shot_id,
            unit_ids=unit_ids,
            units_by_id=units_by_id,
            segments=segments,
            separators=separators,
        )
        exact = str(shot.get("narration_text_exact") or "")
        if reconstructed != exact:
            raise AudioFailed(f"Shot {shot_id} narration_text_exact mismatch with unit slices")
        timing = shot.get("timing_estimate") or {}
        speech_seconds = float(timing.get("speech_seconds") or 0.0)
        pause_ms = _to_ms(float(timing.get("pause_seconds") or 0.0))
        quote_hold_ms = _to_ms(float(timing.get("quote_hold_seconds") or 0.0))
        if quote_hold_ms > 0 and beat_id in quote_hold_seen:
            quote_hold_ms = 0
        elif quote_hold_ms > 0:
            quote_hold_seen.add(beat_id)
        extra_hold_ms = _to_ms(float(timing.get("extra_hold_seconds") or 0.0))
        if pause_ms <= 0:
            pause_ms = int(beat.get("audio_intent", {}).get("pause_after_ms") or 0)
        shot_rows.append(
            AudioShotContext(
                shot_id=shot_id,
                beat_id=beat_id,
                unit_ids=unit_ids,
                asset_id=shot.get("asset_id"),
                visual_role=str(shot.get("visual_role") or ""),
                delivery=str(shot.get("audio_intent", {}).get("delivery") or ""),
                mood=str((beat.get("visual_intent") or {}).get("mood") or ""),
                narration_text_exact=exact,
                verse_overlay=shot.get("verse_overlay"),
                speech_seconds_estimate=speech_seconds,
                requested_extra_hold_ms=extra_hold_ms,
                requested_pause_after_ms=pause_ms,
                requested_quote_hold_ms=quote_hold_ms,
                unit_links=links,
                source_field_paths=[
                    f"storyboard.shots[{shot_id}]",
                    f"script.story_beats[{beat_id}]",
                ],
            )
        )

    source_hashes = _source_hashes_from_payloads(
        script_json_bytes=script_json_bytes,
        script_context=script_context,
        script_report=script_report,
        storyboard_context=storyboard_context,
        storyboard=storyboard,
        storyboard_report=storyboard_report,
        source_file_hashes=source_file_hashes,
    )
    source_hashes["canonical_spoken_text_sha256"] = _sha256(spoken_text.encode("utf-8"))
    caps = _voice_capabilities(voice, voice_capabilities)
    return AudioContext(
        source={**source, "voice_capabilities": caps},
        voice=voice,
        locale=locale,
        source_hashes=source_hashes,
        canonical_spoken_sequence=script_seq,
        spoken_text=spoken_text,
        beats=beat_context_rows,
        shots=shot_rows,
        director_context=_build_director_context(
            script=script,
            script_context=script_context,
            storyboard=storyboard,
        ),
        future_soundscape={
            "global": {
                "treatment_soundscape": (storyboard.get("treatment") or {}).get("soundscape"),
                "editorial_notes": list(storyboard.get("editorial_notes") or []),
            },
            "shots": [
                {
                    "shot_id": str(shot.get("shot_id")),
                    "music": str((shot.get("audio_intent") or {}).get("music") or ""),
                    "ambience": str((shot.get("audio_intent") or {}).get("ambience") or ""),
                }
                for shot in shots
            ],
        },
    )


@dataclass(frozen=True)
class _Profile:
    name: str
    style: str | None
    styledegree: float | None
    rate_pct: int
    pitch_st: float
    range_pct: int
    volume_pct: int
    contour: tuple[tuple[int, float], ...]


_PROFILES: dict[str, _Profile] = {
    "hook": _Profile(
        "hook", "empathetic", 1.1, 5, 1.0, 20, 0, ((0, 0.0), (35, 1.0), (75, 0.0), (100, -0.5))
    ),
    "tension": _Profile(
        "tension", "empathetic", 0.9, -2, 0.0, 12, -3, ((0, 0.0), (65, 0.8), (100, -0.3))
    ),
    "context_intro": _Profile("context_intro", None, None, 0, 0.0, 5, 0, tuple()),
    "spoken_quote": _Profile("spoken_quote", None, None, -8, -0.5, -10, -4, tuple()),
    "interpretation": _Profile(
        "interpretation", None, None, 3, 0.0, 12, 0, ((0, 0.0), (60, 0.4), (100, -0.2))
    ),
    "everyday_example": _Profile(
        "everyday_example", "empathetic", 0.8, 3, 0.5, 15, 0, ((0, 0.0), (50, 0.5), (100, -0.1))
    ),
    "closing": _Profile("closing", "empathetic", 0.8, -4, -0.5, 5, -5, ((0, 0.0), (100, -0.8))),
    "neutral_explanatory": _Profile("neutral_explanatory", None, None, 0, 0.0, 8, 0, tuple()),
}


def _parse_pronunciation_notes(
    notes: list[str], text: str, *, exact_words: bool = False
) -> list[PronunciationAnnotation]:
    lower = text.lower()
    out: list[PronunciationAnnotation] = []
    for note in notes:
        raw = str(note).strip()
        if not raw or ":" not in raw:
            continue
        term, alias = raw.split(":", 1)
        term = term.strip()
        alias = alias.strip()
        found = (
            re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, flags=re.IGNORECASE)
            if exact_words
            else term.lower() in lower
        )
        if term and alias and found:
            out.append(PronunciationAnnotation(term=term, alias=alias, source_note=raw))
    return out


class _ReviewedPhoneme(_StrictModel):
    voice: str
    term: str = Field(min_length=1)
    ipa: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1)


def _reviewed_phonemes(voice: str) -> list[_ReviewedPhoneme]:
    # The repo file is an explicit human-reviewed allowlist, not an LLM response.
    raw = json.loads(_REVIEWED_PRONUNCIATIONS_PATH.read_text(encoding="utf-8"))
    return [
        row
        for item in raw["entries"]
        if (row := _ReviewedPhoneme.model_validate(item)).voice == voice
    ]


def _apply_reviewed_phonemes(
    annotations: list[PronunciationAnnotation],
    reviewed: list[_ReviewedPhoneme],
    text: str,
) -> list[PronunciationAnnotation]:
    by_term = {note.term.casefold(): note for note in annotations}
    for row in reviewed:
        if re.search(r"(?<!\w)" + re.escape(row.term) + r"(?!\w)", text, re.IGNORECASE):
            by_term[row.term.casefold()] = PronunciationAnnotation(
                term=row.term,
                alias=row.term,
                phoneme_ipa=row.ipa,
                source_note=f"Reviewed IPA: {row.source}",
            )
    return list(by_term.values())


def _classify_profile(
    *,
    shot: AudioShotContext,
    beat: AudioBeatContext,
    is_first_beat: bool,
    is_last_beat: bool,
    has_spoken_quote: bool,
) -> str:
    if has_spoken_quote:
        return "spoken_quote"
    if is_first_beat or beat.function == "hook":
        return "hook"
    fn = beat.function.lower()
    nk = beat.narration_kind.lower()
    purpose = beat.purpose.lower()
    delivery = f"{beat.delivery} {shot.delivery} {shot.mood}".lower()
    if "contrast" in purpose or "contrast" in fn or "tension" in delivery:
        return "tension"
    if fn in {"context", "verse_reveal"} and "quote" not in delivery:
        return "context_intro"
    if fn in {"interpretation", "nuance"} or "grounded_interpretation" in nk:
        return "interpretation"
    if fn == "example" or "illustrative_example" in nk:
        return "everyday_example"
    if is_last_beat or fn in {"takeaway", "closing", "resolution"}:
        return "closing"
    return "neutral_explanatory"


def _apply_style_support(
    *,
    requested_style: str | None,
    requested_degree: float | None,
    capabilities: dict[str, Any],
    warnings: list[str],
) -> tuple[str | None, float | None]:
    if not requested_style:
        return None, None
    styles = {str(item) for item in (capabilities.get("styles") or [])}
    if requested_style not in styles:
        warnings.append(
            "Voice "
            f"{capabilities.get('voice')} does not advertise style {requested_style}; "
            "style dropped"
        )
        return None, None
    return requested_style, requested_degree


def _clamp(value: int | float, low: int | float, high: int | float) -> int | float:
    return low if value < low else high if value > high else value


def build_audio_direction(
    context: AudioContext,
    *,
    voice_capabilities: dict[str, Any] | None = None,
) -> AudioDirection:
    beats = {row.beat_id: row for row in context.beats}
    caps = _voice_capabilities(
        context.voice, voice_capabilities or context.source.get("voice_capabilities")
    )
    warnings: list[str] = []
    spans: list[PerformanceSpan] = []
    span_index = 1
    first_beat = context.shots[0].beat_id if context.shots else ""
    last_beat = context.shots[-1].beat_id if context.shots else ""
    phrase_mode = context.performance_detail == "phrase"
    reviewed = _reviewed_phonemes(context.voice) if phrase_mode else []
    for shot in context.shots:
        beat = beats[shot.beat_id]
        for start, end, sentence, sentence_idx, is_fragment in _performance_ranges(
            shot, phrase_mode=phrase_mode
        ):
            has_spoken_quote = any(
                link.kind == "spoken_quote"
                for link in shot.unit_links
                if not (link.shot_text_end <= start or link.shot_text_start >= end)
            )
            intent = _classify_profile(
                shot=shot,
                beat=beat,
                is_first_beat=shot.beat_id == first_beat,
                is_last_beat=shot.beat_id == last_beat,
                has_spoken_quote=has_spoken_quote,
            )
            profile = _PROFILES[intent]
            style, styledegree = _apply_style_support(
                requested_style=profile.style,
                requested_degree=profile.styledegree,
                capabilities=caps,
                warnings=warnings,
            )
            rate_pct = int(_clamp(profile.rate_pct, -12, 12))
            pitch_st = float(_clamp(profile.pitch_st, -2.0, 2.0))
            range_pct = int(_clamp(profile.range_pct, -20, 25))
            volume_pct = int(_clamp(profile.volume_pct, -8, 6))
            # A known term may recur beyond the beat that originally introduced it.
            # Prefer the current beat's note; reuse other notes only for an exact spoken term.
            notes = list(beat.pronunciation_notes)
            if phrase_mode:
                notes.extend(
                    note
                    for other in context.beats
                    if other.beat_id != beat.beat_id
                    for note in other.pronunciation_notes
                )
            pronunciation = _parse_pronunciation_notes(notes, sentence, exact_words=phrase_mode)
            if phrase_mode:
                # First occurrence wins, preserving the current beat's explicit direction.
                by_term: dict[str, PronunciationAnnotation] = {}
                for note in pronunciation:
                    by_term.setdefault(note.term.casefold(), note)
                pronunciation = _apply_reviewed_phonemes(list(by_term.values()), reviewed, sentence)
            first_link = next(
                (
                    link
                    for link in shot.unit_links
                    if not (link.shot_text_end <= start or link.shot_text_start >= end)
                ),
                shot.unit_links[0],
            )
            last_link = next(
                (
                    link
                    for link in reversed(shot.unit_links)
                    if not (link.shot_text_end <= start or link.shot_text_start >= end)
                ),
                shot.unit_links[-1],
            )
            local_start = max(start - first_link.shot_text_start, 0)
            local_end = max(end - last_link.shot_text_start, 0)
            spans.append(
                PerformanceSpan(
                    span_id=f"V{span_index:03d}",
                    shot_id=shot.shot_id,
                    beat_id=shot.beat_id,
                    unit_ids=[
                        link.unit_id
                        for link in shot.unit_links
                        if not phrase_mode
                        or (link.shot_text_end > start and link.shot_text_start < end)
                    ],
                    parent_segment_index=first_link.parent_segment_index,
                    start_char=first_link.start_char + local_start,
                    end_char=min(last_link.end_char, last_link.start_char + local_end),
                    text=sentence,
                    sentence_group_id=f"{shot.shot_id}:sentence:{sentence_idx}"
                    if phrase_mode
                    else None,
                    is_phrase_fragment=is_fragment,
                    intent=intent,
                    style=style,
                    styledegree=styledegree,
                    effective_rate_pct=rate_pct,
                    pitch_st=pitch_st,
                    range_pct=range_pct,
                    contour=(
                        []
                        if is_fragment and len(sentence.split()) < 8
                        else [(pct, st) for pct, st in profile.contour]
                    ),
                    volume_pct=volume_pct,
                    additional_pause_after_ms=0,
                    pronunciation=pronunciation,
                    reason=f"profile={intent} from {beat.function}/{beat.purpose}",
                    source_field_paths=[
                        f"script.story_beats[{shot.beat_id}].function",
                        f"script.story_beats[{shot.beat_id}].purpose",
                        f"storyboard.shots[{shot.shot_id}].audio_intent.delivery",
                    ],
                )
            )
            span_index += 1
    return AudioDirection(
        source_hashes=context.source_hashes,
        voice=context.voice,
        locale=context.locale,
        requested_controls={
            "style_support_checked": True,
            "voice_capabilities": caps,
            "base_rate_percent": 0,
            "performance_detail": context.performance_detail,
            "styledegree_bounds": [0.4, 1.7] if phrase_mode else [0.6, 1.4],
        },
        applied_controls={
            "base_rate_percent": 0,
            "styles_applied": sorted({row.style for row in spans if row.style}),
            "styles_dropped": sorted(
                {
                    (_PROFILES[row.intent].style)
                    for row in spans
                    if _PROFILES[row.intent].style and row.style is None
                }
            ),
        },
        performance_spans=spans,
        warnings=warnings,
    )


def _format_rate(rate_pct: int) -> str:
    return f"{rate_pct:+d}%"


def _format_pitch_st(pitch_st: float) -> str:
    return f"{int(pitch_st):+d}st" if pitch_st == int(pitch_st) else f"{pitch_st:+.1f}st"


def _format_contour(points: list[tuple[int, float]]) -> str | None:
    if not points:
        return None
    return " ".join(f"({pct}%,{_format_pitch_st(st)})" for pct, st in points)


def _apply_pronunciation_text(
    parent: ET.Element,
    text: str,
    annotations: list[PronunciationAnnotation],
    *,
    all_occurrences: bool = False,
) -> None:
    if not annotations:
        parent.text = text
        return
    spans: list[tuple[int, int, PronunciationAnnotation]] = []
    for note in sorted(annotations, key=lambda row: len(row.term), reverse=True):
        pattern = re.escape(note.term)
        if all_occurrences:
            pattern = r"(?<!\w)" + pattern + r"(?!\w)"
            matches = re.finditer(pattern, text, flags=re.IGNORECASE)
            spans.extend((match.start(), match.end(), note) for match in matches)
        else:
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if match:
                spans.append((match.start(), match.end(), note))
    spans.sort(key=lambda row: row[0])
    cursor = 0
    first = True
    last_node: ET.Element | None = None
    for start, end, note in spans:
        if start < cursor:
            continue
        literal = text[cursor:start]
        if first:
            parent.text = literal
            first = False
        elif last_node is not None:
            last_node.tail = literal
        # Only an explicitly supplied, reviewed IPA annotation is compiled as a phoneme.
        # Never infer IPA from IAST or ask the LLM to invent phonemes.
        if note.phoneme_ipa:
            sub = ET.SubElement(
                parent, f"{{{SSML_NS}}}phoneme", {"alphabet": "ipa", "ph": note.phoneme_ipa}
            )
        else:
            sub = ET.SubElement(parent, f"{{{SSML_NS}}}sub", {"alias": note.alias})
        sub.text = text[start:end]
        last_node = sub
        cursor = end
    tail = text[cursor:]
    if first:
        parent.text = tail
    elif last_node is not None:
        last_node.tail = tail


def compile_audio_ssml(
    *,
    context: AudioContext,
    direction: AudioDirection,
    include_span_bookmarks: bool = True,
    include_shot_end_bookmarks: bool = True,
) -> tuple[str, list[str]]:
    ET.register_namespace("", SSML_NS)
    ET.register_namespace("mstts", MSTTS_NS)
    speak = ET.Element(
        f"{{{SSML_NS}}}speak", {"version": "1.0", f"{{{XML_NS}}}lang": context.locale}
    )
    voice = ET.SubElement(speak, f"{{{SSML_NS}}}voice", {"name": context.voice or DEFAULT_VOICE})
    warnings: list[str] = []
    spans_by_shot: dict[str, list[PerformanceSpan]] = {}
    for span in direction.performance_spans:
        spans_by_shot.setdefault(span.shot_id, []).append(span)
    seq_segments = list(context.canonical_spoken_sequence.get("segments") or [])
    separators = _segment_separators(context.spoken_text, seq_segments)
    for shot_index, shot in enumerate(context.shots):
        if shot_index > 0:
            prev = context.shots[shot_index - 1]
            prev_seg = prev.unit_links[-1].parent_segment_index
            curr_seg = shot.unit_links[0].parent_segment_index
            if curr_seg != prev_seg:
                gap = "".join(separators.get(idx, "") for idx in range(prev_seg, curr_seg))
                if gap:
                    spacer = ET.SubElement(
                        voice,
                        f"{{{SSML_NS}}}prosody",
                        {"rate": "+0%", "pitch": "+0st", "range": "+0%"},
                    )
                    spacer.text = gap
        shot_spans = spans_by_shot.get(shot.shot_id, [])
        if (not include_span_bookmarks) or (not shot_spans):
            ET.SubElement(voice, f"{{{SSML_NS}}}bookmark", {"mark": f"shot:{shot.shot_id}:start"})
        for span in shot_spans:
            if include_span_bookmarks:
                ET.SubElement(
                    voice, f"{{{SSML_NS}}}bookmark", {"mark": f"span:{span.span_id}:start"}
                )
            parent = voice
            if span.style:
                attrs = {"style": span.style}
                if span.styledegree is not None:
                    attrs["styledegree"] = f"{span.styledegree:.2f}".rstrip("0").rstrip(".")
                parent = ET.SubElement(voice, f"{{{MSTTS_NS}}}express-as", attrs)
            prosody_attrs = {
                "rate": _format_rate(span.effective_rate_pct),
                "pitch": _format_pitch_st(span.pitch_st),
                "range": _format_rate(span.range_pct),
            }
            contour = _format_contour(span.contour)
            if contour:
                prosody_attrs["contour"] = contour
            if span.volume_pct:
                prosody_attrs["volume"] = _format_rate(span.volume_pct)
            prosody = ET.SubElement(parent, f"{{{SSML_NS}}}prosody", prosody_attrs)
            _apply_pronunciation_text(
                prosody,
                span.text,
                span.pronunciation,
                all_occurrences=context.performance_detail == "phrase",
            )
            if include_span_bookmarks:
                ET.SubElement(voice, f"{{{SSML_NS}}}bookmark", {"mark": f"span:{span.span_id}:end"})
            if span.additional_pause_after_ms > 0:
                ET.SubElement(
                    voice, f"{{{SSML_NS}}}break", {"time": f"{span.additional_pause_after_ms}ms"}
                )

        ET.SubElement(voice, f"{{{SSML_NS}}}bookmark", {"mark": f"shot:{shot.shot_id}:speech_end"})
        for hold_ms in (
            shot.requested_pause_after_ms,
            shot.requested_quote_hold_ms,
            shot.requested_extra_hold_ms,
        ):
            if hold_ms > 0:
                ET.SubElement(voice, f"{{{SSML_NS}}}break", {"time": f"{hold_ms}ms"})
        if include_shot_end_bookmarks:
            ET.SubElement(voice, f"{{{SSML_NS}}}bookmark", {"mark": f"shot:{shot.shot_id}:end"})

    xml_text = ET.tostring(speak, encoding="unicode")
    rendered = "".join(ET.fromstring(xml_text).itertext())
    if rendered != context.spoken_text:
        raise AudioFailed("Compiled SSML text content does not match canonical spoken_text exactly")
    return xml_text, warnings


def _ticks_to_samples(offset_ticks: int, sample_rate_hz: int) -> int:
    return int(round((offset_ticks / 10_000_000.0) * sample_rate_hz))


def _timeline_diagnostics() -> dict[str, Any]:
    return {
        "blocking_errors": [],
        "missing_required_start_bookmarks": [],
        "shot_start_marker_fallbacks": [],
        "missing_optional_speech_end_bookmarks": [],
        "missing_optional_end_bookmarks": [],
        "missing_optional_span_markers": [],
        "missing_optional_unit_markers": [],
    }


def build_audio_timeline(
    *,
    context: AudioContext,
    direction: AudioDirection,
    ssml_text: str,
    wav_relative_path: str,
    wav_sha256: str,
    sample_rate_hz: int,
    channels: int,
    sample_width_bytes: int,
    total_samples: int,
    bookmark_events: list[dict[str, Any]],
    word_events: list[dict[str, Any]],
    mode: str,
    synthetic: bool,
) -> dict[str, Any]:
    warnings: list[str] = []
    diagnostics = _timeline_diagnostics()
    blocking_errors: list[str] = diagnostics["blocking_errors"]
    bookmark_samples: dict[str, int] = {}
    for event in bookmark_events:
        mark = str(event.get("mark") or "")
        if not mark:
            continue
        bookmark_samples[mark] = _ticks_to_samples(
            int(event.get("audio_offset_ticks") or 0), sample_rate_hz
        )

    shot_start_markers: dict[str, int] = {}
    first_span_by_shot: dict[str, PerformanceSpan] = {}
    for span in direction.performance_spans:
        first_span_by_shot.setdefault(span.shot_id, span)
    for shot in context.shots:
        marker = f"shot:{shot.shot_id}:start"
        sample = bookmark_samples.get(marker)
        if sample is None:
            first_span = first_span_by_shot.get(shot.shot_id)
            if first_span is not None:
                span_marker = f"span:{first_span.span_id}:start"
                span_sample = bookmark_samples.get(span_marker)
                if span_sample is not None:
                    sample = span_sample
                    diagnostics["shot_start_marker_fallbacks"].append(
                        {
                            "shot_id": shot.shot_id,
                            "fallback_marker": span_marker,
                            "fallback_sample": span_sample,
                        }
                    )
        if sample is None:
            diagnostics["missing_required_start_bookmarks"].append(marker)
        else:
            shot_start_markers[shot.shot_id] = sample

    if diagnostics["missing_required_start_bookmarks"]:
        warnings.append(
            "Missing required start bookmarks: "
            + ", ".join(sorted(diagnostics["missing_required_start_bookmarks"]))
        )
        blocking_errors.extend(
            f"missing_required_start:{marker}"
            for marker in diagnostics["missing_required_start_bookmarks"]
        )
        return {
            "schema_version": AUDIO_SCHEMA_VERSION,
            "status": "incomplete",
            "mode": mode,
            "synthetic": synthetic,
            "source": {
                **context.source,
                "source_hashes": context.source_hashes,
                "voice": context.voice,
                "ssml_sha256": _sha256(ssml_text.encode("utf-8")),
            },
            "audio": {
                "relative_path": wav_relative_path,
                "sha256": wav_sha256,
                "sample_rate_hz": sample_rate_hz,
                "channels": channels,
                "sample_width_bytes": sample_width_bytes,
                "total_samples": total_samples,
                "duration_seconds": round(total_samples / sample_rate_hz, 6),
            },
            "shots": [],
            "units": [],
            "spans": [],
            "words": [],
            "captions_available": False,
            "warnings": warnings,
            "diagnostics": diagnostics,
            "deferred_soundscape": context.future_soundscape,
        }
    if diagnostics["shot_start_marker_fallbacks"]:
        warnings.append("Recovered shot starts from first span-start markers")

    shots: list[dict[str, Any]] = []
    for idx, shot in enumerate(context.shots):
        start_marker_sample = shot_start_markers[shot.shot_id]
        start_sample = 0 if idx == 0 else start_marker_sample
        if idx == 0 and start_marker_sample > 0:
            warnings.append(
                f"Leading silence attached to {shot.shot_id}: "
                f"first measured start marker at sample {start_marker_sample}"
            )
        next_start = (
            shot_start_markers[context.shots[idx + 1].shot_id]
            if idx + 1 < len(context.shots)
            else total_samples
        )
        speech_end_marker = f"shot:{shot.shot_id}:speech_end"
        end_marker = f"shot:{shot.shot_id}:end"
        speech_end_sample = bookmark_samples.get(speech_end_marker)
        end_marker_sample = bookmark_samples.get(end_marker)
        if speech_end_sample is None:
            diagnostics["missing_optional_speech_end_bookmarks"].append(speech_end_marker)
            warnings.append(f"Missing optional speech_end bookmark for shot {shot.shot_id}")
        if end_marker_sample is None:
            diagnostics["missing_optional_end_bookmarks"].append(end_marker)
        shot_row = {
            "shot_id": shot.shot_id,
            "beat_id": shot.beat_id,
            "unit_ids": shot.unit_ids,
            "asset_id": shot.asset_id,
            "verse_overlay": shot.verse_overlay,
            "start_sample": start_sample,
            "start_marker_sample": start_marker_sample,
            "speech_end_sample": speech_end_sample,
            "end_marker_sample": end_marker_sample,
            "end_sample": next_start,
            "duration_seconds": round((next_start - start_sample) / sample_rate_hz, 6),
            "requested_pause_ms": shot.requested_pause_after_ms,
            "requested_quote_hold_ms": shot.requested_quote_hold_ms,
            "requested_extra_hold_ms": shot.requested_extra_hold_ms,
        }
        shots.append(shot_row)

    starts = [row["start_marker_sample"] for row in shots]
    if starts != sorted(starts):
        warnings.append("Shot start markers are not monotonic")
        blocking_errors.append("non_monotonic_start_markers")
    for row in shots:
        if row["start_marker_sample"] < 0 or row["start_marker_sample"] > total_samples:
            warnings.append(f"Shot {row['shot_id']} start marker out of audio bounds")
            blocking_errors.append(f"start_marker_out_of_bounds:{row['shot_id']}")
        if row["end_sample"] < row["start_sample"]:
            warnings.append(f"Shot {row['shot_id']} end precedes start")
            blocking_errors.append(f"end_before_start:{row['shot_id']}")
    if shots:
        if shots[0]["start_sample"] != 0:
            warnings.append("Timeline must begin at sample 0")
            blocking_errors.append("timeline_must_begin_at_zero")
        if shots[-1]["end_sample"] != total_samples:
            warnings.append("Timeline must end at total_samples")
            blocking_errors.append("timeline_must_end_at_total_samples")
    for left, right in zip(shots, shots[1:], strict=False):
        if left["end_sample"] != right["start_sample"]:
            warnings.append(
                f"Non-contiguous coverage between {left['shot_id']} and {right['shot_id']}"
            )
            blocking_errors.append(f"non_contiguous:{left['shot_id']}->{right['shot_id']}")

    units: list[dict[str, Any]] = []
    for shot in context.shots:
        for link in shot.unit_links:
            start_marker = f"unit:{link.unit_id}:start"
            end_marker = f"unit:{link.unit_id}:end"
            start_sample = bookmark_samples.get(start_marker)
            end_sample = bookmark_samples.get(end_marker)
            if start_sample is None or end_sample is None:
                diagnostics["missing_optional_unit_markers"].append(link.unit_id)
                timing_source = "unavailable_no_unit_markers"
                start_sample = None
                end_sample = None
            else:
                timing_source = "bookmark"
            units.append(
                {
                    "unit_id": link.unit_id,
                    "beat_id": link.beat_id,
                    "parent_segment_index": link.parent_segment_index,
                    "start_char": link.start_char,
                    "end_char": link.end_char,
                    "text": link.text,
                    "start_sample": start_sample,
                    "end_sample": end_sample,
                    "timing_source": timing_source,
                    "shot_id": shot.shot_id,
                }
            )
    if diagnostics["missing_optional_unit_markers"]:
        warnings.append("Unit-level timings unavailable: unit bookmarks were not emitted")

    spans: list[dict[str, Any]] = []
    for span in direction.performance_spans:
        start_marker = f"span:{span.span_id}:start"
        end_marker = f"span:{span.span_id}:end"
        start_sample = bookmark_samples.get(start_marker)
        end_sample = bookmark_samples.get(end_marker)
        if start_sample is None or end_sample is None:
            diagnostics["missing_optional_span_markers"].append(span.span_id)
            start_sample = None
            end_sample = None
        spans.append(
            {
                "span_id": span.span_id,
                "shot_id": span.shot_id,
                "beat_id": span.beat_id,
                "text": span.text,
                "start_sample": start_sample,
                "end_sample": end_sample,
            }
        )

    words: list[dict[str, Any]] = []
    sorted_words = sorted(word_events, key=lambda row: int(row.get("audio_offset_ticks") or 0))
    for idx, event in enumerate(sorted_words):
        start_sample = _ticks_to_samples(int(event.get("audio_offset_ticks") or 0), sample_rate_hz)
        duration_ticks = event.get("duration_ticks")
        if duration_ticks is not None:
            end_sample = start_sample + _ticks_to_samples(int(duration_ticks), sample_rate_hz)
            end_source = "measured_duration"
        elif idx + 1 < len(sorted_words):
            end_sample = _ticks_to_samples(
                int(sorted_words[idx + 1].get("audio_offset_ticks") or 0), sample_rate_hz
            )
            end_source = "inferred_next_word"
        else:
            end_sample = start_sample
            end_source = "unknown"
        if context.source.get("speech_model") == "dragon_omni":
            # A duration inferred from the next word must not cross a reading hold.
            owning_shot = next(
                (row for row in shots if row["start_sample"] <= start_sample < row["end_sample"]),
                None,
            )
            if owning_shot and owning_shot["speech_end_sample"] is not None:
                end_sample = min(end_sample, owning_shot["speech_end_sample"])
        shot_id = next(
            (
                row["shot_id"]
                for row in shots
                if row["start_sample"] <= start_sample < row["end_sample"]
            ),
            None,
        )
        unit_id = next(
            (
                row["unit_id"]
                for row in units
                if row["start_sample"] is not None
                and row["end_sample"] is not None
                and row["start_sample"] <= start_sample < row["end_sample"]
            ),
            None,
        )
        words.append(
            {
                "text": str(event.get("text") or ""),
                "text_offset": event.get("text_offset"),
                "word_length": event.get("word_length"),
                "audio_offset_ticks": int(event.get("audio_offset_ticks") or 0),
                "duration_ticks": duration_ticks,
                "start_sample": start_sample,
                "end_sample": end_sample,
                "shot_id": shot_id,
                "unit_id": unit_id,
                "boundary_type": event.get("boundary_type"),
                "end_source": end_source,
            }
        )

    status = "ready" if not blocking_errors else "incomplete"
    return {
        "schema_version": AUDIO_SCHEMA_VERSION,
        "status": status,
        "mode": mode,
        "synthetic": synthetic,
        "source": {
            **context.source,
            "source_hashes": context.source_hashes,
            "voice": context.voice,
            "ssml_sha256": _sha256(ssml_text.encode("utf-8")),
        },
        "audio": {
            "relative_path": wav_relative_path,
            "sha256": wav_sha256,
            "sample_rate_hz": sample_rate_hz,
            "channels": channels,
            "sample_width_bytes": sample_width_bytes,
            "total_samples": total_samples,
            "duration_seconds": round(total_samples / sample_rate_hz, 6),
        },
        "shots": shots,
        "units": units,
        "spans": spans,
        "words": words,
        "captions_available": any((row.get("text") or "").strip() for row in words),
        "warnings": warnings,
        "diagnostics": diagnostics,
        "deferred_soundscape": context.future_soundscape,
    }


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise AudioFailed(f"Expected JSON object in {path}")
    return payload


def _sha256_file(path: Path) -> str:
    return _sha256(path.read_bytes())


def _extract_wav_props(wav_bytes: bytes) -> tuple[int, int, int, int]:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        sample_rate = wav.getframerate()
        channels = wav.getnchannels()
        sample_width = wav.getsampwidth()
        total_samples = wav.getnframes()
    return sample_rate, channels, sample_width, total_samples


def render_audio_markdown(
    *, context: AudioContext, direction: AudioDirection, timeline: dict[str, Any]
) -> str:
    lines = [
        "# M5 Audio Report",
        "",
        f"- Voice: `{context.voice}` ({context.locale})",
        f"- Spans: {len(direction.performance_spans)}",
        f"- Timeline status: `{timeline.get('status')}`",
        "",
        "## Shot pacing",
    ]
    for shot in timeline.get("shots", []):
        lines.append(
            f"- {shot['shot_id']} ({shot['beat_id']}): {shot['duration_seconds']:.3f}s "
            f"(pause={shot['requested_pause_ms']}ms, "
            f"quote_hold={shot['requested_quote_hold_ms']}ms, "
            f"extra_hold={shot['requested_extra_hold_ms']}ms)"
        )
    if timeline.get("warnings"):
        lines.extend(["", "## Warnings"])
        lines.extend(f"- {item}" for item in timeline["warnings"])
    return "\n".join(lines) + "\n"


async def run_audio_pipeline(
    *,
    episode_id: str,
    revision: int,
    script_json_path: Path,
    script_context_path: Path,
    script_report_path: Path,
    storyboard_json_path: Path,
    storyboard_context_path: Path,
    storyboard_report_path: Path,
    synthesizer: SpeechSynthesizer | None = None,
    voice: str | None = None,
    director_mode: str = "deterministic",
    llm: LanguageModel | None = None,
    performance_detail: Literal["sentence", "phrase"] = "sentence",
    speech_model: str = "classic",
    recitation_voice: str | None = None,
    recitation_delivery: str = "solemn",
    recitation_synthesizer: SpeechSynthesizer | None = None,
) -> dict[str, Any]:
    from backend.agents.audio_omni import (
        OMNI_MODEL,
        apply_draft,
        capabilities,
        compile_omni_ssml,
        default_draft,
        direct_omni,
        resolve_voice,
    )
    from backend.providers.azure_speech import OmniShotSynthesizer

    try:
        normalized_voice = resolve_voice(speech_model, voice)
    except ValueError as exc:
        raise AudioFailed(str(exc)) from exc
    omni = speech_model == OMNI_MODEL
    script_json_bytes = await asyncio.to_thread(script_json_path.read_bytes)
    (
        script_context,
        script_report,
        storyboard_context,
        storyboard,
        storyboard_report,
    ) = await asyncio.gather(
        *(
            asyncio.to_thread(_read_json, path)
            for path in (
                script_context_path,
                script_report_path,
                storyboard_context_path,
                storyboard_json_path,
                storyboard_report_path,
            )
        )
    )
    source_hashes = await asyncio.gather(
        *(
            asyncio.to_thread(_sha256_file, path)
            for path in (
                script_json_path,
                script_context_path,
                script_report_path,
                storyboard_json_path,
                storyboard_context_path,
                storyboard_report_path,
            )
        )
    )
    context = prepare_audio_context(
        script_json_bytes=script_json_bytes,
        script_context=script_context,
        script_report=script_report,
        storyboard_context=storyboard_context,
        storyboard=storyboard,
        storyboard_report=storyboard_report,
        source={
            "mode": "artifact",
            "episode_id": episode_id,
            "revision": revision,
            "m3_run_id": storyboard_context.get("source", {}).get("m3_run_id"),
            "m4_run_id": storyboard_context.get("source", {}).get("m4_run_id"),
            "m3_episode_id": storyboard_context.get("source", {}).get("m3_episode_id"),
            "m3_revision": storyboard_context.get("source", {}).get("m3_revision"),
        },
        voice=normalized_voice,
        locale=capabilities(normalized_voice)["locale"] if omni else DEFAULT_LOCALE,
        voice_capabilities=capabilities(normalized_voice) if omni else None,
        source_file_hashes={
            "script_json_sha256": source_hashes[0],
            "script_context_sha256": source_hashes[1],
            "script_report_sha256": source_hashes[2],
            "storyboard_json_sha256": source_hashes[3],
            "storyboard_context_sha256": source_hashes[4],
            "storyboard_report_sha256": source_hashes[5],
            "storyboard_sha256": source_hashes[3],
        },
    )
    context = AudioContext.model_validate(
        {**context.model_dump(), "performance_detail": performance_detail}
    )
    direction = build_audio_direction(context).model_copy(update={"voice": normalized_voice})
    recitation_slots = []
    if recitation_voice is not None:
        if not omni:
            raise AudioFailed("Spoken verse recitation currently requires Dragon Omni narration")
        from backend.agents.verse_recitation import plan_recitations

        try:
            recitation_slots = plan_recitations(
                context, direction, recitation_voice, recitation_delivery
            )
        except ValueError as exc:
            raise AudioFailed(str(exc)) from exc
        if recitation_slots and recitation_synthesizer is None:
            if synthesizer is not None:
                raise AudioFailed("Requested recitation synthesizer unavailable")
            recitation_synthesizer = FakeSpeechSynthesizer(voice=recitation_voice)
        context = context.model_copy(
            update={
                "source": {
                    **context.source,
                    "recitation_voice": recitation_voice,
                    "recitation_delivery": recitation_delivery,
                    "recitation_policy": "verified_displayed_sanskrit_spoken_hindi_proxy",
                }
            }
        )
    if omni:
        context = context.model_copy(
            update={
                "source": {**context.source, "speech_model": speech_model},
            }
        )
        direction = apply_draft(context, direction, default_draft(direction, context))
    direction_report: dict[str, Any] = {
        "mode_requested": director_mode,
        "mode_applied": "deterministic",
        "prompt_version": None,
        "prompt_sha256": None,
        "cache_key": None,
        "cache_hit": False,
        "provider": None,
        "model": None,
        "usage": {"calls": 0, "input_tokens": 0, "output_tokens": 0},
    }
    direction_attempts: list[dict[str, Any]] = []
    if director_mode == "llm":
        if llm is None:
            raise AudioFailed("director_mode=llm requires a configured language model")
        from backend.agents.audio_director import (
            AudioDirectorFailed,
            LLMVoiceDirector,
        )

        director = LLMVoiceDirector()
        try:
            if omni:
                llm_result = await direct_omni(context, direction, llm)
            else:
                llm_result = await director.direct(
                    context=context, base_direction=direction, llm=llm
                )
        except AudioDirectorFailed as exc:
            raise AudioFailed(
                "LLM voice direction failed before synthesis",
                partial_result={
                    "context": context.model_dump(mode="json"),
                    "direction": direction.model_dump(mode="json"),
                    "direction_report": exc.report,
                    "direction_attempts": exc.attempts,
                },
                diagnostics=exc.diagnostics,
            ) from exc
        direction = llm_result.direction.model_copy(update={"voice": normalized_voice})
        direction_report = llm_result.report
        direction_attempts = llm_result.attempts
    ssml_text, ssml_warnings = (
        compile_omni_ssml(context, direction)
        if omni
        else compile_audio_ssml(context=context, direction=direction)
    )
    synth = synthesizer or FakeSpeechSynthesizer(voice=normalized_voice)
    if omni:
        synth = OmniShotSynthesizer(
            synth,
            recitation_delegate=recitation_synthesizer,
            recitation_slots=recitation_slots,
        )
    shot_plans = [
        ShotSynthesisPlan(
            shot_id=shot.shot_id,
            speech_text=shot.narration_text_exact,
            speech_seconds=shot.speech_seconds_estimate,
            pause_seconds=shot.requested_pause_after_ms / 1000.0,
            quote_hold_seconds=shot.requested_quote_hold_ms / 1000.0,
            extra_hold_seconds=shot.requested_extra_hold_ms / 1000.0,
        )
        for shot in context.shots
    ]
    try:
        output = await synth.synthesize(ssml=ssml_text, shot_plans=shot_plans)
    except SpeechSynthesisError as exc:
        raise AudioFailed(
            "Azure Speech synthesis failed",
            partial_result={
                "context": context.model_dump(mode="json"),
                "direction": direction.model_dump(mode="json"),
                "ssml": ssml_text,
                "direction_report": direction_report,
                "direction_attempts": direction_attempts,
            },
            diagnostics={"provider_error": str(exc), "provider_diagnostics": exc.diagnostics},
        ) from exc
    if not output.wav_bytes:
        raise AudioFailed(
            "Speech synthesis returned empty WAV",
            partial_result={
                "context": context.model_dump(mode="json"),
                "direction": direction.model_dump(mode="json"),
                "ssml": ssml_text,
                "direction_report": direction_report,
                "direction_attempts": direction_attempts,
                "speech_events": [row.__dict__ for row in output.events],
            },
        )
    sample_rate, channels, sample_width, total_samples = _extract_wav_props(output.wav_bytes)
    bookmark_events: list[dict[str, Any]] = []
    word_events: list[dict[str, Any]] = []
    serialized_events: list[dict[str, Any]] = []
    for event in output.events:
        row = {
            "event_type": event.event_type,
            "marker_id": event.marker_id,
            "offset_ticks": event.offset_ticks,
            "duration_ticks": event.duration_ticks,
            "text": event.text,
            "text_offset": event.text_offset,
            "word_length": event.word_length,
            "boundary_type": event.boundary_type,
        }
        serialized_events.append(row)
        if event.event_type in {"bookmark", "assembly_boundary"} and event.marker_id:
            bookmark_events.append(
                {"mark": event.marker_id, "audio_offset_ticks": event.offset_ticks}
            )
        elif event.event_type == "word_boundary":
            word_events.append(
                {
                    "text": event.text or "",
                    "text_offset": event.text_offset,
                    "word_length": event.word_length,
                    "audio_offset_ticks": event.offset_ticks,
                    "duration_ticks": event.duration_ticks,
                    "boundary_type": event.boundary_type,
                }
            )
    timeline = build_audio_timeline(
        context=context,
        direction=direction,
        ssml_text=ssml_text,
        wav_relative_path="attempts/audio-01/narration.wav",
        wav_sha256=_sha256(output.wav_bytes),
        sample_rate_hz=sample_rate,
        channels=channels,
        sample_width_bytes=sample_width,
        total_samples=total_samples,
        bookmark_events=bookmark_events,
        word_events=word_events,
        mode="live" if output.provider == "azure-speech" else "offline-fixture",
        synthetic=output.provider != "azure-speech",
    )
    if omni:
        timeline["source"]["timing_boundary_source"] = "measured_pcm_assembly"
    if recitation_voice is not None:
        timeline["recitations"] = output.recitations
        if len(output.recitations) != len(recitation_slots):
            raise AudioFailed("Missing requested measured verse recitation")
        for rec in output.recitations:
            shot = next(s for s in timeline["shots"] if s["shot_id"] == rec["shot_id"])
            if (
                not shot["start_sample"]
                <= rec["start_sample"]
                < rec["end_sample"]
                <= shot["end_sample"]
            ):
                raise AudioFailed("Measured verse recitation outside its owning shot")
            for word in timeline["words"]:
                if word["start_sample"] < rec["start_sample"] < word["end_sample"]:
                    if word["end_source"] != "inferred_next_word":
                        raise AudioFailed("Measured English word overlaps recitation")
                    word["end_sample"] = rec["start_sample"]
                if rec["start_sample"] <= word["start_sample"] < rec["end_sample"]:
                    raise AudioFailed("English word emitted during recitation")
    if ssml_warnings:
        timeline["warnings"] = sorted(set(list(timeline.get("warnings") or []) + ssml_warnings))
    if timeline.get("status") != "ready":
        raise AudioFailed(
            "Audio timeline validation failed",
            partial_result={
                "context": context.model_dump(mode="json"),
                "direction": direction.model_dump(mode="json"),
                "ssml": ssml_text,
                "direction_report": direction_report,
                "direction_attempts": direction_attempts,
                "wav_bytes": output.wav_bytes,
                "speech_events": serialized_events,
                "timeline": timeline,
            },
            diagnostics={"timeline_diagnostics": timeline.get("diagnostics")},
        )
    if output.provider == "azure-speech" and timeline.get("synthetic"):
        raise AudioFailed(
            "Live synthesis produced synthetic timeline",
            partial_result={
                "context": context.model_dump(mode="json"),
                "direction": direction.model_dump(mode="json"),
                "ssml": ssml_text,
                "direction_report": direction_report,
                "direction_attempts": direction_attempts,
                "wav_bytes": output.wav_bytes,
                "speech_events": serialized_events,
                "timeline": timeline,
            },
        )
    return {
        "context": context.model_dump(mode="json"),
        "direction": direction.model_dump(mode="json"),
        "direction_report": direction_report,
        "direction_attempts": direction_attempts,
        "ssml": ssml_text,
        "wav_bytes": output.wav_bytes,
        "speech_events": serialized_events,
        "timeline": timeline,
    }


async def persist_audio_result(
    store: ArtifactStore,
    *,
    episode_id: str,
    revision: int,
    attempt: int,
    result: dict[str, Any],
    run_metadata: dict[str, Any] | None = None,
) -> dict[str, str]:
    base = ("attempts", f"audio-{attempt:02d}")
    keys = {
        "audio_context": revision_key(episode_id, revision, *base, "audio_context.json"),
        "audio_direction": revision_key(episode_id, revision, *base, "audio_direction.json"),
        "audio_direction_report": revision_key(
            episode_id, revision, *base, "audio_direction_report.json"
        ),
        "audio_direction_attempts": revision_key(
            episode_id, revision, *base, "audio_direction_attempts.json"
        ),
        "narration_ssml": revision_key(episode_id, revision, *base, "narration.ssml"),
        "narration_wav": revision_key(episode_id, revision, *base, "narration.wav"),
        "speech_events": revision_key(episode_id, revision, *base, "speech_events.json"),
        "audio_timeline": revision_key(episode_id, revision, *base, "audio_timeline.json"),
        "audio_report": revision_key(episode_id, revision, *base, "audio_report.json"),
        "audio_markdown": revision_key(episode_id, revision, *base, "audio.md"),
        "audio_attempts": revision_key(episode_id, revision, *base, "audio_attempts.json"),
    }
    context = AudioContext.model_validate(result["context"])
    direction = AudioDirection.model_validate(result["direction"])
    timeline = result["timeline"]
    await put_json(store, keys["audio_context"], context.model_dump(mode="json"))
    await put_json(store, keys["audio_direction"], direction.model_dump(mode="json"))
    await put_json(
        store,
        keys["audio_direction_report"],
        result.get("direction_report") or {"mode_applied": direction.mode},
    )
    await put_json(
        store,
        keys["audio_direction_attempts"],
        {"attempts": result.get("direction_attempts") or []},
    )
    await store.put_bytes(
        keys["narration_ssml"],
        (str(result["ssml"]).rstrip() + "\n").encode("utf-8"),
        content_type="application/ssml+xml",
    )
    await store.put_bytes(keys["narration_wav"], result["wav_bytes"], content_type="audio/wav")
    # Preserve isolated exact verse clips as diagnostics, without a second synthesis.
    for index, rec in enumerate(timeline.get("recitations") or [], 1):
        with wave.open(io.BytesIO(result["wav_bytes"]), "rb") as original:
            original.setpos(rec["start_sample"])
            raw = original.readframes(rec["end_sample"] - rec["start_sample"])
            if _sha256(raw) != rec["pcm_sha256"]:
                raise AudioFailed("Recitation clip digest mismatch before persistence")
            with io.BytesIO() as buf:
                with wave.open(buf, "wb") as clip:
                    clip.setparams(original.getparams())
                    clip.writeframes(raw)
                data = buf.getvalue()
        name = f"recitation-{index:02d}"
        keys[name + "_wav"] = revision_key(episode_id, revision, *base, name + ".wav")
        keys[name + "_ssml"] = revision_key(episode_id, revision, *base, name + ".ssml")
        await store.put_bytes(keys[name + "_wav"], data, content_type="audio/wav")
        await store.put_bytes(
            keys[name + "_ssml"], rec["ssml"].encode("utf-8"), content_type="application/ssml+xml"
        )
    await put_json(store, keys["speech_events"], {"events": result.get("speech_events") or []})
    await put_json(store, keys["audio_timeline"], timeline)
    await store.put_bytes(
        keys["audio_markdown"],
        render_audio_markdown(context=context, direction=direction, timeline=timeline).encode(
            "utf-8"
        ),
        content_type="text/markdown",
    )
    warnings = sorted(set(direction.warnings + list(timeline.get("warnings") or [])))
    status = "ready" if timeline.get("status") == "ready" else "incomplete"
    if (
        run_metadata
        and run_metadata.get("live")
        and (timeline.get("synthetic") or not result.get("wav_bytes"))
    ):
        status = "incomplete"
    await put_json(
        store, keys["audio_attempts"], {"attempts": [{"attempt": attempt, "status": status}]}
    )
    await put_json(
        store,
        keys["audio_report"],
        {
            "written_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "schema_version": AUDIO_SCHEMA_VERSION,
            "status": status,
            "voice": direction.voice,
            "shot_count": len(timeline.get("shots") or []),
            "recitation_count": len(timeline.get("recitations") or []),
            "duration_seconds": timeline.get("audio", {}).get("duration_seconds"),
            "source_hashes": context.source_hashes,
            "warnings": warnings,
            "run_metadata": run_metadata or {},
        },
    )
    return keys


async def persist_audio_failure(
    store: ArtifactStore,
    *,
    episode_id: str,
    revision: int,
    attempt: int,
    partial_result: dict[str, Any],
    error_message: str,
    diagnostics: dict[str, Any] | None = None,
    run_metadata: dict[str, Any] | None = None,
) -> dict[str, str]:
    base = ("attempts", f"audio-{attempt:02d}")
    keys: dict[str, str] = {}
    if isinstance(partial_result.get("context"), dict):
        keys["audio_context"] = revision_key(episode_id, revision, *base, "audio_context.json")
        await put_json(store, keys["audio_context"], partial_result["context"])
    if isinstance(partial_result.get("direction"), dict):
        keys["audio_direction"] = revision_key(episode_id, revision, *base, "audio_direction.json")
        await put_json(store, keys["audio_direction"], partial_result["direction"])
    if isinstance(partial_result.get("direction_report"), dict):
        keys["audio_direction_report"] = revision_key(
            episode_id, revision, *base, "audio_direction_report.json"
        )
        await put_json(store, keys["audio_direction_report"], partial_result["direction_report"])
    if isinstance(partial_result.get("direction_attempts"), list):
        keys["audio_direction_attempts"] = revision_key(
            episode_id, revision, *base, "audio_direction_attempts.json"
        )
        await put_json(
            store,
            keys["audio_direction_attempts"],
            {"attempts": partial_result["direction_attempts"]},
        )
    if isinstance(partial_result.get("ssml"), str):
        keys["narration_ssml"] = revision_key(episode_id, revision, *base, "narration.ssml")
        await store.put_bytes(
            keys["narration_ssml"],
            (partial_result["ssml"].rstrip() + "\n").encode("utf-8"),
            content_type="application/ssml+xml",
        )
    if isinstance(partial_result.get("wav_bytes"), bytes):
        keys["narration_wav"] = revision_key(episode_id, revision, *base, "narration.wav")
        await store.put_bytes(
            keys["narration_wav"], partial_result["wav_bytes"], content_type="audio/wav"
        )
    if isinstance(partial_result.get("speech_events"), list):
        keys["speech_events"] = revision_key(episode_id, revision, *base, "speech_events.json")
        await put_json(store, keys["speech_events"], {"events": partial_result["speech_events"]})
    if isinstance(partial_result.get("timeline"), dict):
        keys["audio_timeline"] = revision_key(episode_id, revision, *base, "audio_timeline.json")
        await put_json(store, keys["audio_timeline"], partial_result["timeline"])
    keys["audio_diagnostics"] = revision_key(episode_id, revision, *base, "audio_diagnostics.json")
    keys["audio_report"] = revision_key(episode_id, revision, *base, "audio_report.json")
    keys["audio_attempts"] = revision_key(episode_id, revision, *base, "audio_attempts.json")
    await put_json(
        store,
        keys["audio_diagnostics"],
        {
            "written_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "error": error_message,
            "diagnostics": diagnostics or {},
        },
    )
    await put_json(
        store,
        keys["audio_attempts"],
        {"attempts": [{"attempt": attempt, "status": "failed", "error": error_message}]},
    )
    await put_json(
        store,
        keys["audio_report"],
        {
            "written_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "schema_version": AUDIO_SCHEMA_VERSION,
            "status": "failed",
            "error": error_message,
            "diagnostics": diagnostics or {},
            "run_metadata": run_metadata or {},
        },
    )
    return keys
