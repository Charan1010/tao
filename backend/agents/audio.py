"""M5 narration context, expressive direction, SSML compilation and measured timeline."""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.storage.interface import ArtifactStore, put_json, revision_key

SSML_NS = "http://www.w3.org/2001/10/synthesis"
MSTTS_NS = "https://www.w3.org/2001/mstts"
XML_NS = "http://www.w3.org/XML/1998/namespace"
DEFAULT_VOICE = "en-IN-NeerjaNeural"
DEFAULT_LOCALE = "en-IN"
_SENTENCE_RE = re.compile(r".+?(?:[.!?](?:\s+|$)|$)", re.DOTALL)


class AudioFailed(Exception):
    """Audio context/direction synthesis failed deterministically."""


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
    schema_version: str = "1"
    source: dict[str, Any]
    voice: str
    locale: str
    source_hashes: dict[str, str]
    canonical_spoken_sequence: dict[str, Any]
    spoken_text: str
    beats: list[AudioBeatContext]
    shots: list[AudioShotContext]
    future_soundscape: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)


class PronunciationAnnotation(_StrictModel):
    term: str
    alias: str
    source_note: str


class PerformanceSpan(_StrictModel):
    span_id: str
    shot_id: str
    beat_id: str
    unit_ids: list[str]
    parent_segment_index: int
    start_char: int = Field(ge=0)
    end_char: int = Field(ge=0)
    text: str
    intent: str
    style: str | None = None
    styledegree: float | None = None
    effective_rate_pct: int
    pitch_st: float
    range_pct: int
    contour: list[tuple[int, float]] = Field(default_factory=list)
    volume_pct: int
    pronunciation: list[PronunciationAnnotation] = Field(default_factory=list)
    reason: str
    source_field_paths: list[str]


class AudioDirection(_StrictModel):
    schema_version: str = "1"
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
        if not chunk:
            continue
        spans.append((start, end, chunk))
    if not spans and text:
        spans.append((0, len(text), text))
    return spans


