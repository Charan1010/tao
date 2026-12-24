"""Local artifact store: immutable create-only writes, idempotency and key safety."""

from __future__ import annotations

import uuid

import pytest

from backend.storage.interface import (
    ArtifactExists,
    ArtifactNotFound,
    InvalidArtifactKey,
    get_json,
    put_json,
    revision_key,
)
from backend.storage.local import LocalArtifactStore

EP = str(uuid.uuid4())


async def test_write_read_and_idempotent_rewrite(tmp_path):
    store = LocalArtifactStore(tmp_path)
    key = revision_key(EP, 1, "receipts", "R01.json")
    ref = await store.put_bytes(key, b'{"a":1}', content_type="application/json")
    assert ref.size == 7 and len(ref.sha256) == 64
    assert await store.get_bytes(key) == b'{"a":1}'
    await store.put_bytes(key, b'{"a":1}', content_type="application/json")  # same bytes: ok
    assert key == f"{EP}/revisions/0001/receipts/R01.json"


async def test_different_bytes_at_existing_key_refused(tmp_path):
    store = LocalArtifactStore(tmp_path)
    key = revision_key(EP, 1, "evidence.json")
    await put_json(store, key, {"v": 1})
    with pytest.raises(ArtifactExists):
        await put_json(store, key, {"v": 2})
    assert await get_json(store, key) == {"v": 1}
    assert not list(tmp_path.rglob("*.tmp"))


@pytest.mark.parametrize(
    "key",
    ["../outside.json", f"{EP}/../../x", f"{EP}//a", "/abs/path", "a\\b", f"{EP}/.hidden", ""],
)
async def test_unsafe_keys_rejected(tmp_path, key):
    store = LocalArtifactStore(tmp_path)
    with pytest.raises(InvalidArtifactKey):
        await store.put_bytes(key, b"x", content_type="text/plain")


def test_revision_key_validates_episode_and_revision():
    with pytest.raises(ValueError):
        revision_key("EP-001", 1, "a.json")
    with pytest.raises(InvalidArtifactKey):
        revision_key(EP, 0, "a.json")


async def test_missing_artifact(tmp_path):
    store = LocalArtifactStore(tmp_path)
    with pytest.raises(ArtifactNotFound):
        await store.get_bytes(revision_key(EP, 1, "nope.json"))
    assert not await store.exists(revision_key(EP, 1, "nope.json"))
