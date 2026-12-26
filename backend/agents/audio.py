"""M5 narration direction, SSML synthesis and measured timeline artifacts."""

from __future__ import annotations

import io
import json
import re
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from pydantic import BaseModel, ConfigDict, Field

from backend.providers.azure_speech import (
    FakeSpeechSynthesizer,
    ShotSynthesisPlan,
    SpeechEvent,
    SpeechSynthesisError,
    SpeechSynthesizer,
)
from backend.storage.interface import ArtifactStore, put_json, revision_key, sha256_hex

AUDIO_SCHEMA_VERSION = "1"
WORD_RE = re.compile(r"[^\W_]+(?:[-'][^\W_]+)*", re.UNICODE)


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


class AudioDirection(_StrictModel):
    shot_id: str = Field(pattern=r"^S[0-9]{3}$")
    beat_id: str = Field(pattern=r"^B[0-9]{2}$")
    delivery: str
    rate_percent: float = Field(ge=-20.0, le=20.0)
    pitch_percent: float = Field(ge=-20.0, le=20.0)
    reason: str


class AudioContext(_StrictModel):
    schema_version: str = AUDIO_SCHEMA_VERSION
    episode_id: str
    revision: int
    source: dict[str, Any]
    script: dict[str, Any]
    storyboard: dict[str, Any]
    storyboard_context: dict[str, Any]
    shot_plans: list[dict[str, Any]]


def _read_json(path: Path) -> dict[str, Any]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise AudioFailed(f"Expected JSON object in {path}")
    return loaded


def _sha256_file(path: Path) -> str:
    return sha256_hex(path.read_bytes())


def _segment_separators(segment_texts: list[str], spoken_text: str) -> dict[int, str]:
    separators: dict[int, str] = {}
    cursor = 0
    for idx, text in enumerate(segment_texts):
        position = spoken_text.find(text, cursor)
        if position < 0:
            raise AudioFailed("Cannot align canonical segments to spoken_text")
        if idx > 0:
            separators[idx - 1] = spoken_text[cursor:position]
        cursor = position + len(text)
    return separators


def _reconstruct_shot_text(
    *,
    unit_ids: list[str],
    units_by_id: dict[str, dict[str, Any]],
    canonical_segments: list[str],
    separators: dict[int, str],
) -> str:
    ordered = sorted(unit_ids, key=lambda uid: int(uid[1:]))
    parts: list[str] = []
    prev_seg: int | None = None
    for unit_id in ordered:
        unit = units_by_id[unit_id]
        seg_idx = int(unit["parent_segment_index"])
        if prev_seg is not None and seg_idx != prev_seg:
            for gap_idx in range(prev_seg, seg_idx):
                parts.append(separators.get(gap_idx, ""))
        start = int(unit["start_char"])
        end = int(unit["end_char"])
        seg_text = canonical_segments[seg_idx]
        slice_text = seg_text[start:end]
        if slice_text != unit["text"]:
            raise AudioFailed(f"Unit {unit_id} no longer matches canonical segment text")
        parts.append(slice_text)
        prev_seg = seg_idx
    return "".join(parts)


