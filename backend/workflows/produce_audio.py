"""First half of the produce job: approved M3 -> real M4 -> measured M5.

These stages are shared by the eventual full produce entrypoint. The public job CLI
continues to reject produce until M6 and M7 are wired into the same execution.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from backend.agents.audio import (
    AudioFailed,
    persist_audio_failure,
    persist_audio_result,
    run_audio_pipeline,
)
from backend.agents.storyboard import (
    StoryboardContext,
    StoryboardFailed,
    StoryboardPlanner,
    persist_storyboard_result,
    prepare_storyboard_context,
)
from backend.agents.verse_recitation import DEFAULT_VERSE_VOICE
from backend.core.config import Settings, StudioMode
from backend.core.models import EpisodeStatus, JobMode
from backend.providers.azure_llm import LanguageModel
from backend.providers.azure_speech import (
    AzureSpeechSynthesizer,
    ShotSynthesisPlan,
    SpeechSynthesisOutput,
    SpeechSynthesizer,
)
from backend.providers.llm_factory import build_language_model
from backend.storage.workflow_state import StateConflict
from backend.workflows.boundary import StageBoundary, guarded_model
from backend.workflows.contracts import BlobPointer, EpisodeState, Stage
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.waveform import waveform

# The owner explicitly selected this profile in actual voice auditions.
NARRATION_VOICE = "en-US-Andrew:DragonHDOmniLatestNeural"
VERSE_VOICE = DEFAULT_VERSE_VOICE
VERSE_DELIVERY = "measured"
MAX_PORTRAIT_SECONDS = 180.0


@dataclass(frozen=True)
class ProduceAudioRuntime:
    mode: StudioMode
    storyboard_model: Callable[[StoryboardContext], LanguageModel]
    narration_model: Callable[[], LanguageModel]
    speech: Callable[[str], SpeechSynthesizer]

    @classmethod
    def live(cls, settings: Settings) -> ProduceAudioRuntime:
        if (
            settings.studio_mode != StudioMode.LIVE
            or not settings.azure_speech_key
            or not settings.azure_speech_region
        ):
            raise StateConflict("Live production speech/model runtime is not configured")

        def model() -> LanguageModel:
            return build_language_model(
                settings, provider=settings.llm_provider, authorize_paid=True
            )

        def speech(voice: str) -> SpeechSynthesizer:
            assert settings.azure_speech_key is not None
            assert settings.azure_speech_region is not None
            return AzureSpeechSynthesizer(
                subscription_key=settings.azure_speech_key.get_secret_value(),
                region=settings.azure_speech_region,
                voice=voice,
            )

        return cls(StudioMode.LIVE, lambda _: model(), model, speech)


class _GuardedSpeech:
    def __init__(self, inner: SpeechSynthesizer, work: StageBoundary) -> None:
        self._inner = inner
        self._work = work

    async def synthesize(
        self,
        *,
        ssml: str,
        shot_plans: list[ShotSynthesisPlan],
        output_wav_path: Path | None = None,
    ) -> SpeechSynthesisOutput:
        # Omni sends per-shot requests; recitation is another explicit per-verse request.
        await self._work.check(Stage.M5)
        meta = {
            "role": "speech",
            "provider": type(self._inner).__name__,
            "model": "speech synthesis",
            "call_id": str(uuid4()),
        }
        await self._work.event(Stage.M5, "model_activity", {**meta, "phase": "started"})
        try:
            output = await self._inner.synthesize(
                ssml=ssml, shot_plans=shot_plans, output_wav_path=output_wav_path
            )
        except Exception:
            await self._work.event(Stage.M5, "model_activity", {**meta, "phase": "failed"})
            raise
        await self._work.event(
            Stage.M5,
            "model_activity",
            {**meta, "provider": output.provider, "model": output.voice, "phase": "completed"},
        )
        await self._work.event(
            Stage.M5,
            "speech_generated",
            {
                "voice": output.voice,
                "provider": output.provider,
                "shot_ids": [p.shot_id for p in shot_plans][:60],
                "sample_rate_hz": output.sample_rate_hz,
                "audio_bytes": len(output.wav_bytes),
            },
        )
        return output


async def begin_production(
    coordinator: WorkflowCoordinator,
    *,
    episode_id: UUID,
    revision: int,
    run_id: UUID,
    settings: Settings,
    mode: StudioMode,
) -> StageBoundary:
    state = (await coordinator.state.read(episode_id)).state
    if state.input.mode != mode.value or settings.studio_mode != mode:
        raise StateConflict("Reserved, configured and runtime execution modes must agree")
    if state.approval is None or state.approval.authorize_paid_calls != (mode == StudioMode.LIVE):
        raise StateConflict("Production requires a valid approval and explicit paid mode")
    claim_id = uuid4()
    await coordinator.claim(episode_id, revision, run_id, JobMode.PRODUCE, claim_id)
    return StageBoundary(coordinator, episode_id, revision, run_id, claim_id)


async def run_storyboard_and_audio(
    work: StageBoundary, settings: Settings, runtime: ProduceAudioRuntime
) -> EpisodeState:
    """Run exactly M4 and M5; M6/M7 must use this same run's claim and committed outputs."""
    state = await work.start(Stage.M4)
    if state.input.mode != runtime.mode.value or settings.studio_mode != runtime.mode:
        raise StateConflict("Runtime does not match approved mode")
    try:
        state = await _storyboard(work, settings, runtime)
        if state.status == EpisodeStatus.FAILED:
            return state
        return await _audio(work, runtime)
    except Exception:
        try:
            await work.coordinator.fail(
                work.episode_id,
                work.revision,
                work.run_id,
                work.claim_id,
                safe_error="produce_audio_stage_failed",
            )
        except StateConflict:
            pass  # Never overwrite a different/new execution.
        raise


