"""Check actual production runtime construction without invoking provider transport."""

from __future__ import annotations

import pytest

from backend.core.config import Settings, StudioMode
from backend.storage.daily_execution_azure import AzureExecutionStore
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore, StateConflict
from backend.workflows import daily_live_runtime
from backend.workflows.contracts import EpisodeInput
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.daily_provider_guard import (
    GuardedDailyImage,
    GuardedDailyModel,
    GuardedDailyRender,
    GuardedDailySpeech,
)
from tests.test_daily_live_driver import ExecutionTable
from tests.test_daily_provider_guard import live_setup


def setup_runtime(tmp_path):
    guard, _, _, ledger = live_setup(tmp_path)
    authority = guard._live_authority
    providers = guard._live_policy
    p = authority.policy
    settings = Settings(
        _env_file=None,
        studio_mode=StudioMode.LIVE,
        studio_data_dir=tmp_path,
        studio_owner_tenant_id=p.owner.tenant_id,
        studio_owner_object_id=p.owner.object_id,
        azure_openai_base_url=providers.azure_openai_base_url,
        azure_openai_deployment=providers.azure_openai_deployment,
        azure_openai_api_key="fixture",
        azure_flux_url=providers.azure_flux_url,
        azure_flux_deployment=providers.azure_flux_deployment,
        azure_flux_api_key="fixture",
        azure_speech_region=providers.azure_speech_region,
        azure_speech_key="fixture",
    )
    c = WorkflowCoordinator(
        LocalStateStore(tmp_path), LocalArtifactStore(tmp_path), live_authority=authority
    )
    store = AzureExecutionStore(ExecutionTable(), live=True, owner=p.owner)
    kwargs = dict(
        settings=settings,
        authority=authority,
        provider_policy=providers,
        budget=ledger,
        store=store,
        coordinator=c,
        day=guard.scope.local_day,
    )
    return daily_live_runtime.LiveDailyRuntime(**kwargs), kwargs


def test_live_runtime_refuses_unpinned_source_and_limits(tmp_path):
    runtime, kwargs = setup_runtime(tmp_path)
    assert runtime.providers.visvarupa_mcp_url == "https://visvarupa.pages.dev/api/mcp"
    for changes in ({"visvarupa_mcp_url": "https://example.org/mcp"}, {"max_research_rounds": 31}):
        with pytest.raises(StateConflict):
            daily_live_runtime.LiveDailyRuntime(
                **{**kwargs, "settings": kwargs["settings"].model_copy(update=changes)}
            )


async def test_all_runtime_provider_factories_are_wrapped(tmp_path, monkeypatch):
    runtime, _ = setup_runtime(tmp_path)
    p = runtime.policy
    state = (
        await runtime.c.reserve_autonomous_live(
            p.owner,
            EpisodeInput(
                question="How can we face uncertainty?",
                mode="live",
                draft_paid_authorized=True,
                target_seconds=p.target_seconds,
                max_images=p.max_images,
            ),
            p.binding(runtime.day, 1),
        )
    ).state
    roles = []

    async def check_model(model):
        assert isinstance(model, GuardedDailyModel)
        roles.append(model._guard.scope.stream)
        await model.aclose()

    async def inspect_draft(c, **kwargs):
        draft = kwargs["runtime"]
        await check_model(draft.research_model())
        await check_model(draft.script_model(None))

    async def inspect_produce(c, **kwargs):
        prod = kwargs["runtime"]
        await check_model(prod.audio.storyboard_model(None))
        await check_model(prod.audio.narration_model())
        assert isinstance(prod.audio.speech("en-US-AndrewNeural"), GuardedDailySpeech)
        await check_model(prod.visual.director(None))
        await check_model(prod.visual.reviewer(None))
        assert isinstance(prod.visual.image_provider(), GuardedDailyImage)
        await check_model(prod.video.editor())
        assert isinstance(prod.video.render, GuardedDailyRender)

    monkeypatch.setattr(daily_live_runtime, "run_draft", inspect_draft)
    monkeypatch.setattr(daily_live_runtime, "run_produce", inspect_produce)
    await runtime.draft(state)
    await runtime.produce(state)
    assert roles == [
        "research",
        "script",
        "storyboard",
        "voice-direction",
        "visual-direction",
        "visual-judge",
        "cinematographer",
    ]