def _voice_capabilities(voice: str, supplied: dict[str, Any] | None) -> dict[str, Any]:
    if supplied and supplied.get("voice") == voice:
        return supplied
    defaults = {
        "voice": voice,
        "locale": DEFAULT_LOCALE,
        "styles": ["empathetic", "cheerful", "newscast"] if voice == DEFAULT_VOICE else [],
    }
    return defaults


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
) -> AudioContext:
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
        quote_reveal = row.get("quote_reveal")
        if isinstance(quote_reveal, dict):
            quote_hold_ms = _to_ms(float(quote_reveal.get("desired_hold_seconds") or 0.0))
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
        quote_hold_ms = _to_ms(
            float((beat.get("quote_reveal") or {}).get("desired_hold_seconds") or 0.0)
        )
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
                requested_extra_hold_ms=_to_ms(float(shot.get("extra_hold_seconds") or 0.0)),
                requested_pause_after_ms=int(
                    beat.get("audio_intent", {}).get("pause_after_ms") or 0
                ),
                requested_quote_hold_ms=quote_hold_ms,
                unit_links=links,
                source_field_paths=[
                    f"storyboard.shots[{shot_id}]",
                    f"script.story_beats[{beat_id}]",
                ],
            )
        )

    source_hashes = {
        "script_json_sha256": script_sha,
        "script_context_sha256": _sha256(_json_bytes(script_context)),
        "script_report_sha256": _sha256(_json_bytes(script_report)),
        "storyboard_context_sha256": _sha256(_json_bytes(storyboard_context)),
        "storyboard_sha256": _sha256(_json_bytes(storyboard)),
    }
    if storyboard_report is not None:
        source_hashes["storyboard_report_sha256"] = _sha256(_json_bytes(storyboard_report))
    source_hashes["canonical_spoken_text_sha256"] = _sha256(spoken_text.encode("utf-8"))

    caps = _voice_capabilities(voice, voice_capabilities)
    return AudioContext(
        source={
            **source,
            "voice_capabilities": caps,
        },
        voice=voice,
        locale=locale,
        source_hashes=source_hashes,
        canonical_spoken_sequence=script_seq,
        spoken_text=spoken_text,
        beats=beat_context_rows,
        shots=shot_rows,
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
        "hook",
        "empathetic",
        1.1,
        5,
        1.0,
        20,
        0,
        ((0, 0.0), (35, 1.0), (75, 0.0), (100, -0.5)),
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


def _parse_pronunciation_notes(notes: list[str], text: str) -> list[PronunciationAnnotation]:
    lower = text.lower()
    out: list[PronunciationAnnotation] = []
    for note in notes:
        raw = str(note).strip()
        if not raw or ":" not in raw:
            continue
        term, alias = raw.split(":", 1)
        term = term.strip()
        alias = alias.strip()
        if not term or not alias:
            continue
        if term.lower() in lower:
            out.append(PronunciationAnnotation(term=term, alias=alias, source_note=raw))
    return out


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
            f"Voice {capabilities.get('voice')} does not advertise "
            f"style {requested_style}; style dropped"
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
    for shot in context.shots:
        beat = beats[shot.beat_id]
        sentence_rows = _split_sentences(shot.narration_text_exact)
        for start, end, sentence in sentence_rows:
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
            if rate_pct != profile.rate_pct:
                warnings.append(f"Rate for {intent} clamped from {profile.rate_pct} to {rate_pct}")
            pronunciation = _parse_pronunciation_notes(beat.pronunciation_notes, sentence)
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
            span = PerformanceSpan(
                span_id=f"V{span_index:03d}",
                shot_id=shot.shot_id,
                beat_id=shot.beat_id,
                unit_ids=[link.unit_id for link in shot.unit_links],
                parent_segment_index=first_link.parent_segment_index,
                start_char=first_link.start_char + local_start,
                end_char=min(last_link.end_char, last_link.start_char + local_end),
                text=sentence,
                intent=intent,
                style=style,
                styledegree=styledegree,
                effective_rate_pct=rate_pct,
                pitch_st=pitch_st,
                range_pct=range_pct,
                contour=[(pct, st) for pct, st in profile.contour],
                volume_pct=volume_pct,
                pronunciation=pronunciation,
                reason=(
                    f"profile={intent} from canonical kind/beat function "
                    f"{beat.function} + purpose {beat.purpose}"
                ),
                source_field_paths=[
                    f"script.story_beats[{shot.beat_id}].function",
                    f"script.story_beats[{shot.beat_id}].purpose",
                    f"storyboard.shots[{shot.shot_id}].audio_intent.delivery",
                ],
            )
            spans.append(span)
            span_index += 1
    return AudioDirection(
        source_hashes=context.source_hashes,
        voice=context.voice,
        locale=context.locale,
        requested_controls={
            "style_support_checked": True,
            "voice_capabilities": caps,
            "base_rate_percent": 0,
        },
        applied_controls={
            "base_rate_percent": 0,
            "styles_applied": sorted({span.style for span in spans if span.style}),
            "styles_dropped": sorted(
                {
                    _PROFILES[span.intent].style
                    for span in spans
                    if _PROFILES[span.intent].style and span.style is None
                }
            ),
        },
        performance_spans=spans,
        warnings=warnings,
    )


def _format_rate(rate_pct: int) -> str:
    return f"{rate_pct:+d}%"


def _format_pitch_st(pitch_st: float) -> str:
    if pitch_st == int(pitch_st):
        return f"{int(pitch_st):+d}st"
    return f"{pitch_st:+.1f}st"


def _format_contour(points: list[tuple[int, float]]) -> str | None:
    if not points:
        return None
    return " ".join(f"({pct}%,{_format_pitch_st(st)})" for pct, st in points)


def _apply_pronunciation_text(
    parent: ET.Element, text: str, annotations: list[PronunciationAnnotation]
) -> None:
    if not annotations:
        parent.text = text
        return
    spans: list[tuple[int, int, PronunciationAnnotation]] = []
    for note in sorted(annotations, key=lambda row: len(row.term), reverse=True):
        pattern = re.compile(re.escape(note.term), re.IGNORECASE)
        match = pattern.search(text)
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
        sub = ET.SubElement(parent, "sub", {"alias": note.alias})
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
) -> tuple[str, list[str]]:
    ET.register_namespace("", SSML_NS)
    ET.register_namespace("mstts", MSTTS_NS)
    speak = ET.Element(
        f"{{{SSML_NS}}}speak",
        {
            "version": "1.0",
            f"{{{XML_NS}}}lang": context.locale,
        },
    )
    voice = ET.SubElement(speak, f"{{{SSML_NS}}}voice", {"name": context.voice or DEFAULT_VOICE})
    warnings: list[str] = []
    spans_by_shot: dict[str, list[PerformanceSpan]] = {}
    for span in direction.performance_spans:
        spans_by_shot.setdefault(span.shot_id, []).append(span)
    beat_to_last_shot: dict[str, str] = {}
    beat_max_extra_hold: dict[str, int] = {}
    for shot in context.shots:
        beat_to_last_shot[shot.beat_id] = shot.shot_id
        beat_max_extra_hold[shot.beat_id] = max(
            beat_max_extra_hold.get(shot.beat_id, 0), shot.requested_extra_hold_ms
        )
    seq_segments = list(context.canonical_spoken_sequence.get("segments") or [])
    separators = _segment_separators(context.spoken_text, seq_segments)
    quote_hold_applied: set[str] = set()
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
        ET.SubElement(voice, f"{{{SSML_NS}}}bookmark", {"mark": f"shot:{shot.shot_id}:start"})
        for span in spans_by_shot.get(shot.shot_id, []):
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
            _apply_pronunciation_text(prosody, span.text, span.pronunciation)
            if include_span_bookmarks:
                ET.SubElement(voice, f"{{{SSML_NS}}}bookmark", {"mark": f"span:{span.span_id}:end"})

        if shot.requested_extra_hold_ms > 0:
            ET.SubElement(
                voice, f"{{{SSML_NS}}}break", {"time": f"{shot.requested_extra_hold_ms}ms"}
            )
        if (
            beat_to_last_shot.get(shot.beat_id) == shot.shot_id
            and shot.requested_pause_after_ms > 0
        ):
            ET.SubElement(
                voice, f"{{{SSML_NS}}}break", {"time": f"{shot.requested_pause_after_ms}ms"}
            )
        if (
            shot.requested_quote_hold_ms > 0
            and beat_to_last_shot.get(shot.beat_id) == shot.shot_id
            and shot.beat_id not in quote_hold_applied
            and beat_max_extra_hold.get(shot.beat_id, 0) < shot.requested_quote_hold_ms
            and shot.requested_extra_hold_ms < shot.requested_quote_hold_ms
        ):
            ET.SubElement(
                voice, f"{{{SSML_NS}}}break", {"time": f"{shot.requested_quote_hold_ms}ms"}
            )
            quote_hold_applied.add(shot.beat_id)
        ET.SubElement(voice, f"{{{SSML_NS}}}bookmark", {"mark": f"shot:{shot.shot_id}:end"})
    xml_text = ET.tostring(speak, encoding="unicode")
    rendered = "".join(ET.fromstring(xml_text).itertext())
    if rendered != context.spoken_text:
        raise AudioFailed("Compiled SSML text content does not match canonical spoken_text exactly")
    for shot in context.shots:
        if f"shot:{shot.shot_id}:start" not in xml_text:
            warnings.append(f"Missing shot start marker for {shot.shot_id}")
    return xml_text, warnings