def prepare_audio_context(
    *,
    script_json_path: Path,
    script_context_path: Path,
    script_report_path: Path,
    storyboard_json_path: Path,
    storyboard_context_path: Path,
    storyboard_report_path: Path,
    episode_id: str,
    revision: int,
) -> AudioContext:
    script = _read_json(script_json_path)
    script_context = _read_json(script_context_path)
    script_report = _read_json(script_report_path)
    storyboard = _read_json(storyboard_json_path)
    storyboard_context = _read_json(storyboard_context_path)
    storyboard_report = _read_json(storyboard_report_path)

    expected_sha = str(storyboard_context.get("source", {}).get("source_script_sha256") or "")
    actual_sha = _sha256_file(script_json_path)
    if expected_sha and expected_sha != actual_sha:
        raise AudioFailed(
            "Source script hash mismatch between M4 storyboard_context and M3 script snapshot"
        )

    script_beats = script.get("story_beats")
    context_beats = storyboard_context.get("beats")
    if not isinstance(script_beats, list) or not isinstance(context_beats, list):
        raise AudioFailed("Missing beat data in M3/M4 inputs")
    beats_by_id = {str(beat["beat_id"]): beat for beat in script_beats if isinstance(beat, dict)}
    for beat in context_beats:
        beat_id = str((beat or {}).get("beat_id") or "")
        if beat_id not in beats_by_id:
            raise AudioFailed(f"Storyboard beat {beat_id} not found in script beats")

    canonical = script.get("canonical_spoken_sequence")
    context_canonical = storyboard_context.get("canonical_spoken_sequence")
    if canonical != context_canonical:
        raise AudioFailed("M3 and M4 canonical_spoken_sequence do not match")
    if not isinstance(canonical, dict):
        raise AudioFailed("canonical_spoken_sequence missing")
    segments = canonical.get("segments")
    if not isinstance(segments, list):
        raise AudioFailed("canonical_spoken_sequence.segments missing")
    segment_texts = [str((segment or {}).get("text") or "") for segment in segments]
    spoken_text = str(canonical.get("spoken_text") or "")
    separators = _segment_separators(segment_texts, spoken_text)

    units = storyboard_context.get("units")
    shots = storyboard.get("shots")
    if not isinstance(units, list) or not isinstance(shots, list):
        raise AudioFailed("M4 storyboard context or storyboard shots missing")
    units_by_id = {
        str(unit["unit_id"]): unit
        for unit in units
        if isinstance(unit, dict) and unit.get("unit_id")
    }

    shot_plans: list[dict[str, Any]] = []
    quote_hold_seen: set[str] = set()
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        shot_id = str(shot.get("shot_id") or "")
        beat_id = str(shot.get("beat_id") or "")
        unit_ids = list(shot.get("unit_ids") or [])
        if not shot_id or not beat_id or not unit_ids:
            raise AudioFailed("Shot missing shot_id, beat_id or unit_ids")
        for unit_id in unit_ids:
            if unit_id not in units_by_id:
                raise AudioFailed(f"Shot {shot_id} references unknown unit {unit_id}")
        exact_text = _reconstruct_shot_text(
            unit_ids=unit_ids,
            units_by_id=units_by_id,
            canonical_segments=segment_texts,
            separators=separators,
        )
        if exact_text != str(shot.get("narration_text_exact") or ""):
            raise AudioFailed(f"Shot {shot_id} narration text no longer matches canonical units")
        timing = shot.get("timing_estimate") or {}
        if not isinstance(timing, dict):
            raise AudioFailed(f"Shot {shot_id} missing timing_estimate object")
        quote_hold_seconds = float(timing.get("quote_hold_seconds") or 0.0)
        if beat_id in quote_hold_seen:
            quote_hold_seconds = 0.0
        elif quote_hold_seconds > 0.0:
            quote_hold_seen.add(beat_id)
        shot_plans.append(
            {
                "shot_id": shot_id,
                "beat_id": beat_id,
                "unit_ids": unit_ids,
                "asset_id": shot.get("asset_id"),
                "speech_text": exact_text,
                "speech_seconds_estimate": float(timing.get("speech_seconds") or 0.0),
                "pause_seconds": float(timing.get("pause_seconds") or 0.0),
                "quote_hold_seconds": quote_hold_seconds,
                "extra_hold_seconds": float(timing.get("extra_hold_seconds") or 0.0),
                "audio_intent": dict(shot.get("audio_intent") or {}),
                "visual_role": str(shot.get("visual_role") or ""),
                "verse_overlay": shot.get("verse_overlay"),
            }
        )

    context = AudioContext(
        episode_id=episode_id,
        revision=revision,
        source={
            "script_sha256": actual_sha,
            "script_context_sha256": _sha256_file(script_context_path),
            "script_report_sha256": _sha256_file(script_report_path),
            "storyboard_sha256": _sha256_file(storyboard_json_path),
            "storyboard_context_sha256": _sha256_file(storyboard_context_path),
            "storyboard_report_sha256": _sha256_file(storyboard_report_path),
            "m3_run_id": storyboard_context.get("source", {}).get("m3_run_id"),
            "m3_episode_id": storyboard_context.get("source", {}).get("m3_episode_id"),
            "m3_revision": storyboard_context.get("source", {}).get("m3_revision"),
        },
        script={
            "title": script.get("title"),
            "central_question": script.get("central_question"),
            "through_line": script.get("through_line"),
            "editorial_notes": script.get("editorial_notes"),
            "open_gaps": script.get("open_gaps") or [],
            "story_beats": script_beats,
            "canonical_spoken_sequence": canonical,
            "script_context_provenance": script_context.get("provenance"),
            "script_report_provenance": script_report.get("provenance"),
        },
        storyboard={
            "treatment": storyboard.get("treatment"),
            "editorial_notes": storyboard.get("editorial_notes") or [],
            "profile": storyboard.get("profile"),
            "summary": storyboard.get("summary"),
            "storyboard_report_provenance": storyboard_report.get("provenance"),
        },
        storyboard_context={
            "profile": storyboard_context.get("profile"),
            "source": storyboard_context.get("source"),
            "beats": context_beats,
            "units": units,
            "timing": storyboard_context.get("timing"),
        },
        shot_plans=shot_plans,
    )
    return context


