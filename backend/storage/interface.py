"""Artifact storage contract (04 §3, §5). Blob in Azure (M8), local files in development.

Keys follow ``{episode_id}/revisions/{0001}/...``. Writes are create-only: re-writing identical
bytes is idempotent; different bytes at an existing key are refused, so receipts, evidence and
approved scripts stay immutable per revision.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class ArtifactExists(Exception):
    """Different content already exists at an immutable key."""


class ArtifactNotFound(Exception):
    pass


class InvalidArtifactKey(ValueError):
    pass


@dataclass(frozen=True)
class ArtifactRef:
    key: str
    sha256: str
    size: int
    content_type: str


def validate_key(key: str) -> str:
    parts = key.split("/")
    if not parts or any(not _SEGMENT.match(p) or p in {".", ".."} or ".." in p for p in parts):
        raise InvalidArtifactKey(f"Invalid artifact key {key!r}")
    return key


def revision_key(episode_id: str, revision: int, *parts: str) -> str:
    """Canonical key for a per-revision artifact, e.g. ``<id>/revisions/0001/receipts/R01.json``."""
    str(uuid.UUID(episode_id))
    if not 1 <= revision <= 9999:
        raise InvalidArtifactKey("revision must be 1..9999")
    return validate_key("/".join([episode_id, "revisions", f"{revision:04d}", *parts]))


def json_bytes(payload: Any) -> bytes:
    """Stable serialization for artifacts we author (hashes are over these exact bytes)."""
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ArtifactStore(Protocol):
    async def put_bytes(self, key: str, data: bytes, *, content_type: str) -> ArtifactRef: ...

    async def get_bytes(self, key: str) -> bytes: ...

    async def exists(self, key: str) -> bool: ...


async def put_json(store: ArtifactStore, key: str, payload: Any) -> ArtifactRef:
    return await store.put_bytes(key, json_bytes(payload), content_type="application/json")


async def get_json(store: ArtifactStore, key: str) -> Any:
    return json.loads(await store.get_bytes(key))
