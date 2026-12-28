"""Small peak envelope from the exact committed narration WAV (not a simulated visual)."""

from __future__ import annotations

import io
import sys
import wave
from array import array


def waveform(wav_bytes: bytes, bins: int = 180) -> dict:
    if not 1 <= bins <= 512:
        raise ValueError("Invalid waveform resolution")
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        if wav.getsampwidth() != 2 or wav.getcomptype() != "NONE":
            raise ValueError("Expected 16-bit PCM narration")
        frames, rate, channels = wav.getnframes(), wav.getframerate(), wav.getnchannels()
        if not frames or not rate or not channels:
            raise ValueError("Empty narration")
        count = min(bins, frames)
        peaks = []
        for i in range(count):
            length = (i + 1) * frames // count - i * frames // count
            samples = array("h")
            samples.frombytes(wav.readframes(length))
            if sys.byteorder != "little":
                samples.byteswap()
            if len(samples) != length * channels:
                raise ValueError("Truncated narration samples")
            peaks.append(round(max(abs(min(samples)), abs(max(samples))) / 32768, 5))
    return {
        "sample_count": frames,
        "sample_rate_hz": rate,
        "channels": channels,
        "duration_seconds": frames / rate,
        "peaks": peaks,
    }