def _ticks_to_samples(offset_ticks: int, sample_rate_hz: int) -> int:
    return int(round((offset_ticks / 10_000_000.0) * sample_rate_hz))


def build_audio_timeline(
    *,
    context: AudioContext,
    ssml_text: str,
    wav_relative_path: str,
    wav_sha256: str,
    sample_rate_hz: int,
    channels: int,
    sample_width_bytes: int,
    total_samples: int,
    bookmark_events: list[dict[str, Any]],
    word_events: list[dict[str, Any]],
    mode: str = "offline-fixture",
    synthetic: bool = True,
) -> dict[str, Any]:
    warnings: list[str] = []
    bookmark_samples: dict[str, int] = {}
    for event in bookmark_events:
        mark = str(event.get("mark") or "")
        ticks = int(event.get("audio_offset_ticks") or 0)
        bookmark_samples[mark] = _ticks_to_samples(ticks, sample_rate_hz)
    shot_starts: dict[str, int] = {}
    status = "ready"
    for shot in context.shots:
        mark = f"shot:{shot.shot_id}:start"
        if mark not in bookmark_samples:
            warnings.append(f"Missing required bookmark {mark}")
            status = "incomplete"
            continue
        shot_starts[shot.shot_id] = bookmark_samples[mark]
    ordered_starts = [shot_starts.get(shot.shot_id) for shot in context.shots]
    if ordered_starts and ordered_starts[0] not in {0, None}:
        warnings.append("First shot does not start at sample 0")
        status = "incomplete"

    shot_rows: list[dict[str, Any]] = []
    for idx, shot in enumerate(context.shots):
        start = shot_starts.get(shot.shot_id)
        next_start = None
        for probe in context.shots[idx + 1 :]:
            if probe.shot_id in shot_starts:
                next_start = shot_starts[probe.shot_id]
                break
        end = next_start if next_start is not None else total_samples
        if start is None:
            start = 0 if not shot_rows else shot_rows[-1]["end_sample"]
        if end < start:
            warnings.append(f"Shot {shot.shot_id} has invalid range ({start}, {end})")
            status = "incomplete"
            end = start
        shot_rows.append(
            {
                "shot_id": shot.shot_id,
                "beat_id": shot.beat_id,
                "unit_ids": shot.unit_ids,
                "asset_id": shot.asset_id,
                "start_sample": start,
                "end_sample": end,
                "speech_end_sample": bookmark_samples.get(f"shot:{shot.shot_id}:end"),
                "duration_seconds": round((end - start) / sample_rate_hz, 6),
                "requested_pause_ms": shot.requested_pause_after_ms,
                "requested_quote_hold_ms": shot.requested_quote_hold_ms,
                "requested_extra_hold_ms": shot.requested_extra_hold_ms,
                "verse_overlay": None,
            }
        )

    unit_rows: list[dict[str, Any]] = []
    for shot in context.shots:
        for link in shot.unit_links:
            start_mark = f"unit:{link.unit_id}:start"
            end_mark = f"unit:{link.unit_id}:end"
            unit_start = bookmark_samples.get(start_mark)
            unit_end = bookmark_samples.get(end_mark)
            if unit_start is None or unit_end is None:
                warnings.append(f"Optional unit timing missing for {link.unit_id}")
            unit_rows.append(
                {
                    "unit_id": link.unit_id,
                    "beat_id": link.beat_id,
                    "parent_segment_index": link.parent_segment_index,
                    "start_char": link.start_char,
                    "end_char": link.end_char,
                    "text": link.text,
                    "start_sample": unit_start,
                    "end_sample": unit_end,
                    "timing_source": (
                        "bookmark" if unit_start is not None and unit_end is not None else "unknown"
                    ),
                }
            )

    words: list[dict[str, Any]] = []
    mapped_word_events = sorted(
        word_events, key=lambda row: int(row.get("audio_offset_ticks") or 0)
    )
    for idx, evt in enumerate(mapped_word_events):
        start = _ticks_to_samples(int(evt.get("audio_offset_ticks") or 0), sample_rate_hz)
        dur_ticks = evt.get("duration_ticks")
        if dur_ticks is not None:
            end = start + _ticks_to_samples(int(dur_ticks), sample_rate_hz)
            end_source = "measured_duration"
        else:
            if idx + 1 < len(mapped_word_events):
                end = _ticks_to_samples(
                    int(mapped_word_events[idx + 1].get("audio_offset_ticks") or 0),
                    sample_rate_hz,
                )
                end_source = "inferred_next_word"
            else:
                end = start
                end_source = "unknown"
        shot_id = None
        unit_id = None
        for row in shot_rows:
            if row["start_sample"] <= start < row["end_sample"]:
                shot_id = row["shot_id"]
                break
        for row in unit_rows:
            u_start = row.get("start_sample")
            u_end = row.get("end_sample")
            if u_start is not None and u_end is not None and u_start <= start < u_end:
                unit_id = row["unit_id"]
                break
        words.append(
            {
                "text": str(evt.get("text") or ""),
                "text_offset": evt.get("text_offset"),
                "word_length": evt.get("word_length"),
                "audio_offset_ticks": int(evt.get("audio_offset_ticks") or 0),
                "duration_ticks": dur_ticks,
                "start_sample": start,
                "end_sample": end,
                "shot_id": shot_id,
                "unit_id": unit_id,
                "boundary_type": evt.get("boundary_type"),
                "end_source": end_source,
            }
        )

    if shot_rows:
        if shot_rows[0]["start_sample"] != 0:
            status = "incomplete"
        if shot_rows[-1]["end_sample"] != total_samples:
            status = "incomplete"
            warnings.append("Shot coverage does not end at total_samples")
    return {
        "schema_version": "1",
        "mode": mode,
        "synthetic": synthetic,
        "status": status,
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
        "shots": shot_rows,
        "units": unit_rows,
        "words": words,
        "captions_available": bool(words),
        "warnings": warnings,
        "deferred_soundscape": context.future_soundscape,
    }


