"""M4/M5 real validators and audio pipeline on approved new-corpus replay.

Synthetic speech is explicitly labelled and never treated as live pronunciation.
"""

from __future__ import annotations

import json
import wave
from dataclasses import replace
from io import BytesIO
from uuid import uuid4

import pytest

from backend import job
from backend.core.config import Settings, StudioMode
from backend.core.models import EpisodeStatus as S
from backend.core.models import JobMode
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json
from backend.providers.azure_speech import FakeSpeechSynthesizer
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore, StateConflict
from backend.workflows.contracts import EpisodeInput, OwnerIdentity, Stage
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.produce_audio import (
    NARRATION_VOICE,
    VERSE_DELIVERY,
    VERSE_VOICE,
    ProduceAudioRuntime,
    begin_production,
    run_storyboard_and_audio,
)
from scripts.demo_audio import _scripted_voice_direction_model
from scripts.demo_storyboard import _scripted_model_for
from tests.test_draft_workflow import CAPTURE, QUESTIONS, make_runtime


async def draft_and_approve(tmp_path, monkeypatch, corpus: str):
    settings = Settings(_env_file=None, studio_data_dir=tmp_path)
    monkeypatch.setattr(job, "get_settings", lambda: settings)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    owner = OwnerIdentity(tenant_id=uuid4(), object_id=uuid4())
    res = await c.create_episode(
        owner,
        EpisodeInput(question=QUESTIONS[corpus], target_seconds=75),
        idempotency_key=uuid4().hex,
    )
    state = res.state
    args = job.RunArgs(str(state.episode_id), JobMode.DRAFT, 1, str(state.active_run_id))
    assert await job.job_main(args, runtime=make_runtime(corpus)) == job.EXIT_OK
    draft = await c.read_owned(state.episode_id, owner)
    assert draft.status == S.AWAITING_APPROVAL
    assert draft.candidate_script is not None
    approved = await c.approve(
        state.episode_id,
        owner,
        state.revision,
        draft.candidate_script.sha256,
        authorize_paid_calls=False,
    )
    # Reopen durable stores; same episode and revision, different run.
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    return c, approved, settings


def runtime():
    return ProduceAudioRuntime(
        mode=StudioMode.DEMO,
        storyboard_model=_scripted_model_for,
        narration_model=lambda: _scripted_voice_direction_model("dragon_omni"),
        speech=lambda voice: FakeSpeechSynthesizer(voice=voice),
    )


@pytest.mark.parametrize("corpus", ["yoga", "vedas"])
async def test_approved_new_corpus_storyboard_and_measured_audio(tmp_path, monkeypatch, corpus):
    c, state, settings = await draft_and_approve(tmp_path, monkeypatch, corpus)
    work = await begin_production(
        c,
        episode_id=state.episode_id,
        revision=state.revision,
        run_id=state.active_run_id,
        settings=settings,
        mode=StudioMode.DEMO,
    )
    result = await run_storyboard_and_audio(work, settings, runtime())
    assert result.status == S.PRODUCING
    assert result.next_stage == Stage.M6
    assert result.episode_id == state.episode_id and result.active_run_id == state.active_run_id
    m4 = await c.read_manifest(result, Stage.M4, verify_outputs=True)
    m5 = await c.read_manifest(result, Stage.M5, verify_outputs=True)
    assert m5.inputs[Stage.M4] == result.stage_manifests[Stage.M4]
    assert m4.inputs[Stage.M3] == state.stage_manifests[Stage.M3]
    sb = json.loads(await c.artifacts.get_bytes(m4.outputs["storyboard"].key))
    audio = json.loads(await c.artifacts.get_bytes(m5.outputs["measured_timeline"].key))
    report = json.loads(await c.artifacts.get_bytes(m5.outputs["report"].key))
    assert sb["source"]["approved_script_sha256"] == state.approval.script.sha256
    assert sb["source"]["m4_run_id"] == str(state.active_run_id)
    assert audio["synthetic"] is True and audio["status"] == "ready"
    assert report["voice"] == NARRATION_VOICE
    assert audio["recitations"]
    assert audio["recitations"][0]["locus"] == CAPTURE[corpus]["entity"]["first_locus"]
    assert audio["recitations"][0]["voice"] == VERSE_VOICE
    assert audio["recitations"][0]["delivery"] == VERSE_DELIVERY
    with wave.open(BytesIO(await c.artifacts.get_bytes(m5.outputs["narration_master"].key))) as wav:
        assert wav.getnframes() / wav.getframerate() == pytest.approx(
            audio["audio"]["duration_seconds"], abs=0.001
        )
    assert result.approval == state.approval
    assert len(result.runs) == 2
    # The next job stage must not create another production claim.
    with pytest.raises(StateConflict):
        await begin_production(
            c,
            episode_id=state.episode_id,
            revision=1,
            run_id=state.active_run_id,
            settings=settings,
            mode=StudioMode.DEMO,
        )