async def _storyboard(
    work: StageBoundary, settings: Settings, runtime: ProduceAudioRuntime
) -> EpisodeState:
    c = work.coordinator
    state = await work.check(Stage.M4)
    m3 = await c.read_manifest(state, Stage.M3, verify_outputs=True)
    if state.approval is None or state.approval.script != m3.outputs["script"]:
        raise StateConflict("M4 input is not the exact owner-approved script")
    script = await work.load_bytes(m3.outputs["script"])
    script_context = await work.load_json(m3.outputs["context"])
    script_report = await work.load_json(m3.outputs["review"])
    source = {
        "source_id_kind": "application",
        "m3_episode_id": str(work.episode_id),
        "m3_revision": work.revision,
        "m3_run_id": str(m3.run_id),
        "m4_run_id": str(work.run_id),
        "approved_script_sha256": state.approval.script.sha256,
        "source_m3_manifest_sha256": state.stage_manifests[Stage.M3].sha256,
    }
    try:
        context = prepare_storyboard_context(
            script_json_bytes=script,
            script_context=script_context,
            script_report=script_report,
            source=source,
        )
        async with guarded_model(
            runtime.storyboard_model(context), work, Stage.M4, role="storyboard"
        ) as llm:
            result = await StoryboardPlanner(
                llm, max_output_tokens=settings.llm_max_output_tokens
            ).create(context)
    except StoryboardFailed as exc:
        diagnostic = await work.json_pointer(
            work.key("attempts", "storyboard-01", "production_failure.json"),
            {"code": "storyboard_validation_failed", "attempts": exc.attempt_records},
        )
        return await work.publish(
            Stage.M4, {"diagnostic": diagnostic}, failure_reason="storyboard_validation_failed"
        )
    keys = await persist_storyboard_result(
        c.artifacts,
        str(work.episode_id),
        work.revision,
        1,
        result,
        run_metadata={"mode": runtime.mode.value, "application_run_id": str(work.run_id)},
    )
    return await work.publish(
        Stage.M4,
        {
            "storyboard": await work.pointer(keys["storyboard_json"]),
            "context": await work.pointer(keys["storyboard_context"]),
            "report": await work.pointer(keys["storyboard_report"]),
            "markdown": await work.pointer(keys["storyboard_markdown"], "text/markdown"),
            "attempts": await work.pointer(keys["storyboard_attempts"]),
        },
        warnings=[f"{issue.code}: {issue.message}" for issue in result.issues][:100],
    )


async def _materialize(work: StageBoundary, directory: Path, files: dict[str, BlobPointer]) -> None:
    for name, pointer in files.items():
        # File names are fixed semantic roles selected by this stage, never client/model paths.
        await asyncio.to_thread((directory / name).write_bytes, await work.load_bytes(pointer))


