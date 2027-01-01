"""Private Instagram-conforming derivative of exact M7 output; never publishes."""

from __future__ import annotations

import asyncio
import json
import math
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.providers.instagram import PublishError, validate_video
from backend.storage.interface import ArtifactStore, json_bytes, revision_key, sha256_hex
from backend.workflows.contracts import BlobPointer, Sha256
from backend.workflows.daily import FrozenModel

MAX_BYTES = 300_000_000
PROFILE = "instagram-mp4-copy-video-aac128-faststart-v1"
DURATION_TOLERANCE_MS = 100


class DerivativeProof(FrozenModel):
    profile: Literal["instagram-mp4-copy-video-aac128-faststart-v1"] = PROFILE
    episode_id: UUID
    revision: int = Field(ge=1, le=9999)
    source: BlobPointer
    derivative: BlobPointer
    source_duration_ms: int = Field(ge=3000, le=900_000)
    derivative_duration_ms: int = Field(ge=3000, le=900_000)
    source_video_duration_ms: int = Field(gt=0)
    derivative_video_duration_ms: int = Field(gt=0)
    source_audio_duration_ms: int = Field(gt=0)
    derivative_audio_duration_ms: int = Field(gt=0)
    copied_video_packet_sha256: Sha256

    @model_validator(mode="after")
    def lineage(self) -> DerivativeProof:
        prefix = revision_key(str(self.episode_id), self.revision) + "/"
        if (
            not self.source.key.startswith(prefix)
            or not self.derivative.key.startswith(prefix + "m8-instagram/")
            or self.source.key == self.derivative.key
            or self.source.content_type != "video/mp4"
            or self.derivative.content_type != "video/mp4"
            or max(self.source.size, self.derivative.size) > MAX_BYTES
            or abs(self.source_duration_ms - self.derivative_duration_ms) > DURATION_TOLERANCE_MS
            or abs(self.source_video_duration_ms - self.derivative_video_duration_ms)
            > DURATION_TOLERANCE_MS
            or abs(self.source_audio_duration_ms - self.derivative_audio_duration_ms)
            > DURATION_TOLERANCE_MS
        ):
            raise ValueError("Invalid Instagram derivative lineage")
        expected = revision_key(
            str(self.episode_id),
            self.revision,
            "m8-instagram",
            self.derivative.sha256 + ".mp4",
        )
        if self.derivative.key != expected:
            raise ValueError("Derivative key must be content-addressed")
        return self


@dataclass(frozen=True)
class DerivativeResult:
    proof: DerivativeProof
    proof_pointer: BlobPointer


@dataclass(frozen=True)
class MediaProbe:
    duration_ms: int
    video_duration_ms: int
    audio_duration_ms: int
    width: int
    height: int
    video_codec: str
    frame_rate: Fraction
    video_packet_sha256: str


def _remaining(deadline: float, maximum: float) -> float:
    remaining = min(maximum, deadline - time.monotonic())
    if remaining <= 0:
        raise PublishError("Instagram derivative operation deadline expired")
    return remaining


def _run(args: list[str], timeout: int, *, deadline: float) -> bytes:
    try:
        result = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=_remaining(deadline, timeout),
        )
        return result.stdout
    except (OSError, subprocess.SubprocessError):
        # Do not log local filenames, media metadata or subprocess stderr.
        raise PublishError("Instagram derivative media operation failed") from None


def _duration(value: str) -> int:
    duration = float(value)
    if not math.isfinite(duration) or not 0 < duration <= 900:
        raise ValueError
    return round(duration * 1000)


