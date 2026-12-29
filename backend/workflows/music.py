"""Optional post-render mix using the owner's approved original Still Water bed."""

from __future__ import annotations

import json
import math
import subprocess
from hashlib import sha256
from pathlib import Path

STILL_WATER = Path(__file__).resolve().parents[1] / "assets" / "still-water-loop.mp3"
MUSIC_GAIN = 0.17
VOICE_GAIN = 0.92
MUSIC_NAME = "Still Water"


def _probe(path: Path) -> dict:
    return json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            timeout=20,
        )
    )


def _video_digest(path: Path) -> str:
    """Hash encoded video packets, not the container or its mixed audio."""
    return subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-c:v",
            "copy",
            "-f",
            "hash",
            "-hash",
            "sha256",
            "-",
        ],
        timeout=60,
        text=True,
    ).strip()


def mix_still_water(original: Path, target: Path, *, music: Path = STILL_WATER) -> dict:
    """Copy picture packets exactly and mix an uninterrupted bed for the reel's full duration.

    The verified narration-only master is preserved. Music has headroom and
    one fade at either end of the full reel, not each music loop.
    """
    if original.resolve() == target.resolve():
        raise ValueError("Original reel must not be overwritten")
    if not music.is_file():
        raise ValueError("Approved background music is missing")
    before = _probe(original)
    video = next(s for s in before["streams"] if s["codec_type"] == "video")
    duration = float(video.get("duration") or before["format"]["duration"])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Invalid reel duration")
    fade = min(1.5, duration / 4)
    fade_out = duration - fade
    filter_graph = (
        f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,"
        f"volume={VOICE_GAIN},apad,atrim=duration={duration:.6f}[voice];"
        f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,"
        f"atrim=duration={duration:.6f},asetpts=PTS-STARTPTS,volume={MUSIC_GAIN},"
        f"afade=t=in:st=0:d={fade:.6f},"
        f"afade=t=out:st={fade_out:.6f}:d={fade:.6f}[bed];"
        "[voice][bed]amix=inputs=2:duration=first:normalize=0:dropout_transition=0[mix]"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(original),
            "-stream_loop",
            "-1",
            "-i",
            str(music),
            "-filter_complex",
            filter_graph,
            "-map",
            "0:v:0",
            "-map",
            "[mix]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-t",
            f"{duration:.6f}",
            "-movflags",
            "+faststart",
            str(target),
        ],
        timeout=max(120, int(duration * 2)),
        check=True,
        capture_output=True,
    )
    after = _probe(target)
    mixed_video = next(s for s in after["streams"] if s["codec_type"] == "video")
    mixed_audio = next(s for s in after["streams"] if s["codec_type"] == "audio")
    if _video_digest(original) != _video_digest(target):
        raise ValueError("Music mix changed encoded picture packets")
    if mixed_video.get("nb_frames") != video.get("nb_frames"):
        raise ValueError("Music mix changed video frame count")
    if abs(float(mixed_audio["duration"]) - duration) > 0.1:
        raise ValueError("Music mix audio clock differs from original picture")
    return {
        "music": MUSIC_NAME,
        "music_sha256": sha256(music.read_bytes()).hexdigest(),
        "music_gain": MUSIC_GAIN,
        "voice_gain": VOICE_GAIN,
        "duration_seconds": duration,
        "fade_in_seconds": fade,
        "fade_out_seconds": fade,
        "original_sha256": sha256(original.read_bytes()).hexdigest(),
        "mixed_sha256": sha256(target.read_bytes()).hexdigest(),
        "picture_packets_unchanged": True,
    }
