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


async def test_standing_poll_disabled_by_default_and_waits_for_today_only(tmp_path, monkeypatch):
    config, settings = configured(tmp_path)
    config = config.model_copy(update={"standing_publication_grant_id": uuid4()})
    args = daily_live_job.parse_args(["--publish-standing"])
    environ = {
        "TAO_DAILY_LIVE_ENABLED": "true",
        "TAO_DAILY_PUBLICATION_ENABLED": "true",
        "TAO_INSTAGRAM_ACCESS_TOKEN": "fixture",
    }
    with pytest.raises(StateConflict, match="Standing"):
        daily_live_job.preflight(args, settings, config, environ)
    environ["TAO_DAILY_STANDING_PUBLICATION_ENABLED"] = "true"
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    tables = {
        config.publication_permits_table: ExecutionTable(),
        config.grant_table: ExecutionTable(),
        config.daily_table: ExecutionTable(),
    }

    @asynccontextmanager
    async def fake_azure(settings):
        yield SimpleNamespace(coordinator=c, artifacts=c.artifacts, credential=object())

    @asynccontextmanager
    async def fake_table(url, name, **kwargs):
        yield tables[name]

    monkeypatch.setattr(daily_live_job, "azure_storage_runtime", fake_azure)
    monkeypatch.setattr(daily_live_job, "TableClient", fake_table)
    # No candidate: no provider, token getter, staging or publication ledger access.
    result = await daily_live_job.execute(args, settings, config, environ)
    assert result == {"state": "WAITING_FOR_DAILY_GENERATION", "published": False}


