"""No inference: validate a continuous approved bed and lossless picture copy."""

import hashlib
import shutil
import subprocess

import pytest

from backend.workflows.music import MUSIC_GAIN, STILL_WATER, mix_still_water

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="FFmpeg runtime is not installed",
)


@pytest.mark.parametrize("seconds", [15, 43])
def test_still_water_mix_preserves_picture_and_voice_master(tmp_path, seconds):
    source = tmp_path / "review.mp4"
    mixed = tmp_path / "review_with_music.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=blue:s=96x96:r=24:d={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate=48000:duration={seconds}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(source),
        ],
        check=True,
        capture_output=True,
    )
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    report = mix_still_water(source, mixed)
    assert report["picture_packets_unchanged"] is True
    assert report["original_sha256"] == before
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    assert report["mixed_sha256"] == hashlib.sha256(mixed.read_bytes()).hexdigest()
    assert report["music_sha256"] == hashlib.sha256(STILL_WATER.read_bytes()).hexdigest()
    assert report["duration_seconds"] == pytest.approx(seconds, abs=0.05)
    assert report["music_gain"] == MUSIC_GAIN < 0.2
    assert report["fade_in_seconds"] == report["fade_out_seconds"] == 1.5
    assert mixed.stat().st_size > 0
