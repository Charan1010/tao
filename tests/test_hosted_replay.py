"""Explicit owner-only replay in the deployed studio, with no Azure or model calls."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend import job
from backend.api.azure_execution import AzureJobStarter
from backend.api.main import create_app
from backend.api.studio import LocalArtifactDelivery
from backend.core.config import Settings, StudioMode
from backend.core.models import EpisodeStatus, JobMode
from backend.storage import azure_runtime
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore
from backend.workflows import produce
from backend.workflows.contracts import EpisodeInput, Stage
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.offline_replay import QUESTIONS
from tests.test_azure_job_starter import DRAFT, PRODUCE, configured_job
from tests.test_azure_storage import _cloud_config
from tests.test_studio_api import RecordedStarter, _principal
from tests.test_workflow_state import owner, run_draft


def test_replay_opt_in_requires_authenticated_cloud():
    with pytest.raises(ValueError, match="Hosted replay requires"):
        Settings(_env_file=None, studio_replay_enabled=True)


def test_owner_api_selects_and_approves_replay_without_paid_calls(tmp_path):
    cfg = _cloud_config(tmp_path, studio_mode="live", studio_replay_enabled=True)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    starter = RecordedStarter()
    app = create_app(
        cfg,
        coordinator=c,
        job_starter=starter,
        artifact_delivery=LocalArtifactDelivery(c.artifacts),
    )
    headers = {
        "x-ms-client-principal": _principal(cfg.studio_owner_tenant_id, cfg.studio_owner_object_id),
        "Idempotency-Key": "replay-1",
    }
    with TestClient(app) as client:
        assert client.get("/api/config").status_code == 401
        config = client.get("/api/config", headers=headers).json()
        assert config["mode"] == "live" and config["supported_modes"] == ["demo", "live"]
        assert set(config["demo_questions"]) == set(QUESTIONS.values())
        payload = {"mode": "demo", "question": QUESTIONS["yoga"], "target_seconds": 15}
        assert (
            client.post(
                "/api/episodes", headers=headers, json={**payload, "question": "Anything else"}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/episodes", headers=headers, json={**payload, "draft_paid_authorized": True}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/episodes", headers=headers, json={**payload, "mode": "live"}
            ).status_code
            == 422
        )
        result = client.post("/api/episodes", headers=headers, json=payload)
        assert result.status_code == 202, result.text
        eid = starter.calls[0][0]
        state = asyncio.run(c.state.read(eid)).state
        assert state.input.mode == "demo" and not state.input.draft_paid_authorized
        draft = asyncio.run(run_draft(c, state))
        body = {"revision": 1, "script_sha256": draft.candidate_script.sha256}
        assert (
            client.post(
                f"/api/episodes/{eid}/approve",
                headers=headers,
                json={**body, "authorize_paid_calls": True},
            ).status_code
            == 409
        )
        assert (
            client.post(f"/api/episodes/{eid}/approve", headers=headers, json=body).status_code
            == 202
        )
        assert len(starter.calls) == 2


@pytest.mark.parametrize("target", [DRAFT, PRODUCE])
async def test_only_opted_in_live_job_template_can_dispatch_replay(tmp_path, target):
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    who = owner()
    state = (
        await c.create_episode(
            who, EpisodeInput(question=QUESTIONS["yoga"]), idempotency_key="dispatch"
        )
    ).state
    if target == PRODUCE:
        draft = await run_draft(c, state)
        state = await c.approve(
            draft.episode_id, who, 1, draft.candidate_script.sha256, authorize_paid_calls=False
        )
    cfg = configured_job(target, "live")
    worker_env = cfg["properties"]["template"]["containers"][0]["env"]
    worker_env.extend(
        [
            {"name": "STUDIO_EXECUTOR", "value": "azure"},
            {"name": "STUDIO_AUTH", "value": "entra"},
            {"name": "AZURE_SPEECH_KEY", "secretRef": "speech"},
            {"name": "AZURE_FLUX_URL", "value": "https://example.invalid"},
        ]
    )
    with pytest.raises(ValueError, match="mode/storage"):
        AzureJobStarter._template(cfg, target, state)
    worker_env.append({"name": "STUDIO_REPLAY_ENABLED", "value": "true"})
    template = AzureJobStarter._template(cfg, target, state)
    env = {entry["name"]: entry for entry in template["containers"][0]["env"]}
    assert env["STUDIO_MODE"]["value"] == "demo"
    assert env["ENABLE_ANIMATION"]["value"] == "false"
    assert env["EPISODE_ID"]["value"] == str(state.episode_id)
    assert env["RUN_ID"]["value"] == str(state.active_run_id)
    assert all("secretRef" not in entry for entry in env.values())
    assert "AZURE_OPENAI_API_KEY" not in env and "AZURE_FLUX_URL" not in env
    # Trust the persisted state, not an unchecked override. A live reservation
    # cannot start on a deployed demo-only job.
    live = state.model_copy(
        update={"input": EpisodeInput(question="Live", mode="live", draft_paid_authorized=True)}
    )
    with pytest.raises(ValueError, match="mode/storage"):
        AzureJobStarter._template(configured_job(target, "demo"), target, live)


async def test_hosted_job_constructs_recorded_runtime_before_any_live_adapter(
    tmp_path, monkeypatch
):
    cfg = _cloud_config(tmp_path, studio_mode="demo", studio_replay_enabled=True)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    who = owner()
    reservation = await c.create_episode(
        who, EpisodeInput(question=QUESTIONS["yoga"], target_seconds=15), idempotency_key="replay"
    )
    state = reservation.state

    @asynccontextmanager
    async def fake_storage(settings):
        assert settings == cfg
        yield SimpleNamespace(coordinator=c)

    def forbidden(*_args, **_kwargs):
        pytest.fail("Replay must not construct live inference adapters")

    monkeypatch.setattr(azure_runtime, "azure_storage_runtime", fake_storage)
    monkeypatch.setattr(job, "get_settings", lambda: cfg)
    monkeypatch.setattr(job.DraftRuntime, "live", forbidden)
    monkeypatch.setattr(job.ProductionRuntime, "live", forbidden)
    args = job.RunArgs(str(state.episode_id), JobMode.DRAFT, 1, str(state.active_run_id))
    assert await job.job_main(args) == job.EXIT_OK
    drafted = (await c.state.read(state.episode_id)).state
    assert drafted.status == EpisodeStatus.AWAITING_APPROVAL
    approved = await c.approve(
        drafted.episode_id, who, 1, drafted.candidate_script.sha256, authorize_paid_calls=False
    )

    # Exercise actual synthetic production through M6. Existing full renderer smoke
    # tests exercise the expensive local Remotion render separately.
    async def checked_render(work, runtime):
        assert work.coordinator is c and runtime.mode == StudioMode.DEMO
        before = (await c.state.read(state.episode_id)).state
        assert before.next_stage == Stage.M7
        for stage in (Stage.M4, Stage.M5, Stage.M6):
            assert await c.read_manifest(before, stage, verify_outputs=True)
        return SimpleNamespace(status=EpisodeStatus.COMPLETE)

    monkeypatch.setattr(produce, "run_video_stage", checked_render)
    assert (
        await job.job_main(
            job.RunArgs(str(state.episode_id), JobMode.PRODUCE, 1, str(approved.active_run_id))
        )
        == job.EXIT_OK
    )
    # A replay worker cannot start a live reservation.
    live = (
        await c.create_episode(
            who,
            EpisodeInput(question="Live question", mode="live", draft_paid_authorized=True),
            idempotency_key="live",
        )
    ).state
    assert (
        await job.job_main(
            job.RunArgs(str(live.episode_id), JobMode.DRAFT, 1, str(live.active_run_id))
        )
        == job.EXIT_CONFIG
    )