async def test_standing_ready_candidate_publishes_once_and_repoll_is_readonly(
    tmp_path, monkeypatch
):
    from backend.storage.daily_execution_azure import AzureExecutionStore
    from backend.storage.daily_live_authority import AzureLivePolicyAuthority
    from backend.storage.interface import json_bytes, revision_key, sha256_hex
    from backend.workflows.contracts import BlobPointer
    from backend.workflows.daily import local_day
    from backend.workflows.daily_live_metadata import PreparedM8
    from backend.workflows.daily_live_policy import LiveExecutionAuthority
    from backend.workflows.daily_orchestration import DailyLiveDriver
    from backend.workflows.instagram_publish_contracts import PublishPhase, StandingPublicationGrant
    from tests.test_instagram_live import CAPTION, AtomicTable, intent

    config, settings = configured(tmp_path)
    config = config.model_copy(
        update={
            "standing_publication_grant_id": uuid4(),
            "instagram_scope_verified": ("instagram_basic", "instagram_content_publish"),
            "instagram_token_nonexpiring_verified": True,
        }
    )
    tables = {
        config.daily_table: ExecutionTable(),
        config.grant_table: ExecutionTable(),
        config.publication_permits_table: AtomicTable(),
        config.publication_ledger_table: AtomicTable(),
    }
    now = datetime.now(UTC)
    grant = GenerationGrant(
        owner=config.policy.owner,
        policy_sha256=config.policy.sha256,
        starts_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(hours=1),
        enabled=True,
    )
    await tables[config.grant_table].create_entity(
        {
            "PartitionKey": "owner-generation-grants",
            "RowKey": config.policy.budget.policy_id,
            "Payload": grant.model_dump_json(),
        }
    )
    standing = StandingPublicationGrant(
        grant_id=config.standing_publication_grant_id,
        owner=config.policy.owner,
        approved_by=config.policy.owner,
        policy_id=config.policy.budget.policy_id,
        generation_policy_sha256=config.policy.sha256,
        account_id=config.policy.instagram_account_id,
        approved_at=now - timedelta(minutes=2),
        starts_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(hours=1),
        enabled=True,
    )
    tables[config.publication_permits_table].put(
        {
            "PartitionKey": "owner-standing-publication-grants",
            "RowKey": str(standing.grant_id),
            "Payload": standing.model_dump_json(),
        }
    )
    authority = LiveExecutionAuthority(
        config.policy, AzureLivePolicyAuthority(tables[config.grant_table])
    )
    c = WorkflowCoordinator(
        LocalStateStore(tmp_path), LocalArtifactStore(tmp_path), live_authority=authority
    )
    store = AzureExecutionStore(tables[config.daily_table], live=True, owner=config.policy.owner)
    runtime = RuntimeFixture(c, tmp_path)
    row = await DailyLiveDriver(store, c, runtime, runtime, runtime).run(
        config.policy, local_day(now)
    )
    state = await c.read_owned(row.episode_id, config.policy.owner)
    candidate = intent(episode=state.episode_id, day=local_day(now)).model_copy(
        update={
            "owner": config.policy.owner,
            "policy_id": config.policy.budget.policy_id,
            "account_id": config.policy.instagram_account_id,
        }
    )

    candidate = candidate.model_copy(
        update={
            "source_video": candidate.source_video.model_copy(
                update={"sha256": row.final_video_sha256}
            )
        }
    )

    def pointer(role, sha):
        return BlobPointer(
            key=revision_key(str(state.episode_id), 1, "m8", role + ".json"),
            sha256=sha,
            size=100,
            content_type="application/json",
        )

    prepared = PreparedM8(
        intent=candidate,
        caption=CAPTION,
        metadata=pointer("metadata", candidate.metadata_sha256),
        semantic_review=pointer("review", candidate.semantic_review_sha256),
        derivative_proof=pointer("derivative", candidate.derivative_proof_sha256),
    )
    raw = json_bytes(prepared.model_dump(mode="json"))
    key = revision_key(str(state.episode_id), 1, "m8", "prepared-" + sha256_hex(raw) + ".json")
    ref = await c.artifacts.put_bytes(key, raw, content_type="application/json")
    ref_pointer = BlobPointer(
        key=ref.key, sha256=ref.sha256, size=ref.size, content_type=ref.content_type
    )
    await c.artifacts.put_bytes(
        revision_key(str(state.episode_id), 1, "m8", "prepared-index.json"),
        json_bytes(ref_pointer.model_dump(mode="json")),
        content_type="application/json",
    )
    calls = {"publisher": 0, "verify": 0}

    @asynccontextmanager
    async def fake_azure(settings):
        yield SimpleNamespace(coordinator=c, artifacts=c.artifacts, credential=object())

    @asynccontextmanager
    async def fake_table(url, name, **kwargs):
        yield tables[name]

    @asynccontextmanager
    async def fake_blob(*args, **kwargs):
        yield object()

    async def fake_verify(c, state, p):
        calls["verify"] += 1
        assert p == prepared
        return b"explicit mock video"

    class FakePublisher:
        def __init__(self, config, **kwargs):
            self.kwargs = kwargs

        async def run(self, *, permit_id, intent, video, caption):
            calls["publisher"] += 1
            permit = await self.kwargs["permits"].read(permit_id)
            assert permit.source == "owner_standing" and permit.intent == candidate
            assert await self.kwargs["revalidate"](intent) == candidate
            ledger = self.kwargs["ledger"]
            snap = await ledger.reserve(permit)
            for phase, updates in (
                (PublishPhase.CREATE_PENDING, {}),
                (PublishPhase.CONTAINER_CREATED, {"container_id": "456"}),
                (PublishPhase.PUBLISH_PENDING, {}),
                (PublishPhase.PUBLISHED, {"media_id": "789"}),
            ):
                assert await ledger.compare_exchange(
                    snap, snap.record.model_copy(update={"phase": phase, **updates})
                )
                snap = await ledger.read(permit)
            return SimpleNamespace(
                state="PUBLISHED", container_id="456", media_id="789", permalink=None
            )

    monkeypatch.setattr(daily_live_job, "azure_storage_runtime", fake_azure)
    monkeypatch.setattr(daily_live_job, "TableClient", fake_table)
    monkeypatch.setattr(daily_live_job, "BlobServiceClient", fake_blob)
    monkeypatch.setattr(daily_live_job, "AzureBlobStager", lambda *args, **kwargs: object())
    monkeypatch.setattr(daily_live_job, "LivePublisher", FakePublisher)
    monkeypatch.setattr(daily_live_job, "verify_prepared_m8", fake_verify)
    args = daily_live_job.parse_args(["--publish-standing"])
    environ = {
        "TAO_DAILY_LIVE_ENABLED": "true",
        "TAO_DAILY_PUBLICATION_ENABLED": "true",
        "TAO_DAILY_STANDING_PUBLICATION_ENABLED": "true",
        "TAO_INSTAGRAM_ACCESS_TOKEN": "fixture",
    }
    first = await daily_live_job.execute(args, settings, config, environ)
    assert first["published"] and first["media_id"] == "789"
    assert calls == {"publisher": 1, "verify": 2}
    second = await daily_live_job.execute(args, settings, config, environ)
    assert second == first
    assert calls == {"publisher": 1, "verify": 2}
