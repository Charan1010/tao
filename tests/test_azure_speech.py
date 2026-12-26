from __future__ import annotations

import io
import sys
import types
import wave
from datetime import timedelta
from typing import Any

import pytest

from backend.providers.azure_speech import AzureSpeechSynthesizer, SpeechSynthesisError


def _wav_bytes() -> bytes:
    with io.BytesIO() as buffer:
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(24_000)
            wav.writeframes(b"\x00" * 24_000 * 2)
        return buffer.getvalue()


class _Signal:
    def __init__(self) -> None:
        self._callbacks: list[Any] = []

    def connect(self, callback: Any) -> None:
        self._callbacks.append(callback)

    def emit(self, event: Any) -> None:
        for callback in self._callbacks:
            callback(event)


class _Future:
    def __init__(self, result: Any) -> None:
        self._result = result

    def get(self) -> Any:
        return self._result


class _SpeechConfig:
    def __init__(self, *, subscription: str, region: str) -> None:
        self.subscription = subscription
        self.region = region
        self.speech_synthesis_voice_name = ""
        self.output_format = None

    def set_speech_synthesis_output_format(self, output_format: Any) -> None:
        self.output_format = output_format


class _BaseSynth:
    def __init__(self) -> None:
        self.bookmark_reached = _Signal()
        self.synthesis_word_boundary = _Signal()


def _install_fake_sdk(monkeypatch: pytest.MonkeyPatch, speech_module: types.ModuleType) -> None:
    azure_module = types.ModuleType("azure")
    cognitiveservices_module = types.ModuleType("azure.cognitiveservices")
    azure_module.cognitiveservices = cognitiveservices_module
    cognitiveservices_module.speech = speech_module
    monkeypatch.setitem(sys.modules, "azure", azure_module)
    monkeypatch.setitem(sys.modules, "azure.cognitiveservices", cognitiveservices_module)
    monkeypatch.setitem(sys.modules, "azure.cognitiveservices.speech", speech_module)


async def test_live_synth_uses_in_memory_audio_and_handles_timedelta_duration(monkeypatch):
    class Synth(_BaseSynth):
        def __init__(self, *, speech_config: Any, audio_config: Any) -> None:
            super().__init__()
            assert audio_config is None
            self.speech_config = speech_config

        def speak_ssml_async(self, _: str) -> _Future:
            self.bookmark_reached.emit(
                types.SimpleNamespace(text="shot:001:start", audio_offset=1_000_000)
            )
            self.synthesis_word_boundary.emit(
                types.SimpleNamespace(audio_offset=2_000_000, duration=timedelta(seconds=0.25))
            )
            return _Future(
                types.SimpleNamespace(
                    reason="ok",
                    audio_data=_wav_bytes(),
                )
            )

    speech_module = types.ModuleType("azure.cognitiveservices.speech")
    speech_module.SpeechConfig = _SpeechConfig
    speech_module.SpeechSynthesisOutputFormat = types.SimpleNamespace(Riff24Khz16BitMonoPcm="riff")
    speech_module.ResultReason = types.SimpleNamespace(SynthesizingAudioCompleted="ok")
    speech_module.SpeechSynthesizer = Synth
    speech_module.CancellationDetails = lambda _: types.SimpleNamespace(
        reason="error", error_details="failure"
    )
    speech_module.audio = types.SimpleNamespace(
        AudioOutputConfig=lambda **_: (_ for _ in ()).throw(
            ValueError("default speaker needs to be explicitly activated")
        )
    )
    _install_fake_sdk(monkeypatch, speech_module)

    synthesizer = AzureSpeechSynthesizer(
        subscription_key="key",
        region="region",
        voice="en-IN-NeerjaNeural",
    )
    output = await synthesizer.synthesize(
        ssml="<speak>Hello</speak>", shot_plans=[], output_wav_path=None
    )
    assert output.wav_bytes
    boundaries = [event for event in output.events if event.event_type == "word_boundary"]
    assert boundaries
    assert boundaries[0].duration_ticks == 2_500_000


