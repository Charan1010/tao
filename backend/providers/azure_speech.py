"""M5 speech synthesis adapters (offline fake + optional Azure Speech live adapter)."""

from __future__ import annotations

import asyncio
import io
import re
import wave
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class SpeechEvent:
    event_type: str
    marker_id: str | None
    offset_ticks: int
    duration_ticks: int | None
    text: str | None = None
    text_offset: int | None = None
    word_length: int | None = None
    boundary_type: str | None = None


@dataclass(frozen=True)
class SpeechSynthesisOutput:
    wav_bytes: bytes
    sample_rate_hz: int
    channels: int
    sample_width_bytes: int
    events: list[SpeechEvent]
    provider: str
    voice: str
    character_count: int
    recitations: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ShotSynthesisPlan:
    shot_id: str
    speech_text: str
    speech_seconds: float
    pause_seconds: float
    quote_hold_seconds: float
    extra_hold_seconds: float


class SpeechSynthesisError(RuntimeError):
    """Raised when speech synthesis fails irrecoverably."""

    def __init__(self, message: str, *, diagnostics: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.diagnostics = diagnostics or {}


class SpeechSynthesizer(Protocol):
    async def synthesize(
        self,
        *,
        ssml: str,
        shot_plans: list[ShotSynthesisPlan],
        output_wav_path: Path | None = None,
    ) -> SpeechSynthesisOutput: ...


def _ticks_from_seconds(seconds: float) -> int:
    return int(round(max(0.0, seconds) * 10_000_000))


def _samples_from_seconds(seconds: float, sample_rate_hz: int) -> int:
    return int(round(max(0.0, seconds) * sample_rate_hz))


def _silent_wav_bytes(
    *,
    sample_rate_hz: int,
    channels: int,
    sample_width_bytes: int,
    total_samples: int,
) -> bytes:
    frame = b"\x00" * (channels * sample_width_bytes)
    with io.BytesIO() as buffer:
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(channels)
            wav.setsampwidth(sample_width_bytes)
            wav.setframerate(sample_rate_hz)
            wav.writeframes(frame * total_samples)
        return buffer.getvalue()


class FakeSpeechSynthesizer:
    """Deterministic offline synthesizer for CI and fixture runs.

    Produces silence-only PCM with measured timing events derived from the shot plan.
    """

    def __init__(
        self,
        *,
        voice: str = "offline-fake-neural",
        sample_rate_hz: int = 24_000,
        channels: int = 1,
        sample_width_bytes: int = 2,
    ) -> None:
        self._voice = voice
        self._sample_rate_hz = sample_rate_hz
        self._channels = channels
        self._sample_width_bytes = sample_width_bytes

    async def synthesize(
        self,
        *,
        ssml: str,
        shot_plans: list[ShotSynthesisPlan],
        output_wav_path: Path | None = None,
    ) -> SpeechSynthesisOutput:
        del ssml
        offset_samples = 0
        events: list[SpeechEvent] = []
        total_chars = 0
        for shot in shot_plans:
            speech_samples = _samples_from_seconds(shot.speech_seconds, self._sample_rate_hz)
            pause_samples = _samples_from_seconds(shot.pause_seconds, self._sample_rate_hz)
            quote_hold_samples = _samples_from_seconds(
                shot.quote_hold_seconds, self._sample_rate_hz
            )
            extra_hold_samples = _samples_from_seconds(
                shot.extra_hold_seconds, self._sample_rate_hz
            )
            events.append(
                SpeechEvent(
                    event_type="bookmark",
                    marker_id=f"shot:{shot.shot_id}:start",
                    offset_ticks=_ticks_from_seconds(offset_samples / self._sample_rate_hz),
                    duration_ticks=None,
                )
            )
            speech_end_samples = offset_samples + speech_samples
            events.append(
                SpeechEvent(
                    event_type="bookmark",
                    marker_id=f"shot:{shot.shot_id}:speech_end",
                    offset_ticks=_ticks_from_seconds(speech_end_samples / self._sample_rate_hz),
                    duration_ticks=None,
                )
            )
            offset_samples = (
                speech_end_samples + pause_samples + quote_hold_samples + extra_hold_samples
            )
            total_chars += len(shot.speech_text)
        wav_bytes = _silent_wav_bytes(
            sample_rate_hz=self._sample_rate_hz,
            channels=self._channels,
            sample_width_bytes=self._sample_width_bytes,
            total_samples=offset_samples,
        )
        del output_wav_path
        return SpeechSynthesisOutput(
            wav_bytes=wav_bytes,
            sample_rate_hz=self._sample_rate_hz,
            channels=self._channels,
            sample_width_bytes=self._sample_width_bytes,
            events=events,
            provider="offline-fixture",
            voice=self._voice,
            character_count=total_chars,
        )


class AzureSpeechSynthesizer:
    """Azure Speech live synthesizer.

    Imported lazily so offline tests run without the Azure SDK installed.
    """

    def __init__(self, *, subscription_key: str, region: str, voice: str) -> None:
        self._key = subscription_key
        self._region = region
        self._voice = voice

    async def synthesize(
        self,
        *,
        ssml: str,
        shot_plans: list[ShotSynthesisPlan],
        output_wav_path: Path | None = None,
    ) -> SpeechSynthesisOutput:
        del shot_plans
        try:
            import azure.cognitiveservices.speech as speechsdk  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            raise SpeechSynthesisError(
                "azure-cognitiveservices-speech is required for live synthesis"
            ) from exc

        try:
            speech_config = speechsdk.SpeechConfig(subscription=self._key, region=self._region)
            speech_config.speech_synthesis_voice_name = self._voice
            speech_config.set_speech_synthesis_output_format(
                speechsdk.SpeechSynthesisOutputFormat.Riff24Khz16BitMonoPcm
            )
            synthesizer = speechsdk.SpeechSynthesizer(
                speech_config=speech_config,
                audio_config=None,
            )
        except Exception as exc:  # noqa: BLE001
            raise SpeechSynthesisError(
                "Azure Speech initialization failed",
                diagnostics={
                    "stage": "initialization",
                    "error_type": exc.__class__.__name__,
                    "error_message": str(exc),
                },
            ) from exc
        events: list[SpeechEvent] = []
        callback_errors: list[str] = []

        def _on_bookmark(evt: Any) -> None:
            try:
                events.append(
                    SpeechEvent(
                        event_type="bookmark",
                        marker_id=str(getattr(evt, "text", "") or None),
                        offset_ticks=int(getattr(evt, "audio_offset", 0) or 0),
                        duration_ticks=None,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                callback_errors.append(f"bookmark callback: {exc.__class__.__name__}")

        def _on_word(evt: Any) -> None:
            try:
                text = str(getattr(evt, "text", "") or "")
                text_offset = _safe_int(getattr(evt, "text_offset", None))
                word_length = _safe_int(getattr(evt, "word_length", None))
                boundary = getattr(evt, "boundary_type", None)
                events.append(
                    SpeechEvent(
                        event_type="word_boundary",
                        marker_id=None,
                        offset_ticks=int(getattr(evt, "audio_offset", 0) or 0),
                        duration_ticks=_duration_to_ticks(getattr(evt, "duration", None)),
                        text=text,
                        text_offset=text_offset,
                        word_length=word_length,
                        boundary_type=str(boundary) if boundary is not None else None,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                callback_errors.append(f"word boundary callback: {exc.__class__.__name__}")

        try:
            synthesizer.bookmark_reached.connect(_on_bookmark)
            synthesizer.synthesis_word_boundary.connect(_on_word)
        except Exception as exc:  # noqa: BLE001
            raise SpeechSynthesisError(
                "Azure Speech callback registration failed",
                diagnostics={
                    "stage": "callback_registration",
                    "error_type": exc.__class__.__name__,
                    "error_message": str(exc),
                },
            ) from exc
        try:
            result = synthesizer.speak_ssml_async(ssml).get()
        except Exception as exc:  # noqa: BLE001
            raise SpeechSynthesisError(
                "Azure Speech synthesis invocation failed",
                diagnostics={
                    "stage": "synthesis_invocation",
                    "error_type": exc.__class__.__name__,
                    "error_message": str(exc),
                },
            ) from exc
        if callback_errors:
            details = "; ".join(callback_errors)
            raise SpeechSynthesisError(
                f"Azure Speech callback handling failed: {details}",
                diagnostics={
                    "stage": "callback_handling",
                    "errors": callback_errors,
                },
            )
        if result.reason != speechsdk.ResultReason.SynthesizingAudioCompleted:
            cancellation = getattr(result, "cancellation_details", None)
            if cancellation is None:
                try:
                    cancellation = speechsdk.SpeechSynthesisCancellationDetails(result)
                except Exception:  # noqa: BLE001
                    cancellation = None
            diagnostics = {
                "stage": "synthesis_result",
                "result_reason": str(getattr(result, "reason", "unknown")),
                "result_id": str(getattr(result, "result_id", "") or ""),
                "cancellation_reason": str(getattr(cancellation, "reason", "") or ""),
                "error_code": str(getattr(cancellation, "error_code", "") or ""),
                "error_details": _sanitize_error_text(getattr(cancellation, "error_details", "")),
            }
            raise SpeechSynthesisError("Azure Speech synthesis failed", diagnostics=diagnostics)
        wav_bytes = bytes(result.audio_data or b"")
        if not wav_bytes:
            raise SpeechSynthesisError("Azure Speech returned empty audio payload")
        del output_wav_path
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
            sample_rate = wav.getframerate()
            channels = wav.getnchannels()
            sample_width = wav.getsampwidth()
        char_count = len(_strip_xml_tags(ssml))
        return SpeechSynthesisOutput(
            wav_bytes=wav_bytes,
            sample_rate_hz=sample_rate,
            channels=channels,
            sample_width_bytes=sample_width,
            events=sorted(events, key=lambda row: row.offset_ticks),
            provider="azure-speech",
            voice=self._voice,
            character_count=char_count,
        )


_TAG_RE = re.compile(r"<[^>]+>")


def _strip_xml_tags(text: str) -> str:
    return _TAG_RE.sub("", text)


def _duration_to_ticks(duration: Any) -> int | None:
    if duration is None:
        return None
    if isinstance(duration, timedelta):
        return int(round(duration.total_seconds() * 10_000_000))
    try:
        return int(duration)
    except Exception:  # noqa: BLE001
        return None


def _sanitize_error_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    compact = " ".join(text.split())
    return compact[:1000]


def _safe_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except Exception:  # noqa: BLE001
        return None


class OmniShotSynthesizer:
    """Render each shot once; assemble measured PCM and explicit reading holds.

    Never ask Omni for unsupported bookmarks/breaks. Internal boundary records
    are computed from the assembled sample offsets, not provider callbacks.
    """

    def __init__(
        self,
        delegate: SpeechSynthesizer,
        *,
        recitation_delegate: SpeechSynthesizer | None = None,
        recitation_slots: list[Any] | None = None,
    ) -> None:
        self._delegate = delegate
        self._recitation_delegate = recitation_delegate
        self._recitation_slots = {s.shot_id: s for s in recitation_slots or []}

    async def synthesize(
        self,
        *,
        ssml: str,
        shot_plans: list[ShotSynthesisPlan],
        output_wav_path: Path | None = None,
    ) -> SpeechSynthesisOutput:
        from dataclasses import replace
        from xml.etree import ElementTree as ET

        ns = "http://www.w3.org/2001/10/synthesis"
        root = ET.fromstring(ssml)
        voices = list(root)
        if len(voices) != len(shot_plans):
            raise SpeechSynthesisError("Omni request count must equal ordered shot count")
        allowed = {f"{{{ns}}}voice", "{https://www.w3.org/2001/mstts}express-as"}
        requests: list[tuple[ShotSynthesisPlan, str]] = []
        for voice, plan in zip(voices, shot_plans, strict=True):
            if voice.tag != f"{{{ns}}}voice" or any(n.tag not in allowed for n in voice.iter()):
                raise SpeechSynthesisError("Unsupported element in final Omni SSML")
            if "".join(voice.itertext()).strip() != plan.speech_text.strip():
                raise SpeechSynthesisError(f"Omni SSML shot text mismatch: {plan.shot_id}")
            single = ET.Element(root.tag, root.attrib)
            single.append(voice)
            request = ET.tostring(single, encoding="unicode")
            if len(request.encode("utf-8")) > 64 * 1024:
                raise SpeechSynthesisError(f"Omni SSML exceeds 64 KiB: {plan.shot_id}")
            requests.append((plan, request))
        from backend.agents.verse_recitation import VERSE_DELIVERIES, pcm_sha256, verse_ssml

        pcm = bytearray()
        events: list[SpeechEvent] = []
        recitations: list[dict[str, Any]] = []
        total_samples = 0
        total_chars = 0
        provider: str | None = None
        selected_voice: str | None = None

        def read_pcm(output: SpeechSynthesisOutput, shot_id: str) -> tuple[int, bytes]:
            with wave.open(io.BytesIO(output.wav_bytes), "rb") as wav:
                if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (24000, 1, 2):
                    raise SpeechSynthesisError(f"Unexpected WAV format: {shot_id}")
                count = wav.getnframes()
                frames = wav.readframes(count)
                if count <= 0 or len(frames) != 2 * count:
                    raise SpeechSynthesisError(f"Empty or truncated WAV: {shot_id}")
            return count, frames

        for plan, request in requests:

            def marker(label: str, sample: int, shot_id: str = plan.shot_id) -> SpeechEvent:
                return SpeechEvent(
                    event_type="assembly_boundary",
                    marker_id=f"shot:{shot_id}:{label}",
                    offset_ticks=_ticks_from_seconds(sample / 24000),
                    duration_ticks=None,
                )

            slot = self._recitation_slots.get(plan.shot_id)
            original = ET.fromstring(request)
            voice_element = original[0]
            children = list(voice_element)
            events.append(marker("start", total_samples))
            # Exact element boundary, no estimated word timing. For a combined
            # prelude+quote shot, render two English fragments around the verse.
            split = slot.insert_before_span if slot else len(children)
            if not 0 <= split <= len(children):
                raise SpeechSynthesisError(f"Invalid recitation span boundary: {plan.shot_id}")
            if slot and slot.replace_extra_hold_ms > round(plan.extra_hold_seconds * 1000):
                raise SpeechSynthesisError(
                    f"Recitation hold exceeds approved extra hold: {plan.shot_id}"
                )
            chunks: list[tuple[str, int, int]] = (
                [("english", 0, split), ("verse", 0, 0), ("english", split, len(children))]
                if slot
                else [("english", 0, len(children))]
            )
            english_end = total_samples
            for kind, low, high in chunks:
                if kind == "verse":
                    if self._recitation_delegate is None:
                        raise SpeechSynthesisError("Requested recitation synthesizer unavailable")
                    ssml = verse_ssml(slot)
                    verse_output = await self._recitation_delegate.synthesize(
                        ssml=ssml,
                        shot_plans=[
                            ShotSynthesisPlan(
                                plan.shot_id,
                                slot.text,
                                len(slot.text.split()) / 2.0,
                                0,
                                0,
                                0,
                            )
                        ],
                    )
                    if verse_output.voice != slot.voice:
                        raise SpeechSynthesisError("Recitation voice changed during synthesis")
                    count, frames = read_pcm(verse_output, plan.shot_id)
                    recitations.append(
                        {
                            "shot_id": plan.shot_id,
                            "evidence_id": slot.evidence_id,
                            "receipt_id": slot.receipt_id,
                            "locus": slot.locus,
                            "text": slot.text,
                            "voice": slot.voice,
                            "locale": "hi-IN",
                            "pronunciation_policy": "hindi_proxy_unverified_sanskrit",
                            "delivery": slot.delivery,
                            "controls": VERSE_DELIVERIES[slot.delivery],
                            "start_sample": total_samples,
                            "end_sample": total_samples + count,
                            "pcm_sha256": pcm_sha256(frames),
                            "ssml_sha256": pcm_sha256(ssml.encode("utf-8")),
                            "ssml": ssml,
                            "replaced_extra_hold_ms": slot.replace_extra_hold_ms,
                            "synthetic": verse_output.provider != "azure-speech",
                        }
                    )
                    pcm.extend(frames)
                    total_samples += count
                    continue
                if low == high:
                    continue
                if low == 0 and high == len(children):
                    fragment = request
                    text = plan.speech_text
                else:
                    partial = ET.Element(original.tag, original.attrib)
                    voice = ET.SubElement(partial, voice_element.tag, voice_element.attrib)
                    if low == 0:
                        voice.text = voice_element.text
                    for el in children[low:high]:
                        voice.append(el)
                    fragment = ET.tostring(partial, encoding="unicode")
                    text = "".join(voice.itertext())
                output = await self._delegate.synthesize(
                    ssml=fragment,
                    shot_plans=[
                        replace(
                            plan,
                            speech_text=text,
                            pause_seconds=0,
                            quote_hold_seconds=0,
                            extra_hold_seconds=0,
                        )
                    ],
                )
                count, frames = read_pcm(output, plan.shot_id)
                if provider is not None and (
                    output.provider != provider or output.voice != selected_voice
                ):
                    raise SpeechSynthesisError("Omni provider or voice changed during synthesis")
                provider, selected_voice = output.provider, output.voice
                offset_ticks = _ticks_from_seconds(total_samples / 24000)
                duration_ticks = _ticks_from_seconds(count / 24000)
                for event in output.events:
                    if event.event_type != "word_boundary":
                        continue
                    if not 0 <= event.offset_ticks <= duration_ticks:
                        raise SpeechSynthesisError(f"Omni word event outside PCM: {plan.shot_id}")
                    if event.duration_ticks is not None and (
                        event.duration_ticks < 0
                        or event.offset_ticks + event.duration_ticks > duration_ticks + 500
                    ):
                        raise SpeechSynthesisError(
                            f"Omni word duration outside PCM: {plan.shot_id}"
                        )
                    events.append(
                        replace(
                            event, offset_ticks=event.offset_ticks + offset_ticks, text_offset=None
                        )
                    )
                pcm.extend(frames)
                total_samples += count
                english_end = total_samples
            events.append(marker("speech_end", english_end))
            hold_samples = sum(
                _samples_from_seconds(s, 24000)
                for s in (plan.pause_seconds, plan.quote_hold_seconds, plan.extra_hold_seconds)
            )
            if slot:
                hold_samples -= slot.replace_extra_hold_ms * 24
            pcm.extend(b"\0\0" * hold_samples)
            total_samples += hold_samples
            events.append(marker("end", total_samples))
            total_chars += len(plan.speech_text)
        if provider is None or selected_voice is None:
            raise SpeechSynthesisError("No Omni shots synthesized")
        if any(r["synthetic"] != (provider != "azure-speech") for r in recitations):
            raise SpeechSynthesisError(
                "Recitation provider live/offline status differs from narration"
            )
        with io.BytesIO() as buffer:
            with wave.open(buffer, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(24000)
                wav.writeframes(pcm)
            wav_bytes = buffer.getvalue()
        if output_wav_path:
            await asyncio.to_thread(output_wav_path.write_bytes, wav_bytes)
        return SpeechSynthesisOutput(
            wav_bytes=wav_bytes,
            sample_rate_hz=24000,
            channels=1,
            sample_width_bytes=2,
            events=events,
            provider=provider,
            voice=selected_voice,
            character_count=total_chars,
            recitations=recitations,
        )