def _probe(path: Path, *, deadline: float) -> MediaProbe:
    try:
        info = json.loads(
            _run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_format",
                    "-show_streams",
                    "-of",
                    "json",
                    str(path),
                ],
                timeout=30,
                deadline=deadline,
            )
        )
        format_names = info["format"]["format_name"].split(",")
        video = [s for s in info["streams"] if s["codec_type"] == "video"]
        audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
        if not {"mp4", "mov"}.intersection(format_names) or len(video) != 1 or len(audio) != 1:
            raise ValueError
        v, a = video[0], audio[0]
        width, height = int(v["width"]), int(v["height"])
        fps = Fraction(v["avg_frame_rate"])
        duration = _duration(info["format"]["duration"])
        vduration = _duration(v["duration"])
        aduration = _duration(a["duration"])
        if (
            not 3_000 <= duration <= 900_000
            or not 0 < width <= 1920
            or not 0 < height <= 3840
            or abs(width / height - 9 / 16) >= 0.02
            or v["codec_name"] not in {"h264", "hevc"}
            or not 23 <= fps <= 60
            or abs(vduration - duration) > DURATION_TOLERANCE_MS
            or abs(aduration - duration) > DURATION_TOLERANCE_MS
        ):
            raise ValueError
        # The hash muxer with stream copy hashes encoded video packets, not decoded pixels.
        video_hash = (
            _run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(path),
                    "-map",
                    "0:v:0",
                    "-c",
                    "copy",
                    "-f",
                    "hash",
                    "-hash",
                    "sha256",
                    "-",
                ],
                timeout=45,
                deadline=deadline,
            )
            .decode("ascii")
            .strip()
        )
        if not re.fullmatch(r"SHA256=[0-9a-f]{64}", video_hash):
            raise ValueError
        return MediaProbe(
            duration,
            vduration,
            aduration,
            width,
            height,
            v["codec_name"],
            fps,
            video_hash.split("=")[1],
        )
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        raise PublishError("Instagram derivative input/output probe failed") from None


def _compare(before: MediaProbe, after: MediaProbe) -> None:
    if (
        before.video_packet_sha256 != after.video_packet_sha256
        or (before.width, before.height, before.video_codec, before.frame_rate)
        != (after.width, after.height, after.video_codec, after.frame_rate)
        or abs(before.duration_ms - after.duration_ms) > DURATION_TOLERANCE_MS
        or abs(before.video_duration_ms - after.video_duration_ms) > DURATION_TOLERANCE_MS
        or abs(before.audio_duration_ms - after.audio_duration_ms) > DURATION_TOLERANCE_MS
    ):
        raise PublishError("Instagram derivative changed video packets or duration")


def _transcode(data: bytes, deadline: float) -> tuple[bytes, MediaProbe, MediaProbe]:
    with tempfile.TemporaryDirectory() as directory:
        original = Path(directory) / "source.mp4"
        derivative = Path(directory) / "derivative.mp4"
        original.write_bytes(data)
        before = _probe(original, deadline=deadline)
        _run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(original),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0",
                "-map_metadata",
                "-1",
                "-map_chapters",
                "-1",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-movflags",
                "+faststart",
                "-fs",
                str(MAX_BYTES),
                "-y",
                str(derivative),
            ],
            timeout=120,
            deadline=deadline,
        )
        validate_video(derivative, timeout=_remaining(deadline, 30))
        after = _probe(derivative, deadline=deadline)
        _compare(before, after)
        if not 0 < derivative.stat().st_size <= MAX_BYTES:
            raise PublishError("Instagram derivative size exceeds bound")
        _remaining(deadline, 1)
        return derivative.read_bytes(), before, after


def _verify_pair(
    source: bytes, derivative: bytes, deadline: float
) -> tuple[MediaProbe, MediaProbe]:
    with tempfile.TemporaryDirectory() as directory:
        first, second = Path(directory) / "source.mp4", Path(directory) / "derivative.mp4"
        first.write_bytes(source)
        second.write_bytes(derivative)
        validate_video(second, timeout=_remaining(deadline, 30))
        before, after = _probe(first, deadline=deadline), _probe(second, deadline=deadline)
        _compare(before, after)
        return before, after


async def _exact(artifacts: ArtifactStore, pointer: BlobPointer) -> bytes:
    if pointer.content_type != "video/mp4" or not 0 < pointer.size <= MAX_BYTES:
        raise PublishError("Invalid private video artifact")
    try:
        data = await artifacts.get_bytes(pointer.key)
    except Exception:
        raise PublishError("Private source video unavailable") from None
    if len(data) != pointer.size or sha256_hex(data) != pointer.sha256:
        raise PublishError("Private video artifact digest mismatch")
    return data