async def test_live_synth_wraps_initialization_failures(monkeypatch):
    class Synth:
        def __init__(self, *, speech_config: Any, audio_config: Any) -> None:
            del speech_config, audio_config
            raise ValueError("default speaker needs to be explicitly activated")

    speech_module = types.ModuleType("azure.cognitiveservices.speech")
    speech_module.SpeechConfig = _SpeechConfig
    speech_module.SpeechSynthesisOutputFormat = types.SimpleNamespace(Riff24Khz16BitMonoPcm="riff")
    speech_module.ResultReason = types.SimpleNamespace(SynthesizingAudioCompleted="ok")
    speech_module.SpeechSynthesizer = Synth
    speech_module.CancellationDetails = lambda _: types.SimpleNamespace(
        reason="error", error_details="failure"
    )
    _install_fake_sdk(monkeypatch, speech_module)

    synthesizer = AzureSpeechSynthesizer(
        subscription_key="key",
        region="region",
        voice="en-IN-NeerjaNeural",
    )
    with pytest.raises(SpeechSynthesisError, match="initialization failed"):
        await synthesizer.synthesize(
            ssml="<speak>Hello</speak>", shot_plans=[], output_wav_path=None
        )


async def test_live_synth_wraps_callback_failures(monkeypatch):
    class _BadOffset:
        def __int__(self) -> int:
            raise TypeError("cannot cast")

    class Synth(_BaseSynth):
        def __init__(self, *, speech_config: Any, audio_config: Any) -> None:
            super().__init__()
            del speech_config, audio_config

        def speak_ssml_async(self, _: str) -> _Future:
            self.bookmark_reached.emit(types.SimpleNamespace(text="id", audio_offset=_BadOffset()))
            return _Future(types.SimpleNamespace(reason="ok", audio_data=_wav_bytes()))

    speech_module = types.ModuleType("azure.cognitiveservices.speech")
    speech_module.SpeechConfig = _SpeechConfig
    speech_module.SpeechSynthesisOutputFormat = types.SimpleNamespace(Riff24Khz16BitMonoPcm="riff")
    speech_module.ResultReason = types.SimpleNamespace(SynthesizingAudioCompleted="ok")
    speech_module.SpeechSynthesizer = Synth
    speech_module.CancellationDetails = lambda _: types.SimpleNamespace(
        reason="error", error_details="failure"
    )
    _install_fake_sdk(monkeypatch, speech_module)

    synthesizer = AzureSpeechSynthesizer(
        subscription_key="key",
        region="region",
        voice="en-IN-NeerjaNeural",
    )
    with pytest.raises(SpeechSynthesisError, match="callback handling failed"):
        await synthesizer.synthesize(
            ssml="<speak>Hello</speak>", shot_plans=[], output_wav_path=None
        )


async def test_live_synth_reports_synthesis_cancellation_diagnostics(monkeypatch):
    class Synth(_BaseSynth):
        def __init__(self, *, speech_config: Any, audio_config: Any) -> None:
            super().__init__()
            del speech_config, audio_config

        def speak_ssml_async(self, _: str) -> _Future:
            return _Future(
                types.SimpleNamespace(
                    reason="Canceled",
                    result_id="abc-result-id",
                    cancellation_details=types.SimpleNamespace(
                        reason="Error",
                        error_code="ServiceError",
                        error_details="SSML parse error",
                    ),
                    audio_data=b"",
                )
            )

    speech_module = types.ModuleType("azure.cognitiveservices.speech")
    speech_module.SpeechConfig = _SpeechConfig
    speech_module.SpeechSynthesisOutputFormat = types.SimpleNamespace(Riff24Khz16BitMonoPcm="riff")
    speech_module.ResultReason = types.SimpleNamespace(SynthesizingAudioCompleted="ok")
    speech_module.SpeechSynthesizer = Synth
    speech_module.CancellationDetails = lambda _: (_ for _ in ()).throw(
        AssertionError("Recognition cancellation API should not be used")
    )
    speech_module.SpeechSynthesisCancellationDetails = lambda _: (_ for _ in ()).throw(
        AssertionError("Fallback cancellation API should not be needed when result has details")
    )
    _install_fake_sdk(monkeypatch, speech_module)

    synthesizer = AzureSpeechSynthesizer(
        subscription_key="key",
        region="region",
        voice="en-IN-NeerjaNeural",
    )
    with pytest.raises(SpeechSynthesisError, match="synthesis failed") as exc_info:
        await synthesizer.synthesize(
            ssml="<speak>Hello</speak>", shot_plans=[], output_wav_path=None
        )
    diagnostics = exc_info.value.diagnostics
    assert diagnostics["result_reason"] == "Canceled"
    assert diagnostics["cancellation_reason"] == "Error"
    assert diagnostics["error_code"] == "ServiceError"
    assert diagnostics["error_details"] == "SSML parse error"
    assert diagnostics["result_id"] == "abc-result-id"