def build_audio_direction(context: AudioContext) -> dict[str, Any]:
    beat_lookup = {
        str(beat["beat_id"]): beat
        for beat in context.script["story_beats"]
        if isinstance(beat, dict) and beat.get("beat_id")
    }
    directions: list[AudioDirection] = []
    for idx, shot in enumerate(context.shot_plans):
        beat = beat_lookup.get(shot["beat_id"], {})
        function = str(beat.get("function") or "")
        role = str(shot.get("visual_role") or "")
        rate = 0.0
        pitch = 0.0
        reason = "baseline reflective narration"
        if function in {"hook", "question"}:
            pitch = 2.0
            reason = "opening hook with slight curiosity lift"
        elif role == "verse_card":
            rate = -8.0
            reason = "measured quote/source reveal pacing"
        elif function in {"example", "application"}:
            rate = -2.0
            reason = "conversational example delivery"
        elif function in {"closing", "takeaway"} or idx == len(context.shot_plans) - 1:
            rate = -4.0
            pitch = -1.0
            reason = "calm closing cadence"
        delivery = str((shot.get("audio_intent") or {}).get("delivery") or "calm, clear")
        directions.append(
            AudioDirection(
                shot_id=shot["shot_id"],
                beat_id=shot["beat_id"],
                delivery=delivery,
                rate_percent=rate,
                pitch_percent=pitch,
                reason=reason,
            )
        )
    return {
        "schema_version": AUDIO_SCHEMA_VERSION,
        "mode": "deterministic",
        "voice": "en-IN-NeerjaNeural",
        "locale": "en-IN",
        "overall_delivery": "single continuous reflective narrator",
        "base_rate_percent": -5.0,
        "shot_directions": [row.model_dump(mode="json") for row in directions],
        "warnings": [],
    }


def _ssml_prosody_attrs(rate_percent: float, pitch_percent: float) -> str:
    rate = f"{rate_percent:+.0f}%"
    pitch = f"{pitch_percent:+.0f}%"
    return f'rate="{rate}" pitch="{pitch}"'


def build_ssml(*, context: AudioContext, direction: dict[str, Any], voice: str) -> str:
    shot_direction_map = {
        str(item["shot_id"]): item
        for item in (direction.get("shot_directions") or [])
        if isinstance(item, dict)
    }
    lines = [
        '<speak version="1.0" xml:lang="en-IN" '
        'xmlns="http://www.w3.org/2001/10/synthesis" '
        'xmlns:mstts="https://www.w3.org/2001/mstts">',
        f'  <voice name="{xml_escape(voice)}">',
    ]
    for shot in context.shot_plans:
        shot_id = shot["shot_id"]
        directive = shot_direction_map.get(shot_id, {})
        rate = float(directive.get("rate_percent") or 0.0)
        pitch = float(directive.get("pitch_percent") or 0.0)
        speech_text = xml_escape(str(shot["speech_text"]))
        lines.append(f'    <bookmark mark="shot:{xml_escape(shot_id)}:start"/>')
        lines.append(f"    <prosody {_ssml_prosody_attrs(rate, pitch)}>{speech_text}</prosody>")
        lines.append(f'    <bookmark mark="shot:{xml_escape(shot_id)}:speech_end"/>')
        pause_ms = int(round(float(shot.get("pause_seconds") or 0.0) * 1000))
        quote_hold_ms = int(round(float(shot.get("quote_hold_seconds") or 0.0) * 1000))
        extra_hold_ms = int(round(float(shot.get("extra_hold_seconds") or 0.0) * 1000))
        for ms in (pause_ms, quote_hold_ms, extra_hold_ms):
            if ms > 0:
                lines.append(f'    <break time="{ms}ms"/>')
    lines.extend(["  </voice>", "</speak>"])
    return "\n".join(lines)