def _proof(
    episode_id: UUID,
    revision: int,
    source: BlobPointer,
    derivative: BlobPointer,
    before: MediaProbe,
    after: MediaProbe,
) -> DerivativeProof:
    return DerivativeProof(
        episode_id=episode_id,
        revision=revision,
        source=source,
        derivative=derivative,
        source_duration_ms=before.duration_ms,
        derivative_duration_ms=after.duration_ms,
        source_video_duration_ms=before.video_duration_ms,
        derivative_video_duration_ms=after.video_duration_ms,
        source_audio_duration_ms=before.audio_duration_ms,
        derivative_audio_duration_ms=after.audio_duration_ms,
        copied_video_packet_sha256=before.video_packet_sha256,
    )


async def make_instagram_derivative(
    artifacts: ArtifactStore,
    *,
    episode_id: UUID,
    revision: int,
    source: BlobPointer,
    max_seconds: int = 300,
) -> DerivativeResult:
    """Source pointer must come from independently verified M7 manifest."""
    prefix = revision_key(str(episode_id), revision) + "/"
    if not source.key.startswith(prefix):
        raise PublishError("Instagram derivative source belongs to another revision")
    if type(max_seconds) is not int or not 1 <= max_seconds <= 3600:
        raise PublishError("Invalid derivative operation deadline")
    deadline = time.monotonic() + max_seconds
    exact = await _exact(artifacts, source)
    data, before, after = await asyncio.to_thread(_transcode, exact, deadline)
    _remaining(deadline, 1)
    digest = sha256_hex(data)
    key = revision_key(str(episode_id), revision, "m8-instagram", digest + ".mp4")
    raw = await artifacts.put_bytes(key, data, content_type="video/mp4")
    derivative = BlobPointer(
        key=raw.key, sha256=raw.sha256, size=raw.size, content_type=raw.content_type
    )
    if derivative.key != key or derivative.sha256 != digest or derivative.size != len(data):
        raise PublishError("Instagram derivative storage receipt mismatch")
    proof = _proof(episode_id, revision, source, derivative, before, after)
    proof_bytes = json_bytes(proof.model_dump(mode="json"))
    proof_key = revision_key(
        str(episode_id), revision, "m8-instagram", sha256_hex(proof_bytes) + ".json"
    )
    pointer = await artifacts.put_bytes(proof_key, proof_bytes, content_type="application/json")
    proof_pointer = BlobPointer(
        key=pointer.key,
        sha256=pointer.sha256,
        size=pointer.size,
        content_type=pointer.content_type,
    )
    if (
        proof_pointer.key != proof_key
        or proof_pointer.sha256 != sha256_hex(proof_bytes)
        or proof_pointer.size != len(proof_bytes)
    ):
        raise PublishError("Instagram derivative proof storage receipt mismatch")
    return DerivativeResult(proof, proof_pointer)


async def verify_instagram_derivative(
    artifacts: ArtifactStore,
    *,
    source: BlobPointer,
    proof_pointer: BlobPointer,
    episode_id: UUID,
    revision: int,
    max_seconds: int = 180,
) -> tuple[DerivativeProof, bytes]:
    """Reconstruct proof from exact current source, derivative bytes, packet hashes and probes."""
    expected = revision_key(
        str(episode_id), revision, "m8-instagram", proof_pointer.sha256 + ".json"
    )
    if (
        proof_pointer.key != expected
        or proof_pointer.content_type != "application/json"
        or proof_pointer.size > 100_000
    ):
        raise PublishError("Invalid Instagram derivative proof pointer")
    raw = await artifacts.get_bytes(proof_pointer.key)
    if len(raw) != proof_pointer.size or sha256_hex(raw) != proof_pointer.sha256:
        raise PublishError("Instagram derivative proof digest mismatch")
    try:
        proof = DerivativeProof.model_validate_json(raw)
    except ValueError:
        raise PublishError("Invalid derivative proof") from None
    if (proof.episode_id, proof.revision, proof.source) != (episode_id, revision, source):
        raise PublishError("Instagram derivative proof source mismatch")
    if type(max_seconds) is not int or not 1 <= max_seconds <= 3600:
        raise PublishError("Invalid derivative verification deadline")
    deadline = time.monotonic() + max_seconds
    exact = await _exact(artifacts, source)
    derivative = await _exact(artifacts, proof.derivative)
    before, after = await asyncio.to_thread(_verify_pair, exact, derivative, deadline)
    if _proof(episode_id, revision, source, proof.derivative, before, after) != proof:
        raise PublishError("Instagram derivative proof does not reproduce")
    return proof, derivative