def render_audio_markdown(
    *,
    context: AudioContext,
    direction: AudioDirection,
    timeline: dict[str, Any],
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
            f"- {shot['shot_id']} ({shot['beat_id']}): "
            f"{shot['duration_seconds']:.3f}s, pause={shot['requested_pause_ms']}ms, "
            f"extra_hold={shot['requested_extra_hold_ms']}ms"
        )
    if timeline.get("warnings"):
        lines.extend(["", "## Warnings"])
        lines.extend(f"- {item}" for item in timeline["warnings"])
    return "\n".join(lines) + "\n"


async def persist_audio_result(
    store: ArtifactStore,
    episode_id: str,
    revision: int,
    attempt: int,
    *,
    context: AudioContext,
    direction: AudioDirection,
    ssml_text: str,
    timeline: dict[str, Any],
    speech_events: dict[str, Any],
    run_metadata: dict[str, Any],
) -> dict[str, str]:
    attempt_key = f"audio-{attempt:02d}"
    base = ("attempts", attempt_key)
    keys = {
        "audio_context": revision_key(episode_id, revision, *base, "audio_context.json"),
        "audio_direction": revision_key(episode_id, revision, *base, "audio_direction.json"),
        "narration_ssml": revision_key(episode_id, revision, *base, "narration.ssml"),
        "audio_timeline": revision_key(episode_id, revision, *base, "audio_timeline.json"),
        "speech_events": revision_key(episode_id, revision, *base, "speech_events.json"),
        "audio_report": revision_key(episode_id, revision, *base, "audio_report.json"),
        "audio_markdown": revision_key(episode_id, revision, *base, "audio.md"),
        "audio_attempts": revision_key(episode_id, revision, "attempts", "audio_attempts.json"),
    }
    await put_json(store, keys["audio_context"], context.model_dump(mode="json"))
    await put_json(store, keys["audio_direction"], direction.model_dump(mode="json"))
    await store.put_bytes(
        keys["narration_ssml"],
        (ssml_text.rstrip() + "\n").encode("utf-8"),
        content_type="application/ssml+xml",
    )
    await put_json(store, keys["audio_timeline"], timeline)
    await put_json(store, keys["speech_events"], speech_events)
    report = {
        "status": timeline.get("status"),
        "voice": context.voice,
        "attempt": attempt,
        "spans": len(direction.performance_spans),
        "warnings": sorted(set(direction.warnings + list(timeline.get("warnings") or []))),
        "run_metadata": run_metadata,
        "source_hashes": context.source_hashes,
    }
    await put_json(store, keys["audio_report"], report)
    markdown = render_audio_markdown(context=context, direction=direction, timeline=timeline)
    await store.put_bytes(
        keys["audio_markdown"], markdown.encode("utf-8"), content_type="text/markdown"
    )
    await put_json(
        store,
        keys["audio_attempts"],
        {
            "attempts": [
                {
                    "attempt": attempt,
                    "status": timeline.get("status"),
                    "warnings": report["warnings"],
                }
            ]
        },
    )
    return keys