def _ticks_to_samples(offset_ticks: int, sample_rate_hz: int) -> int:
    seconds = float(offset_ticks) / 10_000_000.0
    return int(round(seconds * sample_rate_hz))


def build_audio_timeline(
    *,
    context: AudioContext,
    speech_events: list[SpeechEvent],
    sample_rate_hz: int,
    total_samples: int,
    wav_sha256: str,
    voice: str,
    provider: str,
) -> dict[str, Any]:
    starts: dict[str, int] = {}
    speech_ends: dict[str, int] = {}
    observed_bookmark_ids: list[str] = []
    warnings: list[str] = []
    for event in speech_events:
        if event.event_type != "bookmark" or not event.marker_id:
            continue
        marker = event.marker_id
        observed_bookmark_ids.append(marker)
        if marker.startswith("shot:") and marker.endswith(":start"):
            shot_id = marker.split(":")[1]
            starts[shot_id] = _ticks_to_samples(event.offset_ticks, sample_rate_hz)
        if marker.startswith("shot:") and marker.endswith(":speech_end"):
            shot_id = marker.split(":")[1]
            speech_ends[shot_id] = _ticks_to_samples(event.offset_ticks, sample_rate_hz)

    diagnostics = {
        "observed_bookmark_ids": observed_bookmark_ids,
        "missing_start_bookmark_shot_ids": [],
        "missing_speech_end_bookmark_shot_ids": [],
        "warnings": warnings,
    }

    shots_out: list[dict[str, Any]] = []
    for idx, shot in enumerate(context.shot_plans):
        shot_id = shot["shot_id"]
        start_marker_sample = starts.get(shot_id)
        if start_marker_sample is None:
            diagnostics["missing_start_bookmark_shot_ids"].append(shot_id)
            raise AudioFailed(
                f"Missing required start bookmark for shot {shot_id}",
                diagnostics=diagnostics,
            )
        start_sample = 0 if idx == 0 else start_marker_sample
        if idx == 0 and start_marker_sample > 0:
            warnings.append(
                f"Leading silence attached to {shot_id}: first measured start marker at sample "
                f"{start_marker_sample}"
            )
        speech_end_sample = speech_ends.get(shot_id)
        if speech_end_sample is None:
            diagnostics["missing_speech_end_bookmark_shot_ids"].append(shot_id)
            warnings.append(
                f"Missing optional speech_end bookmark for shot {shot_id}; timing left unknown for "
                "its units"
            )
        if idx + 1 < len(context.shot_plans):
            next_id = context.shot_plans[idx + 1]["shot_id"]
            end_sample = starts.get(next_id)
            if end_sample is None:
                diagnostics["missing_start_bookmark_shot_ids"].append(next_id)
                raise AudioFailed(
                    f"Missing required start bookmark for shot {next_id}",
                    diagnostics=diagnostics,
                )
        else:
            end_sample = total_samples
        if end_sample < start_sample:
            raise AudioFailed(
                f"Invalid shot sample boundaries for {shot_id}",
                diagnostics=diagnostics,
            )
        if speech_end_sample is not None and (
            speech_end_sample < start_marker_sample or speech_end_sample > end_sample
        ):
            warnings.append(
                f"Ignoring unreliable speech_end bookmark for shot {shot_id}: "
                f"{speech_end_sample} outside [{start_marker_sample}, {end_sample}]"
            )
            diagnostics["missing_speech_end_bookmark_shot_ids"].append(shot_id)
            speech_end_sample = None
        shots_out.append(
            {
                "shot_id": shot_id,
                "beat_id": shot["beat_id"],
                "unit_ids": shot["unit_ids"],
                "asset_id": None if shot.get("verse_overlay") else shot.get("asset_id"),
                "start_sample": start_sample,
                "start_marker_sample": start_marker_sample,
                "speech_end_sample": speech_end_sample,
                "end_sample": end_sample,
                "duration_seconds": round((end_sample - start_sample) / sample_rate_hz, 6),
                "requested_pause_ms": int(round(float(shot.get("pause_seconds") or 0.0) * 1000)),
                "requested_quote_hold_ms": int(
                    round(float(shot.get("quote_hold_seconds") or 0.0) * 1000)
                ),
                "requested_extra_hold_ms": int(
                    round(float(shot.get("extra_hold_seconds") or 0.0) * 1000)
                ),
                "verse_overlay": shot.get("verse_overlay"),
            }
        )
    if shots_out[0]["start_sample"] != 0:
        raise AudioFailed("Timeline must begin at sample 0", diagnostics=diagnostics)
    if shots_out[-1]["end_sample"] != total_samples:
        raise AudioFailed("Timeline must end at total_samples", diagnostics=diagnostics)
    for previous, current in zip(shots_out, shots_out[1:], strict=False):
        if previous["end_sample"] != current["start_sample"]:
            raise AudioFailed(
                "Timeline has hole/overlap between adjacent shots",
                diagnostics=diagnostics,
            )

    units_out: list[dict[str, Any]] = []
    units_by_id = {str(unit["unit_id"]): unit for unit in context.storyboard_context["units"]}
    for shot in shots_out:
        unit_ids = shot["unit_ids"]
        speech_start_sample = int(shot["start_marker_sample"])
        speech_end_sample = shot["speech_end_sample"]
        if speech_end_sample is None:
            for unit_id in unit_ids:
                unit = units_by_id[unit_id]
                units_out.append(
                    {
                        "unit_id": unit_id,
                        "beat_id": unit["beat_id"],
                        "parent_segment_index": unit["parent_segment_index"],
                        "start_char": unit["start_char"],
                        "end_char": unit["end_char"],
                        "text": unit["text"],
                        "start_sample": None,
                        "end_sample": None,
                        "timing_source": "unknown_missing_shot_speech_end",
                        "shot_id": shot["shot_id"],
                    }
                )
            continue
        cursor = speech_start_sample
        speech_span = max(0, speech_end_sample - speech_start_sample)
        weight_total = sum(max(1, int(units_by_id[uid]["word_count"])) for uid in unit_ids)
        for idx, unit_id in enumerate(unit_ids):
            unit = units_by_id[unit_id]
            weight = max(1, int(unit["word_count"]))
            if idx == len(unit_ids) - 1:
                end = speech_end_sample
            else:
                end = cursor + int(round(speech_span * (weight / weight_total)))
            units_out.append(
                {
                    "unit_id": unit_id,
                    "beat_id": unit["beat_id"],
                    "parent_segment_index": unit["parent_segment_index"],
                    "start_char": unit["start_char"],
                    "end_char": unit["end_char"],
                    "text": unit["text"],
                    "start_sample": cursor,
                    "end_sample": end,
                    "timing_source": "derived_from_shot_speech_span",
                    "shot_id": shot["shot_id"],
                }
            )
            cursor = end

    return {
        "schema_version": AUDIO_SCHEMA_VERSION,
        "status": "ready",
        "mode": "live" if provider == "azure-speech" else "offline-fixture",
        "synthetic": provider != "azure-speech",
        "source": {
            **context.source,
            "voice": voice,
            "synthesis_provider": provider,
            "canonical_text_sha256": sha256_hex(
                str(context.script["canonical_spoken_sequence"]["spoken_text"]).encode("utf-8")
            ),
        },
        "audio": {
            "sha256": wav_sha256,
            "sample_rate_hz": sample_rate_hz,
            "channels": 1,
            "sample_width_bytes": 2,
            "total_samples": total_samples,
            "duration_seconds": round(total_samples / sample_rate_hz, 6),
        },
        "shots": shots_out,
        "units": units_out,
        "words": [],
        "captions_available": False,
        "warnings": warnings,
        "diagnostics": diagnostics,
        "deferred_soundscape": {
            "global": context.storyboard.get("treatment", {}).get("soundscape"),
            "editorial_notes": context.storyboard.get("editorial_notes") or [],
            "shots": [
                {
                    "shot_id": shot["shot_id"],
                    "music": (shot.get("audio_intent") or {}).get("music"),
                    "ambience": (shot.get("audio_intent") or {}).get("ambience"),
                }
                for shot in context.shot_plans
            ],
        },
    }