async def _audio(work: StageBoundary, runtime: ProduceAudioRuntime) -> EpisodeState:
    c = work.coordinator
    state = await work.start(Stage.M5)
    m3 = await c.read_manifest(state, Stage.M3, verify_outputs=True)
    m4 = await c.read_manifest(state, Stage.M4, verify_outputs=True)
    if not state.approval or state.approval.script != m3.outputs["script"]:
        raise StateConflict("M5 cannot read unapproved script")
    files = {
        "script.json": m3.outputs["script"],
        "script_context.json": m3.outputs["context"],
        "script_report.json": m3.outputs["review"],
        "storyboard.json": m4.outputs["storyboard"],
        "storyboard_context.json": m4.outputs["context"],
        "storyboard_report.json": m4.outputs["report"],
    }
    metadata = {
        "application_run_id": str(work.run_id),
        "live": runtime.mode == StudioMode.LIVE,
        "source": {
            "source_id_kind": "application",
            "episode_id": str(work.episode_id),
            "revision": work.revision,
            "m3_run_id": str(m3.run_id),
            "m4_run_id": str(work.run_id),
            "approved_script_sha256": state.approval.script.sha256,
        },
        "director_mode_requested": "llm",
        "performance_detail": "sentence",
        "recitation_delivery": VERSE_DELIVERY,
    }
    try:
        # Dedicated ephemeral scratch. The worker never expects an earlier container's
        # filesystem; source bytes are loaded from immutable manifests.
        with TemporaryDirectory(prefix="tao-audio-") as temp:
            root = Path(temp)
            await _materialize(work, root, files)
            async with guarded_model(
                runtime.narration_model(), work, Stage.M5, role="voice_director"
            ) as llm:
                result = await run_audio_pipeline(
                    episode_id=str(work.episode_id),
                    revision=work.revision,
                    script_json_path=root / "script.json",
                    script_context_path=root / "script_context.json",
                    script_report_path=root / "script_report.json",
                    storyboard_json_path=root / "storyboard.json",
                    storyboard_context_path=root / "storyboard_context.json",
                    storyboard_report_path=root / "storyboard_report.json",
                    voice=NARRATION_VOICE,
                    speech_model="dragon_omni",
                    director_mode="llm",
                    llm=llm,
                    performance_detail="sentence",
                    synthesizer=_GuardedSpeech(runtime.speech(NARRATION_VOICE), work),
                    recitation_voice=VERSE_VOICE,
                    recitation_delivery=VERSE_DELIVERY,
                    recitation_synthesizer=_GuardedSpeech(runtime.speech(VERSE_VOICE), work),
                )
    except AudioFailed as exc:
        keys = await persist_audio_failure(
            c.artifacts,
            episode_id=str(work.episode_id),
            revision=work.revision,
            attempt=1,
            partial_result=exc.partial_result,
            error_message="Audio validation or synthesis failed",
            diagnostics=exc.diagnostics,
            run_metadata=metadata,
        )
        diagnostic = await work.json_pointer(
            work.key("attempts", "audio-01", "production_failure.json"),
            {"code": "audio_failed", "diagnostic_keys": keys},
        )
        outputs = {"diagnostic": diagnostic}
        for role, key in keys.items():
            media_type = (
                "audio/wav"
                if key.endswith(".wav")
                else "application/ssml+xml"
                if key.endswith(".ssml")
                else "text/markdown"
                if key.endswith(".md")
                else "application/json"
            )
            outputs[f"failure_{role}"] = await work.pointer(key, media_type)
        return await work.publish(Stage.M5, outputs, failure_reason="audio_failed")
    keys = await persist_audio_result(
        c.artifacts,
        episode_id=str(work.episode_id),
        revision=work.revision,
        attempt=1,
        result=result,
        run_metadata=metadata,
    )
    timeline = result["timeline"]
    if timeline.get("status") != "ready" or (
        runtime.mode == StudioMode.LIVE and timeline.get("synthetic")
    ):
        raise StateConflict("M5 audio is not valid for this execution mode")
    outputs = {
        "narration_master": await work.pointer(keys["narration_wav"], "audio/wav"),
        "measured_timeline": await work.pointer(keys["audio_timeline"]),
        "context": await work.pointer(keys["audio_context"]),
        "direction": await work.pointer(keys["audio_direction"]),
        "direction_report": await work.pointer(keys["audio_direction_report"]),
        "report": await work.pointer(keys["audio_report"]),
        "speech_events": await work.pointer(keys["speech_events"]),
        "ssml": await work.pointer(keys["narration_ssml"], "application/ssml+xml"),
        "markdown": await work.pointer(keys["audio_markdown"], "text/markdown"),
    }
    waveform_doc = await asyncio.to_thread(
        waveform, await work.load_bytes(outputs["narration_master"])
    )
    outputs["waveform"] = await work.json_pointer(
        work.key("audio", "waveform.json"),
        {
            **waveform_doc,
            "source_sha256": outputs["narration_master"].sha256,
        },
    )
    for kind, key in keys.items():
        if kind.startswith("recitation-"):
            media_type = "audio/wav" if kind.endswith("_wav") else "application/ssml+xml"
            outputs[kind] = await work.pointer(key, media_type)
    duration = float(timeline["audio"]["duration_seconds"])
    if not 0 < duration <= MAX_PORTRAIT_SECONDS:
        outputs["diagnostic"] = await work.json_pointer(
            work.key("attempts", "audio-01", "duration_failure.json"),
            {
                "code": "measured_duration_out_of_profile",
                "duration_seconds": duration,
                "limit_seconds": MAX_PORTRAIT_SECONDS,
            },
        )
        return await work.publish(
            Stage.M5, outputs, failure_reason="measured_duration_out_of_profile"
        )
    return await work.publish(
        Stage.M5, outputs, warnings=list(timeline.get("warnings") or [])[:100]
    )
