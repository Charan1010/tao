"""Optional spoken, source-verified verse clips; Hindi is a pronunciation proxy."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.agents.audio import AudioContext, AudioDirection

DEFAULT_VERSE_VOICE = "hi-IN-MadhurNeural"
VERSE_VOICES = (
    DEFAULT_VERSE_VOICE,
    "hi-IN-AaravNeural",
    "hi-IN-ArjunNeural",
    "hi-IN-KunalNeural",
    "hi-IN-RehaanNeural",
)


# Named profiles expose a bounded, reviewable set of supported Standard Neural
# controls. They describe delivery targets, not guaranteed performer timbre.
VERSE_DELIVERIES = {
    "natural": {"pitch_st": 0, "rate_pct": 0, "line_pause_ms": 0},
    "solemn": {"pitch_st": -3, "rate_pct": -15, "line_pause_ms": 250},
    "measured": {"pitch_st": 0, "rate_pct": -15, "line_pause_ms": 250},
    "deeper": {"pitch_st": -4, "rate_pct": -20, "line_pause_ms": 350},
}


@dataclass(frozen=True)
class RecitationSlot:
    shot_id: str
    insert_before_span: int
    replace_extra_hold_ms: int
    evidence_id: str
    receipt_id: str
    locus: str
    text: str
    voice: str
    delivery: str = "solemn"


def verse_ssml(slot: RecitationSlot) -> str:
    root = ET.Element(
        "speak",
        {"version": "1.0", "xmlns": "http://www.w3.org/2001/10/synthesis", "xml:lang": "hi-IN"},
    )
    voice = ET.SubElement(root, "voice", {"name": slot.voice})
    controls = VERSE_DELIVERIES[slot.delivery]
    # Preserve the exact characters. An explicit short pause only after an
    # existing single danda followed by another verse line, never at the end.
    parts = re.split(r"(?<=।)(?=\s*[^\s।॥०-९])", slot.text)
    for i, part in enumerate(parts):
        if i and controls["line_pause_ms"]:
            ET.SubElement(voice, "break", {"time": f"{controls['line_pause_ms']}ms"})
        ET.SubElement(
            voice,
            "prosody",
            {
                "pitch": f"{controls['pitch_st']:+d}st",
                "rate": f"{controls['rate_pct']:+d}%",
            },
        ).text = part
    return ET.tostring(root, encoding="unicode")


def plan_recitations(
    context: AudioContext,
    direction: AudioDirection,
    voice: str,
    delivery: str = "solemn",
) -> list[RecitationSlot]:
    """Resolve only exact verified displayed verses, before their English quote."""
    if voice not in VERSE_VOICES:
        raise ValueError("Unverified Hindi recitation voice; choose a registered male hi-IN voice")
    if delivery not in VERSE_DELIVERIES:
        raise ValueError("Unsupported recitation delivery profile")
    evidence = context.director_context["research"]["evidence_candidates"]
    beats = {b["beat_id"]: b for b in context.director_context["story_beats"]}
    slots = []
    seen = set()
    for i, shot in enumerate(context.shots):
        overlay = shot.verse_overlay
        if not overlay or overlay.get("display_mode") not in {
            "sanskrit_then_english",
            "sanskrit_only",
        }:
            continue
        src = overlay.get("source") or {}
        eid = overlay.get("evidence_id")
        reveal = beats[shot.beat_id].get("quote_reveal") or {}
        if reveal.get("evidence_id") != eid:
            raise ValueError(f"Verse overlay does not match approved quote reveal: {shot.shot_id}")
        fields = ("evidence_id", "receipt_id", "locus", "original_text", "english_translation")
        matches = [
            e
            for e in evidence
            if e.get("verification_status") == "verified_quote"
            and all(e.get(k) == src.get(k) and e.get(k) for k in fields)
            and e.get("evidence_id") == eid
        ]
        if len(matches) != 1:
            raise ValueError(f"Verse source is not uniquely verified: {shot.shot_id}")
        text = src["original_text"]
        # Hindi is a pronunciation proxy for actual Devanagari source, never translation.
        if not any("\u0900" <= c <= "\u097f" for c in text):
            raise ValueError(f"Verified verse has no Devanagari source text: {shot.shot_id}")
        occurrence = (shot.beat_id, eid)
        if occurrence in seen:
            continue
        quote_links = [u for u in shot.unit_links if u.kind == "spoken_quote"]
        local_spans = [s for s in direction.performance_spans if s.shot_id == shot.shot_id]
        if not quote_links:
            if reveal.get("spoken_quote"):
                continue
            # Display-only original: use its approved card and exact end of
            # speech, not an invented English translation or timing.
            boundary = len(local_spans)
        else:
            segment = quote_links[0].parent_segment_index
            boundary = next(
                (j for j, s in enumerate(local_spans) if s.parent_segment_index == segment), None
            )
        seen.add(occurrence)
        if boundary is None:
            raise ValueError(f"Missing exact quote span boundary: {shot.shot_id}")
        target = shot
        replace_hold = shot.requested_extra_hold_ms if boundary == len(local_spans) else 0
        # If the quote starts the shot, prefer the immediately preceding same-source
        # prelude (including a zero-hold prelude); otherwise split at this exact span.
        if boundary == 0 and i:
            prev = context.shots[i - 1]
            po = prev.verse_overlay or {}
            if (
                prev.beat_id == shot.beat_id
                and po.get("evidence_id") == eid
                and po.get("source") == src
                and all(u.kind != "spoken_quote" for u in prev.unit_links)
            ):
                target = prev
                boundary = sum(s.shot_id == prev.shot_id for s in direction.performance_spans)
                replace_hold = prev.requested_extra_hold_ms
        slots.append(
            RecitationSlot(
                target.shot_id,
                boundary,
                replace_hold,
                eid,
                src["receipt_id"],
                src["locus"],
                text,
                voice,
                delivery,
            )
        )
    # If an approved displayed verse lacked an actual spoken translation, fail
    # before synthesis rather than guessing an arbitrary insertion location.
    expected = {
        (s.beat_id, s.verse_overlay["evidence_id"])
        for s in context.shots
        if s.verse_overlay
        and s.verse_overlay.get("display_mode") in {"sanskrit_then_english", "sanskrit_only"}
    }
    if seen != expected:
        raise ValueError(
            f"Verse occurrence lacks approved spoken-quote placement: {sorted(expected - seen)}"
        )
    if len({s.shot_id for s in slots}) != len(slots):
        raise ValueError(
            "Multiple recitation positions in one shot require distinct approved overlays"
        )
    return slots


def pcm_sha256(frames: bytes) -> str:
    return hashlib.sha256(frames).hexdigest()
