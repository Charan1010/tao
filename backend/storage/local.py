"""File-system artifact store for local development (04 §1, 06 B8)."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from pathlib import Path

from backend.storage.interface import (
    ArtifactExists,
    ArtifactNotFound,
    ArtifactRef,
    sha256_hex,
    validate_key,
)

_LOCK_RETRIES = 5


class LocalArtifactStore:
    """Create-only, atomic writes under ``root/artifacts``; safe across separate processes.

    Uses write-to-temp + hard link, which fails atomically if the target already exists.
    """

    def __init__(self, root: Path) -> None:
        self._root = (Path(root) / "artifacts").resolve()

    def _path(self, key: str) -> Path:
        path = (self._root / validate_key(key)).resolve()
        if not path.is_relative_to(self._root):
            raise ArtifactNotFound(key)
        return path

    async def put_bytes(self, key: str, data: bytes, *, content_type: str) -> ArtifactRef:
        path = self._path(key)
        await asyncio.to_thread(self._write_once, path, data)
        return ArtifactRef(
            key=key, sha256=sha256_hex(data), size=len(data), content_type=content_type
        )

    async def get_bytes(self, key: str) -> bytes:
        path = self._path(key)
        try:
            return await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError as exc:
            raise ArtifactNotFound(key) from exc

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(self._path(key).is_file)

    @staticmethod
    def _write_once(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        tmp.write_bytes(data)
        try:
            for attempt in range(_LOCK_RETRIES):
                try:
                    os.link(tmp, path)
                    return
                except FileExistsError:
                    if path.read_bytes() == data:
                        return  # idempotent re-write
                    raise ArtifactExists(str(path.name)) from None
                except PermissionError:
                    # Transient Windows/OneDrive/AV lock; retry briefly.
                    if attempt == _LOCK_RETRIES - 1:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        finally:
            tmp.unlink(missing_ok=True)
