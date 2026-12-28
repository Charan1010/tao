"""Offline Azure adapter tests plus optional real local Azurite integration."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from azure.data.tables.aio import TableClient
from azure.storage.blob.aio import ContainerClient
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend.api.azure_delivery import AzureArtifactDelivery, _range
from backend.core.config import Settings
from backend.core.models import JobMode
from backend.storage.azure import AzureBlobArtifactStore, AzureTableStateStore
from backend.storage.interface import ArtifactExists, ArtifactNotFound, revision_key, sha256_hex
from backend.storage.workflow_state import StateConflict, VersionConflict
from backend.workflows.contracts import BlobPointer, EpisodeInput, Stage
from backend.workflows.coordinator import WorkflowCoordinator
from tests.test_workflow_state import manifest_for, owner


class FakeDownload:
    def __init__(self, data):
        self.data = data

    async def readall(self):
        return self.data

    async def chunks(self):
        for i in range(0, len(self.data), 7):
            yield self.data[i : i + 7]


class FakeBlob:
    def __init__(self):
        self.data = None
        self.metadata = {}
        self.etag = "v0"
        self.downloads = []

    async def upload_blob(self, data, *, overwrite, metadata, content_settings):
        assert not overwrite and content_settings.content_type
        if self.data is not None:
            raise ResourceExistsError("existing immutable blob")
        self.data, self.metadata, self.etag = data, metadata, "v1"

    async def exists(self):
        return self.data is not None

    async def get_blob_properties(self):
        if self.data is None:
            raise ResourceNotFoundError("missing blob")
        return SimpleNamespace(size=len(self.data), metadata=self.metadata, etag=self.etag)

    async def download_blob(self, *, etag, match_condition, offset=0, length=None, **kw):
        assert match_condition == MatchConditions.IfNotModified and etag == self.etag
        self.downloads.append((offset, length, etag))
        return FakeDownload(
            self.data[offset:] if length is None else self.data[offset : offset + length]
        )


class FakeContainer:
    def __init__(self):
        self.blobs = {}

    def get_blob_client(self, key):
        return self.blobs.setdefault(key, FakeBlob())


async def test_blob_immutable_and_etag_cached_integrity():
    container = FakeContainer()
    store = AzureBlobArtifactStore(container)
    key = "episode/source.mp4"
    data = b"video" * 20
    ref = await store.put_bytes(key, data, content_type="video/mp4")
    assert await store.get_bytes(key) == data and await store.exists(key)
    assert await store.put_bytes(key, data, content_type="video/mp4") == ref
    with pytest.raises(ArtifactExists):
        await store.put_bytes(key, b"different", content_type="video/mp4")
    blob = container.blobs[key]
    count = len(blob.downloads)
    assert (await store.verify(key, ref.sha256, ref.size)).etag == "v1"
    assert len(blob.downloads) == count  # prior idempotent write verified same version
    blob.data, blob.etag = b"x" * len(data), "v2"  # corruption with stale metadata
    with pytest.raises(ArtifactNotFound):
        await store.verify(key, ref.sha256, ref.size)
    with pytest.raises(ArtifactNotFound):
        await store.get_bytes(key)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("bytes=0-3", (0, 3)),
        ("bytes=6-", (6, 9)),
        ("bytes=-3", (7, 9)),
        ("bytes=-30", (0, 9)),
        ("bytes=4-60", (4, 9)),
    ],
)
def test_range_bounds(value, expected):
    assert _range(value, 10) == expected


@pytest.mark.parametrize("value", ["bytes=10-", "bytes=4-2", "bytes=-0", "bytes=1-2,3-4", "x=0-3"])
def test_range_invalid(value):
    with pytest.raises(ValueError):
        _range(value, 10)


def test_http_ranges_stream_verified_bytes():
    data = bytes(range(100))
    container = FakeContainer()
    store = AzureBlobArtifactStore(container)
    asyncio.run(store.put_bytes("episode/narration.wav", data, content_type="audio/wav"))
    pointer = BlobPointer(
        key="episode/narration.wav",
        sha256=sha256_hex(data),
        size=len(data),
        content_type="audio/wav",
    )
    delivery = AzureArtifactDelivery(store)
    app = FastAPI()

    @app.api_route("/media", methods=["GET", "HEAD"])
    async def media(request: Request):
        return await delivery.respond(request, pointer)

    with TestClient(app) as client:
        reply = client.get("/media", headers={"Range": "bytes=20-29"})
        assert reply.status_code == 206 and reply.content == data[20:30]
        assert reply.headers["content-range"] == "bytes 20-29/100"
        assert reply.headers["cache-control"] == "private, no-store"
        assert client.head("/media").headers["content-length"] == "100"
        assert client.get("/media", headers={"Range": "bytes=100-"}).status_code == 416
        assert client.get("/media", headers={"Range": "bytes=-4"}).content == data[-4:]
        assert (
            client.get("/media", headers={"Range": "bytes=0-3", "If-Range": '"wrong"'}).content
            == data
        )
        assert client.get("/media").content == data


@pytest.mark.parametrize(
    "config",
    [
        {"azure_storage_account": "https://evil.example"},
        {"azure_storage_account": "ABC"},
        {"azure_blob_container": "invalid--name"},
        {"azure_table_name": "bad-table"},
    ],
)
def test_reject_invalid_storage_names(config):
    with pytest.raises(ValueError):
        Settings(_env_file=None, **config)


# Constant well-known development emulator connection string. No configuration or credentials
# from a user's cloud subscription can redirect these integration tests to a real account.
_EMULATOR = "UseDevelopmentStorage=true"
pytestmark_azurite = pytest.mark.skipif(
    os.environ.get("TAO_TEST_AZURITE") != "1",
    reason="Explicit loopback-only Azurite integration",
)


@asynccontextmanager
async def emulator_clients():
    name = uuid4().hex[:16]
    async with (
        ContainerClient.from_connection_string(
            _EMULATOR, "test-" + name, retry_total=0, connection_timeout=5, read_timeout=10
        ) as blob,
        TableClient.from_connection_string(
            _EMULATOR, "Test" + name, retry_total=0, connection_timeout=5, read_timeout=10
        ) as table,
    ):
        await blob.create_container()
        await table.create_table()
        try:
            yield blob, table
        finally:
            await table.delete_table()
            await blob.delete_container()


@pytestmark_azurite
async def test_real_azure_sdk_cas_events_and_immutable_handoff():
    async with emulator_clients() as (blob, table):
        storage = AzureBlobArtifactStore(blob)
        first = WorkflowCoordinator(AzureTableStateStore(table), storage)
        second = WorkflowCoordinator(AzureTableStateStore(table), AzureBlobArtifactStore(blob))
        who = owner()
        inputs = EpisodeInput(question="What is cosmic order?")
        requests = await asyncio.gather(
            *[first.create_episode(who, inputs, idempotency_key="one-request") for _ in range(4)]
        )
        assert sum(r.should_start for r in requests) == 1
        state = requests[0].state
        eid, rid, rev, claim = state.episode_id, state.active_run_id, state.revision, uuid4()
        with pytest.raises(StateConflict):
            await second.create_episode(
                who, EpisodeInput(question="A different question"), idempotency_key="one-request"
            )
        before = await first.state.read(eid)
        claimed = await second.claim(eid, rev, rid, JobMode.DRAFT, claim)
        assert claimed.active_run.claim_id == claim
        with pytest.raises(VersionConflict):
            await first.state.compare_exchange(before, before.state)
        events = await asyncio.gather(
            *[
                (first if i % 2 else second).state.append_event(
                    eid, rev, rid, claim, Stage.M0, "stage_started", {"i": i}
                )
                for i in range(4)
            ]
        )
        assert sorted(e.sequence for e in events) == [1, 2, 3, 4]
        assert [e.sequence for e in await second.state.list_events(eid, after=1, limit=2)] == [2, 3]
        published = await first.publish_stage(await manifest_for(first, claimed, Stage.M0), claim)
        assert published.next_stage == Stage.M1
        with pytest.raises(StateConflict):
            await second.state.append_event(eid, rev, rid, claim, Stage.M0, "stage_started", {})
        manifest = await second.read_manifest(published, Stage.M0, verify_outputs=True)
        assert manifest.stage == Stage.M0
        assert [s.episode_id for s in await second.state.list_owned(who)] == [eid]
        assert await first.state.list_owned(owner()) == []
        path = revision_key(str(eid), rev, "test.wav")
        ref = await storage.put_bytes(path, b"audio" * 100, content_type="audio/wav")
        assert await second.artifacts.get_bytes(path) == b"audio" * 100
        assert (
            await second.artifacts.put_bytes(path, b"audio" * 100, content_type="audio/wav") == ref
        )
        with pytest.raises(ArtifactExists):
            await storage.put_bytes(path, b"changed", content_type="audio/wav")
        verified = await storage.verify(path, ref.sha256, ref.size)
        result = await verified.client.download_blob(
            offset=3, length=10, etag=verified.etag, match_condition=MatchConditions.IfNotModified
        )
        assert await result.readall() == (b"audio" * 100)[3:13]


@pytestmark_azurite
async def test_real_replayed_draft_and_produce_share_only_storage():
    from backend.core.models import EpisodeStatus
    from backend.workflows.draft import run_draft
    from backend.workflows.offline_replay import QUESTIONS, draft_replay, production_replay
    from backend.workflows.produce_audio import begin_production, run_storyboard_and_audio
    from backend.workflows.produce_visual import run_visual_stage

    async with emulator_clients() as (blob, table):
        draft_coordinator = WorkflowCoordinator(
            AzureTableStateStore(table), AzureBlobArtifactStore(blob)
        )
        who = owner()
        inputs = EpisodeInput(question=QUESTIONS["vedas"], target_seconds=15, preview_scale=0.25)
        reserved = await draft_coordinator.create_episode(who, inputs, idempotency_key="veda-demo")
        settings = Settings(_env_file=None)
        draft = await run_draft(
            draft_coordinator,
            episode_id=reserved.state.episode_id,
            revision=reserved.state.revision,
            run_id=reserved.state.active_run_id,
            settings=settings,
            runtime=draft_replay("vedas"),
        )
        assert draft.status == EpisodeStatus.AWAITING_APPROVAL
        # Separate SDK clients, not a shared process-local cache or workspace.
        async with (
            ContainerClient.from_connection_string(_EMULATOR, blob.container_name) as next_blob,
            TableClient.from_connection_string(_EMULATOR, table.table_name) as next_table,
        ):
            produce = WorkflowCoordinator(
                AzureTableStateStore(next_table), AzureBlobArtifactStore(next_blob)
            )
            candidate = (await produce.state.read(draft.episode_id)).state.candidate_script
            assert candidate == draft.candidate_script
            approved = await produce.approve(
                draft.episode_id, who, draft.revision, candidate.sha256, authorize_paid_calls=False
            )
            runtime = production_replay()
            boundary = await begin_production(
                produce,
                episode_id=draft.episode_id,
                revision=draft.revision,
                run_id=approved.active_run_id,
                settings=settings,
                mode=runtime.mode,
            )
            audio = await run_storyboard_and_audio(boundary, settings, runtime.audio)
            assert audio.next_stage == Stage.M6
            visual = await run_visual_stage(boundary, runtime.visual)
            assert visual.next_stage == Stage.M7
            for stage in (Stage.M2, Stage.M3, Stage.M4, Stage.M5, Stage.M6):
                await produce.read_manifest(visual, stage, verify_outputs=True)
            events = await produce.state.list_events(draft.episode_id)
            assert any(e.stage == Stage.M2 and e.payload.get("edges") for e in events)
            assert [e.stage for e in events if e.kind == "stage_started"] == list(Stage)[:7]
            # Actual waveform bytes and image are persisted, not rebuilt or guessed by API.
            m5 = await produce.read_manifest(visual, Stage.M5)
            wav = m5.outputs["narration_master"]
            assert sha256_hex(await produce.artifacts.get_bytes(wav.key)) == wav.sha256


def _cloud_config(tmp_path, **extra):
    from uuid import UUID

    subscription = UUID(int=1)
    root = f"/subscriptions/{subscription}/resourceGroups/tao/providers/Microsoft.App/jobs/"
    return Settings(
        _env_file=None,
        studio_storage="azure",
        studio_executor="azure",
        studio_auth="entra",
        studio_owner_tenant_id=uuid4(),
        studio_owner_object_id=uuid4(),
        azure_storage_account="taostorage",
        azure_draft_job_resource_id=root + "draft",
        azure_produce_job_resource_id=root + "produce",
        studio_data_dir=tmp_path,
        **extra,
    )


def test_cloud_app_lifespan_uses_managed_runtime_not_local(tmp_path, monkeypatch):
    from backend.api.azure_execution import AzureJobStarter
    from backend.api.main import create_app
    from backend.storage import azure_runtime
    from tests.test_workflow_state import make

    config = _cloud_config(tmp_path)
    fixture = make(tmp_path)
    lifecycle = []

    @asynccontextmanager
    async def fake_runtime(settings):
        assert settings is config
        lifecycle.append("entered")
        try:
            yield SimpleNamespace(
                coordinator=fixture, credential=object(), artifacts=FakeContainer()
            )
        finally:
            lifecycle.append("closed")

    monkeypatch.setattr(azure_runtime, "azure_storage_runtime", fake_runtime)
    app = create_app(config)
    with TestClient(app) as client:
        assert app.state.coordinator is fixture
        assert isinstance(app.state.starter, AzureJobStarter)
        assert isinstance(app.state.delivery, AzureArtifactDelivery)
        health = client.get("/api/health").json()
        assert health["storage"] == "azure" and health["executor"] == "azure"
        assert client.get("/api/episodes").status_code == 401
    assert lifecycle == ["entered", "closed"]


async def test_independent_cloud_job_uses_managed_runtime(tmp_path, monkeypatch):
    from backend import job
    from backend.core.models import EpisodeStatus
    from backend.storage import azure_runtime
    from backend.workflows.offline_replay import draft_replay
    from tests.test_workflow_state import make

    config = _cloud_config(tmp_path)
    fixture = make(tmp_path)
    lifecycle = []
    monkeypatch.setattr(job, "get_settings", lambda: config)

    @asynccontextmanager
    async def fake_runtime(settings):
        assert settings is config
        lifecycle.append("entered")
        try:
            yield SimpleNamespace(coordinator=fixture)
        finally:
            lifecycle.append("closed")

    async def fake_run(coordinator, **kwargs):
        assert coordinator is fixture and kwargs["settings"] is config
        assert kwargs["runtime"].mode.value == "demo"
        return SimpleNamespace(status=EpisodeStatus.AWAITING_APPROVAL)

    monkeypatch.setattr(azure_runtime, "azure_storage_runtime", fake_runtime)
    monkeypatch.setattr(job, "run_draft", fake_run)
    args = job.RunArgs(str(uuid4()), JobMode.DRAFT, 1, str(uuid4()))
    assert await job.job_main(args, runtime=draft_replay("vedas")) == job.EXIT_OK
    assert lifecycle == ["entered", "closed"]