async def test_storyboard_validation_failure_preserves_approved_script(tmp_path, monkeypatch):
    c, state, settings = await draft_and_approve(tmp_path, monkeypatch, "yoga")
    work = await begin_production(
        c,
        episode_id=state.episode_id,
        revision=1,
        run_id=state.active_run_id,
        settings=settings,
        mode=StudioMode.DEMO,
    )
    invalid = replace(
        runtime(), storyboard_model=lambda _: ScriptedLanguageModel([scripted_json({})] * 3)
    )
    result = await run_storyboard_and_audio(work, settings, invalid)
    assert result.status == S.FAILED
    assert result.next_stage == Stage.M4
    assert Stage.M4 not in result.stage_manifests
    assert result.approval == state.approval
    diagnostic = await c.read_failure_manifest(result)
    assert diagnostic.stage == Stage.M4
    assert diagnostic.failure_reason == "storyboard_validation_failed"


async def test_audio_duration_gate_stops_before_images(tmp_path, monkeypatch):
    from backend.workflows import produce_audio

    c, state, settings = await draft_and_approve(tmp_path, monkeypatch, "yoga")
    work = await begin_production(
        c,
        episode_id=state.episode_id,
        revision=1,
        run_id=state.active_run_id,
        settings=settings,
        mode=StudioMode.DEMO,
    )
    # Exercise the actual measured-duration guard without generating minutes of test audio.
    monkeypatch.setattr(produce_audio, "MAX_PORTRAIT_SECONDS", 1.0)
    failed = await run_storyboard_and_audio(work, settings, runtime())
    assert failed.status == S.FAILED
    assert failed.next_stage == Stage.M5 and Stage.M5 not in failed.stage_manifests
    assert Stage.M4 in failed.stage_manifests
    diag = await c.read_failure_manifest(failed)
    assert diag.failure_reason == "measured_duration_out_of_profile"
    assert diag.outputs["narration_master"].content_type == "audio/wav"
    assert diag.outputs["measured_timeline"].content_type == "application/json"


async def test_invalid_audio_direction_stops_before_speech(tmp_path, monkeypatch):
    c, state, settings = await draft_and_approve(tmp_path, monkeypatch, "yoga")
    work = await begin_production(
        c,
        episode_id=state.episode_id,
        revision=1,
        run_id=state.active_run_id,
        settings=settings,
        mode=StudioMode.DEMO,
    )
    requests = []

    class NoSpeech(FakeSpeechSynthesizer):
        async def synthesize(self, **kwargs):
            requests.append(kwargs)
            raise AssertionError("Invalid voice direction must not reach synthesis")

    bad = replace(
        runtime(),
        narration_model=lambda: ScriptedLanguageModel([scripted_json({})] * 3),
        speech=lambda voice: NoSpeech(voice=voice),
    )
    failed = await run_storyboard_and_audio(work, settings, bad)
    assert not requests
    assert failed.status == S.FAILED
    assert failed.next_stage == Stage.M5 and Stage.M5 not in failed.stage_manifests
    report = await c.read_failure_manifest(failed)
    assert report.failure_reason == "audio_failed"
    assert "failure_audio_direction_report" in report.outputs
