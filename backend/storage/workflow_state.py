"""Storage-neutral CAS state protocol plus a transactional LOCAL-only implementation.

The SQLite file is only an offline single-computer adapter; Azure production will use Table
Storage (ETags). Both expose an opaque version and the same compare-and-set contract. No network
or paid provider belongs here. Every blocking local transaction runs outside the event loop.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID

from backend.workflows.contracts import EpisodeState, OwnerIdentity


class StateNotFound(LookupError):
    """Missing or unauthorized episode (avoid disclosing another owner's existence)."""


class StateConflict(RuntimeError):
    """Conflicting state, idempotency key, stale revision, or ownership."""


class VersionConflict(StateConflict):
    """A different writer won the compare-and-set."""


@dataclass(frozen=True)
class VersionedState:
    state: EpisodeState
    version: str


@dataclass(frozen=True)
class CreateResult:
    snapshot: VersionedState
    created: bool


class StateStore(Protocol):
    async def create(
        self, state: EpisodeState, *, idempotency_key: str, request_hash: str
    ) -> CreateResult: ...

    async def read(self, episode_id: UUID) -> VersionedState: ...

    async def list_owned(self, owner: OwnerIdentity, *, limit: int = 50) -> list[EpisodeState]: ...

    async def compare_exchange(
        self, snapshot: VersionedState, state: EpisodeState
    ) -> VersionedState: ...


class LocalStateStore:
    """Independent OS processes share transactions using stdlib SQLite on local disk.

    Not a cloud SQL service; never mount this file on remote Blob or use it across replicas.
    The production adapter must implement the same atomic create/CAS semantics with Azure Table.
    """

    def __init__(self, root: Path) -> None:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self._path = root / "workflow-state.sqlite3"
        # Constructor runs once at startup (before serving async requests).
        with self._connection() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS episodes (
                    episode_id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_hash TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    UNIQUE(owner_key, idempotency_key)
                )
                """
            )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _decode(row: sqlite3.Row) -> VersionedState:
        return VersionedState(EpisodeState.model_validate_json(row["payload"]), str(row["version"]))

    async def create(
        self, state: EpisodeState, *, idempotency_key: str, request_hash: str
    ) -> CreateResult:
        return await asyncio.to_thread(self._create, state, idempotency_key, request_hash)

    def _create(self, state: EpisodeState, idempotency_key: str, request_hash: str) -> CreateResult:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM episodes WHERE owner_key=? AND idempotency_key=?",
                (state.owner.key, idempotency_key),
            ).fetchone()
            if row is not None:
                if row["request_hash"] != request_hash:
                    raise StateConflict("Idempotency key reused with a different request")
                return CreateResult(self._decode(row), False)
            db.execute(
                """
                INSERT INTO episodes
                (episode_id, owner_key, idempotency_key, request_hash, version, created_at, payload)
                VALUES (?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    str(state.episode_id),
                    state.owner.key,
                    idempotency_key,
                    request_hash,
                    state.created_at.isoformat(),
                    state.model_dump_json(),
                ),
            )
            return CreateResult(VersionedState(state, "1"), True)

    async def read(self, episode_id: UUID) -> VersionedState:
        return await asyncio.to_thread(self._read, episode_id)

    def _read(self, episode_id: UUID) -> VersionedState:
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM episodes WHERE episode_id=?", (str(episode_id),)
            ).fetchone()
            if row is None:
                raise StateNotFound("Episode not found")
            return self._decode(row)

    async def list_owned(self, owner: OwnerIdentity, *, limit: int = 50) -> list[EpisodeState]:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be 1..100")
        return await asyncio.to_thread(self._list_owned, owner, limit)

    def _list_owned(self, owner: OwnerIdentity, limit: int) -> list[EpisodeState]:
        with self._connection() as db:
            rows = db.execute(
                "SELECT * FROM episodes WHERE owner_key=? "
                "ORDER BY created_at DESC, episode_id DESC LIMIT ?",
                (owner.key, limit),
            ).fetchall()
            return [self._decode(row).state for row in rows]

    async def compare_exchange(
        self, snapshot: VersionedState, state: EpisodeState
    ) -> VersionedState:
        return await asyncio.to_thread(self._compare_exchange, snapshot, state)

    def _compare_exchange(self, snapshot: VersionedState, state: EpisodeState) -> VersionedState:
        previous = snapshot.state
        if (
            state.episode_id != previous.episode_id
            or state.owner != previous.owner
            or state.created_at != previous.created_at
        ):
            raise StateConflict("Episode identity is immutable")
        with self._connection() as db:
            result = db.execute(
                "UPDATE episodes SET version=version+1,payload=? WHERE episode_id=? AND version=?",
                (state.model_dump_json(), str(state.episode_id), int(snapshot.version)),
            )
            if result.rowcount != 1:
                raise VersionConflict("State was changed by another process")
        return VersionedState(state, str(int(snapshot.version) + 1))
