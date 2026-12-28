"""Verifies the produced MP4; FFmpeg is used solely for media inspection/decoding."""

from __future__ import annotations

import array
import json
import math
import subprocess
import wave
from pathlib import Path

from backend.agents.video_context import VideoFailed, digest


def _envelope(samples: array.array, block: int) -> list[float]:
    return [
        math.sqrt(sum(s * s for s in samples[i : i + block]) / len(samples[i : i + block]))
        for i in range(0, len(samples), block)
    ]


def envelope_alignment(original: array.array, decoded: array.array, rate: int) -> dict:
    """Tolerate lossy AAC; independently detect drift or wrong/missing narration."""
    block = rate // 100
    x, y = _envelope(original, block), _envelope(decoded, block)
    if max(x, default=0) < 2:
        if max(y, default=0) > 10:
            raise VideoFailed("Unexpected audio in silent fixture")
        return {"envelope_correlation": None, "lag_seconds": 0, "silent_source": True}
    scores = []
    for offset in range(-10, 11):
        a, b = (
            x[max(0, -offset) : min(len(x), len(y) - offset)],
            y[max(0, offset) : min(len(y), len(x) + offset)],
        )
        n = min(len(a), len(b))
        if n < 5:
            continue
        a, b = a[:n], b[:n]
        ma, mb = sum(a) / n, sum(b) / n
        numerator = sum((v - ma) * (w - mb) for v, w in zip(a, b, strict=True))
        denominator = math.sqrt(sum((v - ma) ** 2 for v in a) * sum((w - mb) ** 2 for w in b))
        if denominator:
            scores.append((numerator / denominator, offset))
    if not scores:
        raise VideoFailed("Rendered audio has no speech envelope")
    corr, offset = max(scores)
    if corr < 0.95 or abs(offset * block / rate) > 1 / 30 + 0.001:
        raise VideoFailed(
            f"Rendered narration alignment failed: correlation {corr:.3f}, "
            f"lag {offset * block / rate:.3f}s"
        )
    return {
        "envelope_correlation": round(corr, 6),
        "lag_seconds": offset * block / rate,
        "silent_source": False,
    }


def verify_video(out: Path, plan: dict, scale: float) -> dict:
    media = out / "review.mp4"
    probe = json.loads(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(media)],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    video = next(s for s in probe["streams"] if s["codec_type"] == "video")
    audio = next(s for s in probe["streams"] if s["codec_type"] == "audio")
    if (int(video["width"]), int(video["height"])) != (
        int(plan["width"] * scale),
        int(plan["height"] * scale),
    ):
        raise VideoFailed("Rendered video dimensions differ from plan")
    if int(video["nb_frames"]) != plan["duration_frames"]:
        raise VideoFailed("Rendered video frame count differs from plan")
    duration = plan["total_samples"] / plan["sample_rate_hz"]
    if not 0 <= float(video["duration"]) - duration < 1 / plan["fps"] + 0.0001:
        raise VideoFailed("Rendered picture duration differs from measured audio clock")
    # AAC packets at 24kHz are 1024 samples. Remotion pads the final picture
    # frame and the codec may pad another packet or two. Inspect the decoded
    # tail to distinguish legitimate silent packet padding from extra speech.
    packet_allowance = 2 * 1024 / plan["sample_rate_hz"]
    if not 0 <= float(audio["duration"]) - duration <= 1 / plan["fps"] + packet_allowance:
        raise VideoFailed("Rendered audio duration unexpectedly differs from measured WAV")
    wav = out / "public/media/narration.wav"
    if digest(wav.read_bytes()) != plan["audio"]["sha256"]:
        raise VideoFailed("Prepared source WAV changed")
    original = array.array("h")
    with wave.open(str(wav), "rb") as f:
        original.frombytes(f.readframes(f.getnframes()))
    result = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(media),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(plan["sample_rate_hz"]),
            "-f",
            "s16le",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
    )
    decoded = array.array("h")
    decoded.frombytes(result.stdout)
    padding = len(decoded) - len(original)
    if not 0 <= padding <= math.ceil(plan["sample_rate_hz"] / plan["fps"]) + 2 * 1024:
        raise VideoFailed("Decoded MP4 narration sample count unexpectedly differs")
    tail = decoded[len(original) :]
    tail_rms = math.sqrt(sum(x * x for x in tail) / len(tail)) / 32768 if tail else 0
    tail_db = 20 * math.log10(max(tail_rms, 1e-12))
    if tail_db > -55:
        raise VideoFailed("Rendered audio contains non-silent unexpected padding")
    sync = envelope_alignment(original, decoded, plan["sample_rate_hz"])
    report = {
        "status": "ready_with_warnings" if plan["publication_blocked"] else "ready_for_review",
        "publication_blocked": plan["publication_blocked"],
        "quality_warnings": plan["quality_warnings"],
        "audio_warnings": plan["audio_warnings"],
        "frames": plan["duration_frames"],
        "duration_seconds": float(video["duration"]),
        "audio_duration_seconds": float(audio["duration"]),
        "decoded_audio_samples": len(decoded),
        "decoded_silent_codec_padding_samples": padding,
        "decoded_silent_codec_padding_seconds": padding / plan["sample_rate_hz"],
        "decoded_padding_rms_dbfs": round(tail_db, 2),
        "audio_sync": sync,
        **({"demo": True} if plan.get("demo") is True else {}),
        "sha256": digest(media.read_bytes()),
        "scale": scale,
        "editor": plan["editor"],
        "motion_mode": plan["motion_mode"],
        "pinned_runs": plan["pinned_runs"],
        "source_audio_sha256": plan["audio"]["sha256"],
        "selected_asset_sha256": {
            c["asset_id"]: c["asset_sha256"] for c in plan["cues"] if c["asset_id"]
        },
        "review_file": "review.mp4",
    }
    (out / "render_report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report
