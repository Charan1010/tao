"""Offline integration and transport regressions; all Graph and Azure calls are fake."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import uuid4

import httpx2
import pytest
from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceNotFoundError
from azure.data.tables import UpdateMode

from backend.providers.instagram import Config, PublishError
from backend.providers.instagram_live import (
    AzureBlobStager,
    LivePublisher,
    MetaGraphHTTP,
    StagedVideo,
    staging_blob_name,
)
from backend.storage.instagram_publications import AzurePermitReader, AzurePublicationLedger
from backend.workflows.contracts import BlobPointer, OwnerIdentity
from backend.workflows.instagram_publish_contracts import PublishIntent, PublishPermit

NOW = datetime(2027, 1, 1, 12, tzinfo=UTC)
DAY = NOW.date()
DATA = b"approved exact MP4 fake"
CAPTION = "A reflection on attention"
HOST = "stagingaccount.blob.core.windows.net"
CONTAINER = "private-stage"


class Entity(dict):
    def __init__(self, data, tag):
        super().__init__(data)
        self.metadata = {"etag": tag}


class AtomicTable:
    def __init__(self):
        self.rows = {}
        self.ver = 0
        self.unknown_cas = False

    @staticmethod
    def conflict(status):
        error = HttpResponseError()
        error.status_code = status
        return error

    def put(self, data):
        self.ver += 1
        self.rows[(data["PartitionKey"], data["RowKey"])] = Entity(data, str(self.ver))
        return {"etag": str(self.ver)}

    async def submit_transaction(self, actions):
        assert 3 <= len(actions) <= 4
        assert len({row["PartitionKey"] for _, row in actions}) == 1
        if any((row["PartitionKey"], row["RowKey"]) in self.rows for _, row in actions):
            raise self.conflict(409)
        for operation, row in actions:
            assert operation == "create"
            self.put(row)

    async def get_entity(self, pk, rk):
        row = self.rows.get((pk, rk))
        if row is None:
            raise ResourceNotFoundError()
        copy = Entity(row, row.metadata["etag"])
        await asyncio.sleep(0)
        return copy

    async def update_entity(self, data, *, mode, etag, match_condition):
        assert mode == UpdateMode.REPLACE
        assert match_condition == MatchConditions.IfNotModified
        current = self.rows[(data["PartitionKey"], data["RowKey"])]
        if current.metadata["etag"] != etag:
            raise self.conflict(412)
        result = self.put(data)
        if self.unknown_cas:
            self.unknown_cas = False
            raise TimeoutError("unknown commit")
        return result


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def intent(*, episode=None, data=DATA, caption=CAPTION, day=DAY):
    episode = episode or uuid4()
    return PublishIntent(
        owner=OwnerIdentity(tenant_id=uuid4(), object_id=uuid4()),
        policy_id="tao-test",
        local_day=day,
        episode_id=episode,
        revision=1,
        account_id="123",
        script_sha256="a" * 64,
        approval_sha256="b" * 64,
        final_manifest_sha256="c" * 64,
        source_video=BlobPointer(
            key=f"{episode}/revisions/0001/render/final.mp4",
            sha256=digest(b"source-" + data),
            size=len(data),
            content_type="video/mp4",
        ),
        derivative_proof_sha256="1" * 64,
        video=BlobPointer(
            key=f"{episode}/revisions/0001/m8-instagram/{digest(data)}.mp4",
            sha256=digest(data),
            size=len(data),
            content_type="video/mp4",
        ),
        metadata_sha256="d" * 64,
        semantic_review_sha256="e" * 64,
        caption_sha256=digest(caption.encode()),
    )


def permit(i, *, approved=NOW - timedelta(minutes=1), expires=NOW + timedelta(minutes=20)):
    return PublishPermit(
        permit_id=uuid4(),
        intent=i,
        approved_by=i.owner,
        approved_at=approved,
        expires_at=expires,
    )


class FakeGraph:
    def __init__(self):
        self.calls = []
        self.status = "FINISHED"
        self.fail = None
        self.identity = "tao_sutradhara"
        self.permalink = "https://www.instagram.com/reel/ABc_123/"
        self.permalink_id = "789"

    async def request(self, method, path, *, token, params=None, data=None):
        self.calls.append((method, path, params, data))
        await asyncio.sleep(0)
        if self.fail == path:
            raise TimeoutError("secret token or URL")
        if path == "me/assigned_instagram_accounts":
            return {"data": [{"id": "123", "username": self.identity}]}
        if path == "123/media":
            return {"id": "456"}
        if path == "456":
            return {"status_code": self.status}
        if path == "123/media_publish":
            return {"id": "789"}
        if path == "789":
            return {"id": self.permalink_id, "permalink": self.permalink}
        raise ValueError(path)


class FakeStager:
    def __init__(self):
        self.calls = 0
        self.bad = False

    async def stage(self, i, data):
        self.calls += 1
        expiry = NOW + timedelta(minutes=30)
        name = staging_blob_name(i)
        query = urlencode(
            {
                "sp": "rw" if self.bad else "r",
                "sr": "bv",
                "versionid": "2027-01-01T12:00:00.0000000Z",
                "spr": "https",
                "sig": "fake",
                "se": expiry.isoformat(),
                "skoid": "x",
                "sktid": "x",
                "skt": "x",
                "ske": "x",
                "sks": "x",
                "skv": "x",
            }
        )
        return StagedVideo(
            digest(data),
            len(data),
            name,
            "2027-01-01T12:00:00.0000000Z",
            f"https://{HOST}/{CONTAINER}/{name}?{query}",
            expiry,
        )


def config(enabled=True):
    return Config(
        expected_user_id="123",
        enabled=enabled,
        staging_host=HOST,
        granted_scopes=frozenset({"instagram_basic", "instagram_content_publish"}),
        token_expires_at=NOW + timedelta(hours=1),
    )


async def verified(i):
    return i


def make(i=None, *, p=None, enabled=True, owner_key=None):
    i = i or intent()
    p = p or permit(i)
    auth = AtomicTable()
    auth.put(
        {
            "PartitionKey": "owner-publication-permits",
            "RowKey": str(p.permit_id),
            "Payload": p.model_dump_json(),
        }
    )
    table, graph, stager = AtomicTable(), FakeGraph(), FakeStager()
    publisher = LivePublisher(
        config(enabled),
        graph=graph,
        ledger=AzurePublicationLedger(table),
        permits=AzurePermitReader(auth),
        stager=stager,
        staging_container=CONTAINER,
        token=lambda: "fake-token",
        owner_key=owner_key or i.owner.key,
        revalidate=verified,
        validator=lambda path: None,
        clock=lambda: NOW,
    )
    return i, p, publisher, table, graph, stager


async def run(publisher, i, p, **kwargs):
    return await publisher.run(
        permit_id=p.permit_id,
        intent=i,
        video=kwargs.get("video", DATA),
        caption=kwargs.get("caption", CAPTION),
    )


def posts(graph):
    return [x[1] for x in graph.calls if x[0] == "POST"]


async def test_exact_one_shot_and_replay():
    i, p, pub, table, graph, stage = make()
    result = await run(pub, i, p)
    assert result.state == "PUBLISHED" and result.media_id == "789"
    assert result.permalink == "https://www.instagram.com/reel/ABc_123/"
    assert posts(graph) == ["123/media", "123/media_publish"]
    assert (await run(pub, i, p)) == result
    assert posts(graph) == ["123/media", "123/media_publish"]
    assert stage.calls == 1 and len(table.rows) == 4
    assert graph.calls[1][3]["is_ai_generated"] == "true"


async def test_disabled_does_not_validate_or_call():
    i, p, publisher, table, graph, stage = make(enabled=False)
    assert (await run(publisher, i, p, video=b"wrong")).state == "DISABLED"
    assert not table.rows and not graph.calls and not stage.calls


@pytest.mark.parametrize("change", ["caption", "video", "owner", "expired", "missing_permit"])
async def test_exact_gate_rejects_mismatch(change):
    i = intent()
    p = permit(i, expires=NOW - timedelta(seconds=1)) if change == "expired" else permit(i)
    i, p, publisher, table, graph, stage = make(
        i, p=p, owner_key="unauthorized" if change == "owner" else None
    )
    if change == "missing_permit":
        p = p.model_copy(update={"permit_id": uuid4()})
    with pytest.raises(PublishError):
        await run(
            publisher,
            i,
            p,
            video=b"other" if change == "video" else DATA,
            caption="changed" if change == "caption" else CAPTION,
        )
    assert not table.rows and not graph.calls and not stage.calls


async def test_same_day_or_same_content_other_episode_blocked():
    i, p, publisher, table, graph, _ = make()
    await run(publisher, i, p)
    other = intent(data=b"other")
    p2 = permit(other)
    with pytest.raises(PublishError):
        await publisher.ledger.reserve(p2)
    next_day = NOW.date() + timedelta(days=1)
    duplicate = intent(day=next_day)
    p3 = permit(
        duplicate, approved=NOW + timedelta(days=1), expires=NOW + timedelta(days=1, hours=1)
    )
    with pytest.raises(PublishError):
        await publisher.ledger.reserve(p3)
    assert len(table.rows) == 4 and len(posts(graph)) == 2


async def test_concurrent_same_permit_posts_exactly_once():
    i, p, publisher, table, graph, _ = make()
    publisher2 = LivePublisher(
        publisher.config,
        graph=graph,
        ledger=AzurePublicationLedger(table),
        permits=publisher.permits,
        stager=publisher.stager,
        staging_container=CONTAINER,
        token=lambda: "fake-token",
        owner_key=i.owner.key,
        revalidate=verified,
        validator=lambda path: None,
        clock=lambda: NOW,
    )
    await asyncio.gather(run(publisher, i, p), run(publisher2, i, p))
    assert (await run(publisher, i, p)).state == "PUBLISHED"
    assert posts(graph) == ["123/media", "123/media_publish"]


async def test_invalid_staging_and_account_never_post():
    for invalid in ("stage", "identity"):
        i, p, publisher, _, graph, stage = make()
        if invalid == "stage":
            stage.bad = True
        else:
            graph.identity = "wrong"
        with pytest.raises(PublishError):
            await run(publisher, i, p)
        assert not posts(graph)


async def test_ambiguous_create_and_publish_are_not_retried():
    i, p, publisher, _, graph, _ = make()
    graph.fail = "123/media"
    with pytest.raises(PublishError, match="Instagram request failed") as error:
        await run(publisher, i, p)
    assert error.value.__cause__ is None
    graph.fail = None
    assert (await run(publisher, i, p)).state == "CREATE_PENDING"
    assert posts(graph) == ["123/media"]

    i, p, publisher, _, graph, _ = make()
    graph.fail = "123/media_publish"
    assert (await run(publisher, i, p)).state == "PUBLISH_PENDING"
    graph.fail = None
    assert (await run(publisher, i, p)).state == "PUBLISH_PENDING"
    graph.status = "PUBLISHED"
    assert (await run(publisher, i, p)).state == "PUBLISHED_UNKNOWN"
    assert posts(graph) == ["123/media", "123/media_publish"]


async def test_unknown_claim_reply_prevents_any_dispatch():
    i, p, publisher, table, graph, _ = make()
    table.unknown_cas = True
    with pytest.raises(PublishError):
        await run(publisher, i, p)
    assert not posts(graph)
    assert (await run(publisher, i, p)).state == "CREATE_PENDING"


async def test_graph_fixed_host_rejects_redirect_and_paths(monkeypatch):
    calls = []
    real_client = httpx2.AsyncClient
    real_transport = httpx2.AsyncHTTPTransport

    async def handler(request):
        calls.append(request)
        return httpx2.Response(302, headers={"location": "https://evil.example/"})

    def transport(**kwargs):
        assert kwargs == {"verify": True, "trust_env": False, "retries": 0}
        return httpx2.MockTransport(handler)

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        return real_client(**kwargs)

    monkeypatch.setattr(httpx2, "AsyncHTTPTransport", transport)
    monkeypatch.setattr(httpx2, "AsyncClient", client)
    graph = MetaGraphHTTP(version="v27.0", account_id="123")
    with pytest.raises(PublishError):
        await graph.request("GET", "https://evil.example/", token="fake")
    assert not calls
    with pytest.raises(PublishError):
        await graph.request("POST", "123/media_publish", token="fake", data={"creation_id": "456"})
    assert len(calls) == 1 and calls[0].url.host == "graph.facebook.com"
    assert calls[0].headers["Authorization"] == "Bearer fake"
    assert "fake" not in str(calls[0].url)
    assert real_transport is not transport


async def test_azure_stage_uses_exact_version_and_read_only_user_delegation():
    import base64
    from types import SimpleNamespace
    from urllib.parse import parse_qs, urlsplit

    from azure.storage.blob import UserDelegationKey

    version = "2027-01-01T12:00:00.0000000Z"

    class Download:
        async def chunks(self):
            yield DATA[:5]
            yield DATA[5:]

    class Blob:
        async def upload_blob(self, data, **kwargs):
            assert data == DATA and kwargs["overwrite"] is False
            return {"version_id": version}

        async def get_blob_properties(self, **kwargs):
            return SimpleNamespace(size=len(DATA), version_id=version, etag="test-tag")

        async def download_blob(self, **kwargs):
            assert kwargs["etag"] == "test-tag"
            assert kwargs["match_condition"] == MatchConditions.IfNotModified
            return Download()

    class Storage:
        account_name = "stagingaccount"
        url = f"https://{HOST}/"

        def __init__(self):
            self.versions = []

        def get_blob_client(self, container, blob_name, version_id=None):
            assert container == CONTAINER
            self.versions.append(version_id)
            return Blob()

        async def get_user_delegation_key(self, start, expiry, **kwargs):
            key = UserDelegationKey()
            fields = {
                "signed_oid": "fake",
                "signed_tid": "fake",
                "signed_start": start.isoformat(),
                "signed_expiry": expiry.isoformat(),
                "signed_service": "b",
                "signed_version": "2021-12-02",
                "value": base64.b64encode(b"fake").decode(),
            }
            for field, value in fields.items():
                setattr(key, field, value)
            return key

    storage = Storage()
    stage = AzureBlobStager(storage, account="stagingaccount", container=CONTAINER)
    i = intent()
    result = await stage.stage(i, DATA)
    assert storage.versions == [None, version]
    assert result.video_sha256 == digest(DATA)
    assert result.version_id == version
    query = parse_qs(urlsplit(result.url).query)
    assert query["sp"] == ["r"] and query["sr"] == ["bv"] and query["versionid"] == [version]
    assert result.url not in repr(result)
    with pytest.raises(PublishError):
        await stage.stage(i, b"not approved")


async def test_durable_poll_limit_survives_restarts():
    i, p, publisher, _, graph, _ = make()
    graph.status = "IN_PROGRESS"
    for _ in range(8):
        assert (await run(publisher, i, p)).state == "CONTAINER_CREATED"
    assert len([x for x in graph.calls if x[0] == "GET" and x[1] == "456"]) == 5
    assert posts(graph) == ["123/media"]


async def test_revoked_permit_before_create_post_is_blocked():
    i, p, publisher, _, graph, stager = make()
    original = stager.stage

    async def revoke(i, data):
        result = await original(i, data)
        publisher.permits._table.rows.clear()
        return result

    stager.stage = revoke
    with pytest.raises(PublishError):
        await run(publisher, i, p)
    assert not posts(graph)


async def test_revoked_permit_before_publish_post_is_blocked():
    i, p, publisher, _, graph, _ = make()
    original = graph.request

    async def revoke(method, path, **kwargs):
        result = await original(method, path, **kwargs)
        if path == "456":
            publisher.permits._table.rows.clear()
        return result

    graph.request = revoke
    with pytest.raises(PublishError):
        await run(publisher, i, p)
    assert posts(graph) == ["123/media"]


async def test_upstream_revalidation_failure_or_change_blocks_dispatch():
    for mismatch in (False, True):
        i, p, publisher, table, graph, _ = make()

        async def reject(intent, mismatch=mismatch):
            if mismatch:
                return intent.model_copy(update={"derivative_proof_sha256": "2" * 64})
            raise ValueError("untrusted upstream evidence")

        publisher.revalidate = reject
        with pytest.raises(PublishError, match="proof verification failed"):
            await run(publisher, i, p)
        assert not table.rows and not graph.calls


async def test_upstream_change_after_container_creation_blocks_publish():
    i, p, publisher, _, graph, _ = make()
    calls = 0

    async def change(intent):
        nonlocal calls
        calls += 1
        return intent if calls < 3 else intent.model_copy(update={"metadata_sha256": "9" * 64})

    publisher.revalidate = change
    with pytest.raises(PublishError):
        await run(publisher, i, p)
    assert posts(graph) == ["123/media"]


def test_source_video_lineage_is_bound():
    i = intent()
    data = i.model_dump()
    data["video"]["key"] = data["source_video"]["key"]
    with pytest.raises(ValueError):
        PublishIntent.model_validate(data)


async def test_corrupted_duplicate_marker_fails_closed():
    i, p, publisher, table, graph, _ = make()
    await run(publisher, i, p)
    marker = next(key for key in table.rows if key[1].startswith("content:"))
    del table.rows[marker]
    with pytest.raises(PublishError):
        await run(publisher, i, p)
    assert len(posts(graph)) == 2


@pytest.mark.parametrize("invalid", ["timeout", "id", "host", "query", "userinfo", "path"])
async def test_optional_permalink_never_rewrites_confirmed_publication(invalid):
    i, p, publisher, _, graph, _ = make()
    if invalid == "timeout":
        graph.fail = "789"
    elif invalid == "id":
        graph.permalink_id = "700"
    elif invalid == "host":
        graph.permalink = "https://instagram.com.evil.example/reel/ABc_123/"
    elif invalid == "query":
        graph.permalink += "?secret=hidden"
    elif invalid == "userinfo":
        graph.permalink = "https://www.instagram.com@evil.example/reel/ABc_123/"
    elif invalid == "path":
        graph.permalink = "https://www.instagram.com/accounts/login/"
    result = await run(publisher, i, p)
    assert result.state == "PUBLISHED" and result.media_id == "789"
    assert result.permalink is None
    graph.fail = None
    graph.permalink_id = "789"
    graph.permalink = "https://www.instagram.com/p/ABc_123/"
    replay = await run(publisher, i, p)
    assert replay.state == "PUBLISHED" and replay.media_id == "789"
    assert replay.permalink == graph.permalink
    assert posts(graph) == ["123/media", "123/media_publish"]
