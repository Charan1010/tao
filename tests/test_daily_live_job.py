from argparse import Namespace
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend import daily_live_job
from backend.core.config import Settings, StorageKind, StudioMode
from backend.storage.daily_live_authority import GenerationGrant
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore, StateConflict
from backend.workflows.coordinator import WorkflowCoordinator
from tests.test_daily_live_driver import ExecutionTable, RuntimeFixture
from tests.test_daily_provider_guard import live_setup


def configured(tmp_path):
    guard, _, _, _ = live_setup(tmp_path)
    policy = guard._live_authority.policy
    providers = guard._live_policy
    cfg = daily_live_job.DailyJobConfig(policy=policy, providers=providers)
    settings = Settings(
        _env_file=None,
        studio_data_dir=tmp_path,
        studio_mode=StudioMode.LIVE,
        studio_storage=StorageKind.AZURE,
        studio_auth="entra",
        studio_owner_tenant_id=policy.owner.tenant_id,
        studio_owner_object_id=policy.owner.object_id,
        azure_storage_account="testaccount",
        azure_managed_identity_client_id=uuid4(),
    )
    return cfg, settings


def test_explicit_disabled_defaults_and_separate_publish(tmp_path):
    config, settings = configured(tmp_path)
    generate = Namespace(generate=True, publish=False, permit_id=None)
    publish = Namespace(generate=False, publish=True, permit_id=uuid4())
    with pytest.raises(StateConflict, match="disabled"):
        daily_live_job.preflight(generate, settings, config, {})
    daily_live_job.preflight(generate, settings, config, {"TAO_DAILY_LIVE_ENABLED": "true"})
    with pytest.raises(StateConflict, match="publication disabled"):
        daily_live_job.preflight(publish, settings, config, {"TAO_DAILY_LIVE_ENABLED": "true"})
    with pytest.raises(StateConflict, match="token"):
        daily_live_job.preflight(
            publish,
            settings,
            config,
            {"TAO_DAILY_LIVE_ENABLED": "true", "TAO_DAILY_PUBLICATION_ENABLED": "true"},
        )
    with pytest.raises(StateConflict, match="separated"):
        daily_live_job.preflight(
            generate,
            settings,
            config.model_copy(update={"grant_table": config.daily_table}),
            {"TAO_DAILY_LIVE_ENABLED": "true"},
        )


async def test_generation_cli_wires_persisted_control_flow_without_publishing(
    tmp_path, monkeypatch
):
    config, settings = configured(tmp_path)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    tables = {config.daily_table: ExecutionTable(), config.grant_table: ExecutionTable()}
    now = datetime.now(UTC)
    grant = GenerationGrant(
        owner=config.policy.owner,
        policy_sha256=config.policy.sha256,
        enabled=True,
        starts_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(minutes=1),
    )
    await tables[config.grant_table].create_entity(
        {
            "PartitionKey": "owner-generation-grants",
            "RowKey": config.policy.budget.policy_id,
            "Payload": grant.model_dump_json(),
        }
    )

    @asynccontextmanager
    async def fake_azure(settings):
        yield SimpleNamespace(coordinator=c, artifacts=c.artifacts, credential=object())

    @asynccontextmanager
    async def fake_table(url, name, **kwargs):
        yield tables[name]

    def fake_runtime(**kwargs):
        return RuntimeFixture(kwargs["coordinator"], tmp_path)

    async def fake_pack(runtime, state):
        return SimpleNamespace(
            intent=SimpleNamespace(caption_sha256="a" * 64, video=SimpleNamespace(sha256="b" * 64))
        ), SimpleNamespace(sha256="c" * 64, key="fixture")

    monkeypatch.setattr(daily_live_job, "azure_storage_runtime", fake_azure)
    monkeypatch.setattr(daily_live_job, "TableClient", fake_table)
    monkeypatch.setattr(daily_live_job, "LiveDailyRuntime", fake_runtime)
    monkeypatch.setattr(daily_live_job, "prepare_live_m8", fake_pack)
    args = Namespace(generate=True, publish=False, permit_id=None)
    result = await daily_live_job.execute(
        args, settings, config, {"TAO_DAILY_LIVE_ENABLED": "true"}
    )
    assert result["phase"] == "publication_blocked" and not result["published"]
    assert result["owner_publication_permit_required"]
    again = await daily_live_job.execute(args, settings, config, {"TAO_DAILY_LIVE_ENABLED": "true"})
    assert again == result