def render_audio_markdown(
    context: AudioContext, timeline: dict[str, Any], direction: dict[str, Any]
) -> str:
    lines = [
        f"# {context.script.get('title') or 'Narration'}",
        "",
        f"- Episode: `{context.episode_id}` revision `{context.revision:04d}`",
        f"- Voice: {direction.get('voice')}",
        f"- Duration (measured): {timeline['audio']['duration_seconds']:.2f}s",
        "",
        "## Shots",
        "",
    ]
    for shot in timeline["shots"]:
        speech_end_display = (
            "unknown" if shot.get("speech_end_sample") is None else str(shot["speech_end_sample"])
        )
        lines.extend(
            [
                f"### {shot['shot_id']} · {shot['beat_id']}",
                f"- Units: {', '.join(shot['unit_ids'])}",
                f"- Start sample: {shot['start_sample']}",
                f"- Speech end sample: {speech_end_display}",
                f"- End sample: {shot['end_sample']}",
                f"- Duration: {shot['duration_seconds']:.3f}s",
                "",
            ]
        )
    warnings = timeline.get("warnings") or []
    if warnings:
        lines.extend(["## Warnings", ""])
        for warning in warnings:
            lines.append(f"- {warning}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _extract_wav_total_samples(wav_bytes: bytes) -> int:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        return wav.getnframes()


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
    voice: str = "en-IN-NeerjaNeural",
) -> dict[str, Any]:
    context = prepare_audio_context(
        script_json_path=script_json_path,
        script_context_path=script_context_path,
        script_report_path=script_report_path,
        storyboard_json_path=storyboard_json_path,
        storyboard_context_path=storyboard_context_path,
        storyboard_report_path=storyboard_report_path,
        episode_id=episode_id,
        revision=revision,
    )
    direction = build_audio_direction(context)
    direction["voice"] = voice
    ssml = build_ssml(context=context, direction=direction, voice=voice)
    synth = synthesizer or FakeSpeechSynthesizer(voice=voice)
    shot_plans = [
        ShotSynthesisPlan(
            shot_id=shot["shot_id"],
            speech_text=shot["speech_text"],
            speech_seconds=float(shot["speech_seconds_estimate"]),
            pause_seconds=float(shot["pause_seconds"]),
            quote_hold_seconds=float(shot["quote_hold_seconds"]),
            extra_hold_seconds=float(shot["extra_hold_seconds"]),
        )
        for shot in context.shot_plans
    ]
    try:
        output = await synth.synthesize(ssml=ssml, shot_plans=shot_plans)
    except SpeechSynthesisError as exc:
        raise AudioFailed(
            "Azure Speech synthesis failed",
            partial_result={
                "context": context.model_dump(mode="json"),
                "direction": direction,
                "ssml": ssml,
            },
            diagnostics={
                "provider_error": str(exc),
                "provider_diagnostics": getattr(exc, "diagnostics", {}),
            },
        ) from exc
    total_samples = _extract_wav_total_samples(output.wav_bytes)
    serialized_events = [row.__dict__ for row in output.events]
    try:
        timeline = build_audio_timeline(
            context=context,
            speech_events=output.events,
            sample_rate_hz=output.sample_rate_hz,
            total_samples=total_samples,
            wav_sha256=sha256_hex(output.wav_bytes),
            voice=voice,
            provider=output.provider,
        )
    except AudioFailed as exc:
        raise AudioFailed(
            "Audio timeline validation failed",
            partial_result={
                "context": context.model_dump(mode="json"),
                "direction": direction,
                "ssml": ssml,
                "wav_bytes": output.wav_bytes,
                "speech_events": serialized_events,
            },
            diagnostics={
                "timeline_error": str(exc),
                "timeline_diagnostics": exc.diagnostics,
            },
        ) from exc
    return {
        "context": context.model_dump(mode="json"),
        "direction": direction,
        "ssml": ssml,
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
    prefix = ("attempts", f"audio-{attempt:02d}")
    context_key = revision_key(episode_id, revision, *prefix, "audio_context.json")
    direction_key = revision_key(episode_id, revision, *prefix, "audio_direction.json")
    ssml_key = revision_key(episode_id, revision, *prefix, "narration.ssml")
    wav_key = revision_key(episode_id, revision, *prefix, "narration.wav")
    events_key = revision_key(episode_id, revision, *prefix, "speech_events.json")
    timeline_key = revision_key(episode_id, revision, *prefix, "audio_timeline.json")
    report_key = revision_key(episode_id, revision, *prefix, "audio_report.json")
    markdown_key = revision_key(episode_id, revision, *prefix, "audio.md")
    attempts_key = revision_key(episode_id, revision, *prefix, "audio_attempts.json")
    await put_json(store, context_key, result["context"])
    await put_json(store, direction_key, result["direction"])
    await store.put_bytes(ssml_key, result["ssml"].encode("utf-8"), content_type="application/xml")
    await store.put_bytes(wav_key, result["wav_bytes"], content_type="audio/wav")
    await put_json(store, events_key, {"events": result["speech_events"]})
    await put_json(store, timeline_key, result["timeline"])
    await store.put_bytes(
        markdown_key,
        render_audio_markdown(
            AudioContext.model_validate(result["context"]),
            result["timeline"],
            result["direction"],
        ).encode("utf-8"),
        content_type="text/markdown",
    )
    await put_json(store, attempts_key, {"attempts": [{"attempt": attempt, "status": "ready"}]})
    await put_json(
        store,
        report_key,
        {
            "written_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "schema_version": AUDIO_SCHEMA_VERSION,
            "status": "ready",
            "voice": result["direction"].get("voice"),
            "shot_count": len(result["timeline"].get("shots") or []),
            "duration_seconds": result["timeline"]["audio"]["duration_seconds"],
            "source": result["context"]["source"],
            "warnings": [],
            "run_metadata": run_metadata or {},
        },
    )
    return {
        "audio_context": context_key,
        "audio_direction": direction_key,
        "narration_ssml": ssml_key,
        "narration_wav": wav_key,
        "speech_events": events_key,
        "audio_timeline": timeline_key,
        "audio_report": report_key,
        "audio_markdown": markdown_key,
        "audio_attempts": attempts_key,
    }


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
    prefix = ("attempts", f"audio-{attempt:02d}")
    keys: dict[str, str] = {}
    context = partial_result.get("context")
    direction = partial_result.get("direction")
    ssml = partial_result.get("ssml")
    wav_bytes = partial_result.get("wav_bytes")
    speech_events = partial_result.get("speech_events")
    if isinstance(context, dict):
        context_key = revision_key(episode_id, revision, *prefix, "audio_context.json")
        await put_json(store, context_key, context)
        keys["audio_context"] = context_key
    if isinstance(direction, dict):
        direction_key = revision_key(episode_id, revision, *prefix, "audio_direction.json")
        await put_json(store, direction_key, direction)
        keys["audio_direction"] = direction_key
    if isinstance(ssml, str):
        ssml_key = revision_key(episode_id, revision, *prefix, "narration.ssml")
        await store.put_bytes(ssml_key, ssml.encode("utf-8"), content_type="application/xml")
        keys["narration_ssml"] = ssml_key
    if isinstance(wav_bytes, bytes):
        wav_key = revision_key(episode_id, revision, *prefix, "narration.wav")
        await store.put_bytes(wav_key, wav_bytes, content_type="audio/wav")
        keys["narration_wav"] = wav_key
    if isinstance(speech_events, list):
        events_key = revision_key(episode_id, revision, *prefix, "speech_events.json")
        await put_json(store, events_key, {"events": speech_events})
        keys["speech_events"] = events_key

    diagnostics_key = revision_key(episode_id, revision, *prefix, "audio_diagnostics.json")
    attempts_key = revision_key(episode_id, revision, *prefix, "audio_attempts.json")
    report_key = revision_key(episode_id, revision, *prefix, "audio_report.json")
    await put_json(
        store,
        diagnostics_key,
        {
            "error": error_message,
            "diagnostics": diagnostics or {},
            "written_at": datetime.now(UTC).isoformat(timespec="seconds"),
        },
    )
    await put_json(
        store,
        attempts_key,
        {
            "attempts": [
                {
                    "attempt": attempt,
                    "status": "failed",
                    "error": error_message,
                }
            ]
        },
    )
    await put_json(
        store,
        report_key,
        {
            "written_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "schema_version": AUDIO_SCHEMA_VERSION,
            "status": "failed",
            "voice": (direction or {}).get("voice"),
            "shot_count": len((context or {}).get("shot_plans") or []),
            "duration_seconds": None,
            "source": (context or {}).get("source"),
            "warnings": [],
            "error": error_message,
            "diagnostics": diagnostics or {},
            "run_metadata": run_metadata or {},
        },
    )
    keys["audio_diagnostics"] = diagnostics_key
    keys["audio_attempts"] = attempts_key
    keys["audio_report"] = report_key
    return keys
