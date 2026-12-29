"""M7: verify and materialize exact M5/M6 manifests, render locally, then publish verified MP4."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from backend.agents.cinematic_editor import direct_episode
from backend.agents.video_context import Snapshot, VideoFailed, compile_episode
from backend.agents.video_qc import verify_video
from backend.core.config import LlmProvider, Settings, StudioMode
from backend.providers.azure_llm import LanguageModel
from backend.providers.llm_factory import build_language_model
from backend.storage.workflow_state import StateConflict
from backend.workflows.boundary import StageBoundary, guarded_model
from backend.workflows.contracts import BlobPointer, EpisodeState, Stage
from backend.workflows.music import mix_still_water

_RENDER_ENTRY = Path(__file__).resolve().parents[2] / "renderer" / "remotion" / "render.mjs"


def _renderer_environment() -> dict[str, str]:
    # Renderer subprocess needs system/browser paths, not API/provider secrets.
    allowed = {
        "PATH",
        "HOME",
        "USERPROFILE",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "TAO_CHROMIUM",
    }
    return {name: value for name, value in os.environ.items() if name.upper() in allowed}


async def preflight_renderer() -> dict[str, str]:
    """Validate the installed renderer before any live M4/M5/M6 provider work.

    A wrapper on PATH is not proof the browser binary works. Check the version
    process. The Docker build must install the actual browser and fonts; never
    attempt a runtime browser download in a billed production execution.
    """
    env = _renderer_environment()

    def check() -> dict[str, str]:
        for command in ("node", "ffmpeg", "ffprobe"):
            if not shutil.which(command):
                raise VideoFailed(f"Required renderer runtime is missing: {command}")
        if (
            not _RENDER_ENTRY.is_file()
            or not (_RENDER_ENTRY.parent / "node_modules" / "@remotion" / "renderer").is_dir()
        ):
            raise VideoFailed("Install locked Remotion dependencies before executing production")
        explicit = env.get("TAO_CHROMIUM")
        candidates = (
            [explicit] if explicit else [shutil.which("google-chrome"), shutil.which("chromium")]
        )
        for executable in candidates:
            if not executable:
                continue
            try:
                result = subprocess.run(
                    [executable, "--version"],
                    env=env,
                    timeout=15,
                    capture_output=True,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if result.returncode == 0:
                env["TAO_CHROMIUM"] = executable
                return env
        raise VideoFailed("No working installed Chromium executable; configure TAO_CHROMIUM")

    return await asyncio.to_thread(check)


async def render_remotion(out: Path, scale: float, concurrency: int) -> None:
    env = await preflight_renderer()
    proc = await asyncio.create_subprocess_exec(
        "node",
        str(_RENDER_ENTRY),
        str(out),
        str(scale),
        str(concurrency),
        cwd=str(_RENDER_ENTRY.parent),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    log_tail = bytearray()

    async def drain() -> None:
        assert proc.stdout is not None
        while True:
            chunk = await proc.stdout.read(8192)
            if not chunk:
                break
            log_tail.extend(chunk)
            if len(log_tail) > 16000:
                del log_tail[:-16000]
            # Bounded log updated during actual rendering; future UI can expose safe progress.
            await asyncio.to_thread((out / "renderer.log").write_bytes, bytes(log_tail))
        await proc.wait()

    try:
        await asyncio.wait_for(drain(), timeout=1200)
    except (TimeoutError, asyncio.CancelledError):
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    if proc.returncode:
        raise VideoFailed("Remotion local rendering failed")


@dataclass(frozen=True)
class VideoRuntime:
    mode: StudioMode
    editor: Callable[[], LanguageModel] | None
    render: Callable[[Path, float, int], Awaitable[None]] = render_remotion
    concurrency: int = 2

    def __post_init__(self) -> None:
        if not 1 <= self.concurrency <= 8:
            raise ValueError("Renderer concurrency must be 1..8")

    @classmethod
    def live(cls, settings: Settings) -> VideoRuntime:
        if settings.studio_mode != StudioMode.LIVE:
            raise StateConflict("Live video editor requires configured live mode")

        def editor() -> LanguageModel:
            configured = settings.model_copy(
                update={
                    "llm_max_calls": 2,
                    "llm_max_total_tokens": 125_000,
                    "llm_max_output_tokens": 12000,
                }
            )
            return build_language_model(configured, provider=LlmProvider.AZURE, authorize_paid=True)

        return cls(StudioMode.LIVE, editor)


async def _write_snapshot(work: StageBoundary, root: Path, refs: list[BlobPointer]) -> None:
    for ref in refs:
        # BlobPointer keys are validated canonical revision paths; do not scan/download
        # arbitrary archives or any other episode's files into this render directory.
        raw = await work.load_bytes(ref)

        def write(path: Path, content: bytes, scratch: Path) -> None:
            if not path.resolve().is_relative_to(scratch.resolve()):
                raise StateConflict("Render snapshot path escapes scratch directory")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

        await asyncio.to_thread(write, root / "artifacts" / ref.key, raw, root)


async def run_video_stage(work: StageBoundary, runtime: VideoRuntime) -> EpisodeState:
    c = work.coordinator
    state = await work.start(Stage.M7)
    if state.input.mode != runtime.mode.value:
        raise StateConflict("M7 runtime mode differs from approved episode")
    demo = runtime.mode == StudioMode.DEMO
    manifests = {
        stage: await c.read_manifest(state, stage, verify_outputs=False)
        for stage in (Stage.M2, Stage.M3, Stage.M4, Stage.M5, Stage.M6)
    }
    m3, m5, m6 = (manifests[s] for s in (Stage.M3, Stage.M5, Stage.M6))
    if not state.approval or state.approval.script != m3.outputs["script"]:
        raise StateConflict("M7 source is not the approved script")
    # Source pins are application run UUIDs; draft stages share one, produce stages another.
    pins = {stage.value.lower(): str(manifest.run_id) for stage, manifest in manifests.items()}
    refs = [m5.outputs["narration_master"], m5.outputs["measured_timeline"]]
    required = {"context", "report", "asset_manifest", "shot_manifest", "direction"}
    if not required <= m6.outputs.keys():
        raise StateConflict("M6 manifest lacks required compiler inputs")
    refs.extend(
        pointer
        for role, pointer in m6.outputs.items()
        if role in required | {"sequence", "inserts"} or role.startswith(("source_", "asset_"))
    )
    prefix = work.key("attempts", "video-01")
    outputs: dict[str, BlobPointer] = {}
    with TemporaryDirectory(prefix="tao-render-") as temp:
        root = Path(temp)
        snaproot = root / "snapshots"
        out = root / "render"
        try:
            await _write_snapshot(work, snaproot, refs)
            with Snapshot(snaproot) as snapshot:
                plan = await asyncio.to_thread(
                    compile_episode,
                    snapshot,
                    snapshot,
                    f"{work.episode_id}/{work.revision}",
                    out,
                    pins,
                    allow_synthetic_demo=demo,
                )
                if not demo:
                    if runtime.editor is None:
                        raise StateConflict("Live M7 requires the creative cinematographer")
                    async with guarded_model(
                        runtime.editor(), work, Stage.M7, role="cinematographer"
                    ) as llm:
                        plan = await direct_episode(llm, snapshot, plan, out, "creative")
            await work.check(Stage.M7)
            meta = {
                "role": "renderer",
                "provider": "Remotion",
                "model": "renderer",
                "call_id": str(uuid4()),
            }
            await work.event(Stage.M7, "model_activity", {**meta, "phase": "started"})
            try:
                await runtime.render(out, state.input.preview_scale, runtime.concurrency)
                report = await asyncio.to_thread(verify_video, out, plan, state.input.preview_scale)
            except Exception:
                await work.event(Stage.M7, "model_activity", {**meta, "phase": "failed"})
                raise
            await work.event(Stage.M7, "model_activity", {**meta, "phase": "completed"})
            if not demo and report["audio_sync"].get("silent_source"):
                raise VideoFailed("Live narration unexpectedly silent")
            if bool(report.get("demo")) != demo:
                raise VideoFailed("Rendered report execution mode differs")
        except (VideoFailed, TimeoutError) as exc:
            diagnostic = await work.json_pointer(
                prefix + "/production_failure.json",
                {"code": "render_or_verification_failed", "error_type": type(exc).__name__},
            )
            failure_outputs = {"diagnostic": diagnostic}
            for role, name, content_type in (
                ("failed_plan", "render_plan.json", "application/json"),
                ("renderer_log", "renderer.log", "text/plain"),
            ):
                file = out / name
                if file.is_file() and file.stat().st_size:
                    ref = await c.artifacts.put_bytes(
                        prefix + "/" + name,
                        await asyncio.to_thread(file.read_bytes),
                        content_type=content_type,
                    )
                    failure_outputs[role] = BlobPointer(
                        key=ref.key, sha256=ref.sha256, size=ref.size, content_type=ref.content_type
                    )
            return await work.publish(
                Stage.M7,
                failure_outputs,
                failure_reason="render_or_verification_failed",
            )

        # Preserve the strict narration-only verification; a music mix is a
        # separate derived artifact and never overwrites that verified master.
        music_warnings = []
        mixed = False
        if not demo:
            await work.event(Stage.M7, "music_mix", {"phase": "started", "track": "Still Water"})
            try:
                music_report = await asyncio.to_thread(
                    mix_still_water, out / "review.mp4", out / "review_with_music.mp4"
                )
                await asyncio.to_thread(
                    (out / "music_report.json").write_text,
                    json.dumps(music_report, indent=2),
                    encoding="utf-8",
                )
                mixed = True
                await work.event(
                    Stage.M7, "music_mix", {"phase": "completed", "track": "Still Water"}
                )
            except (ValueError, OSError, subprocess.SubprocessError, KeyError, StopIteration):
                # Do not throw away a correctly rendered reel or retry paid stages
                # because an optional local post-processing mix failed.
                music_warnings.append("background_music_mix_failed")
                await work.event(Stage.M7, "music_mix", {"phase": "failed", "track": "Still Water"})
        # Only a successfully verified preview reaches this point.
        files = {
            "video": ("review.mp4", "video/mp4"),
            "render_report": ("render_report.json", "application/json"),
            "plan": ("render_plan.json", "application/json"),
            "motion_plan": ("motion_plan.json", "application/json"),
            "editor_report": ("editor_report.json", "application/json"),
            "renderer_log": ("renderer.log", "text/plain"),
        }
        if mixed:
            files["music_video"] = ("review_with_music.mp4", "video/mp4")
            files["music_report"] = ("music_report.json", "application/json")
        for role, (name, media_type) in files.items():
            file = out / name
            if not file.is_file():
                if role in {"video", "render_report", "plan"}:
                    raise StateConflict(f"Missing required verified render artifact: {role}")
                continue
            ref = await c.artifacts.put_bytes(
                prefix + "/" + name,
                await asyncio.to_thread(file.read_bytes),
                content_type=media_type,
            )
            outputs[role] = BlobPointer(
                key=ref.key, sha256=ref.sha256, size=ref.size, content_type=ref.content_type
            )
        if report["sha256"] != outputs["video"].sha256:
            raise StateConflict("Encoded video differs from verified report")
        # Checkpoint final video after successful technical verification. Never publish externally.
        return await work.publish(
            Stage.M7,
            outputs,
            warnings=["private_review_required"]
            + (["synthetic_demo"] if demo else [])
            + music_warnings,
        )
