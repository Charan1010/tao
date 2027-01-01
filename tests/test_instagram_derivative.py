"""FFmpeg offline test with synthetic colour bars and silence; no protected media."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from uuid import uuid4

import pytest

from backend.providers.instagram import PublishError
from backend.storage.interface import revision_key, sha256_hex
from backend.storage.local import LocalArtifactStore
from backend.workflows.contracts import BlobPointer
from backend.workflows.instagram_derivative import (
    make_instagram_derivative,
    verify_instagram_derivative,
)

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg tools unavailable"
)


@pytest.fixture
def media(tmp_path):
    path = tmp_path / "synthetic.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=288x512:rate=30",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-t",
            "4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-y",
            str(path),
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    return path.read_bytes()


async def test_exact_private_derivative_and_reproducible_proof(tmp_path, media):
    artifacts = LocalArtifactStore(tmp_path)
    episode = uuid4()
    source = BlobPointer(
        key=revision_key(str(episode), 1, "render", "final.mp4"),
        sha256=sha256_hex(media),
        size=len(media),
        content_type="video/mp4",
    )
    await artifacts.put_bytes(source.key, media, content_type="video/mp4")
    result = await make_instagram_derivative(
        artifacts,
        episode_id=episode,
        revision=1,
        source=source,
    )
    assert result.proof.source == source
    assert result.proof.derivative.sha256 != source.sha256
    assert result.proof.source_duration_ms == 4000
    assert abs(result.proof.derivative_duration_ms - 4000) <= 100
    proof, data = await verify_instagram_derivative(
        artifacts,
        episode_id=episode,
        revision=1,
        source=source,
        proof_pointer=result.proof_pointer,
    )
    assert proof == result.proof and sha256_hex(data) == proof.derivative.sha256
    assert await artifacts.get_bytes(source.key) == media
    # Wrong source identity cannot use a real proof.
    with pytest.raises(PublishError):
        await verify_instagram_derivative(
            artifacts,
            episode_id=episode,
            revision=1,
            source=source.model_copy(update={"sha256": "a" * 64}),
            proof_pointer=result.proof_pointer,
        )


async def test_digest_mismatch_rejected_before_media_operation(tmp_path, media):
    artifacts = LocalArtifactStore(tmp_path)
    episode = uuid4()
    source = BlobPointer(
        key=revision_key(str(episode), 1, "render", "final.mp4"),
        sha256="a" * 64,
        size=len(media),
        content_type="video/mp4",
    )
    await artifacts.put_bytes(source.key, media, content_type="video/mp4")
    with pytest.raises(PublishError, match="digest mismatch"):
        await make_instagram_derivative(
            artifacts,
            episode_id=episode,
            revision=1,
            source=source,
        )


async def test_missing_audio_fails_closed(tmp_path):
    path = tmp_path / "silent-no-stream.mp4"
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=288x512:rate=30",
            "-t",
            "4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-an",
            "-y",
            str(path),
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    data = path.read_bytes()
    artifacts = LocalArtifactStore(tmp_path)
    episode = uuid4()
    source = BlobPointer(
        key=revision_key(str(episode), 1, "render", "final.mp4"),
        sha256=sha256_hex(data),
        size=len(data),
        content_type="video/mp4",
    )
    await artifacts.put_bytes(source.key, data, content_type="video/mp4")
    with pytest.raises(PublishError):
        await make_instagram_derivative(
            artifacts,
            episode_id=episode,
            revision=1,
            source=source,
        )


def test_shared_deadline_restricts_subprocess_and_prevents_late_start(monkeypatch):
    from types import SimpleNamespace

    from backend.workflows import instagram_derivative

    calls = []
    monkeypatch.setattr(instagram_derivative.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(
        instagram_derivative.subprocess,
        "run",
        lambda *args, **kwargs: calls.append(kwargs["timeout"]) or SimpleNamespace(stdout=b"ok"),
    )
    assert instagram_derivative._run(["ffprobe"], timeout=30, deadline=104.0) == b"ok"
    assert calls == [4.0]
    with pytest.raises(PublishError, match="deadline"):
        instagram_derivative._run(["ffprobe"], timeout=30, deadline=99.0)
    assert calls == [4.0]
