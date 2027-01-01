"""Separate local SQLite daily dry-run store using atomic create and compare-exchange."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from azure.data.tables import UpdateMode
from azure.data.tables.aio import TableClient

from backend.storage.workflow_state import StateConflict, StateNotFound, VersionConflict
from backend.workflows.daily import (
    DailyCreate,
    DailyPhase,
    DailySnapshot,
    DailyState,
    validate_transition,
)


class LocalDailyStore:
    """Local offline store only; not suitable for multiple cloud replicas."""

    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "daily-dry-run.sqlite3"
        with self._connection() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS daily (
                    policy_id TEXT NOT NULL, local_day TEXT NOT NULL,
                    version INTEGER NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(policy_id, local_day)
                )
            """)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _decode(row: sqlite3.Row) -> DailySnapshot:
        state = DailyState.model_validate_json(row["payload"])
        if state.policy_id != row["policy_id"] or state.local_day.isoformat() != row["local_day"]:
            raise StateConflict("Daily row identity mismatch")
        return DailySnapshot(state, str(row["version"]))

    @staticmethod
    def _lookup(db: sqlite3.Connection, policy_id: str, day: date) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM daily WHERE policy_id=? AND local_day=?",
            (policy_id, day.isoformat()),
        ).fetchone()
        if row is None:
            raise StateNotFound("Daily reservation not found")
        return row

    async def create(self, state: DailyState) -> DailyCreate:
        return await asyncio.to_thread(self._create, state)

    def _create(self, state: DailyState) -> DailyCreate:
        state = DailyState.model_validate(state.model_dump())
        if state.phase not in {DailyPhase.PLANNED, DailyPhase.SKIPPED}:
            raise StateConflict("A new daily row cannot be completed before reservation")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            result = db.execute(
                "INSERT OR IGNORE INTO daily VALUES (?, ?, 1, ?)",
                (state.policy_id, state.local_day.isoformat(), state.model_dump_json()),
            )
            # Competing scheduler proposals are never substituted for the already-reserved topic.
            return DailyCreate(self._decode(self._lookup(db, *state.key)), result.rowcount == 1)

    async def read(self, policy_id: str, local_day: date) -> DailySnapshot:
        return await asyncio.to_thread(self._read, policy_id, local_day)

    def _read(self, policy_id: str, local_day: date) -> DailySnapshot:
        with self._connection() as db:
            return self._decode(self._lookup(db, policy_id, local_day))

    async def recent(self, policy_id: str, before: date, *, days: int) -> list[DailyState]:
        if not 1 <= days <= 90:
            raise ValueError("Daily history window must be 1..90 days")
        return await asyncio.to_thread(self._recent, policy_id, before, days)

    def _recent(self, policy_id: str, before: date, days: int) -> list[DailyState]:
        with self._connection() as db:
            rows = db.execute(
                "SELECT * FROM daily WHERE policy_id=? AND local_day>=? AND local_day<? "
                "ORDER BY local_day",
                (policy_id, (before - timedelta(days=days)).isoformat(), before.isoformat()),
            )
            return [self._decode(r).state for r in rows]

    async def compare_exchange(self, snapshot: DailySnapshot, state: DailyState) -> DailySnapshot:
        return await asyncio.to_thread(self._compare_exchange, snapshot, state)

    def _compare_exchange(self, snapshot: DailySnapshot, state: DailyState) -> DailySnapshot:
        validate_transition(snapshot, state)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            actual = self._decode(self._lookup(db, *state.key))
            if actual != snapshot:
                raise VersionConflict("Daily reservation changed")
            version = int(snapshot.version)
            result = db.execute(
                "UPDATE daily SET version=?,payload=? WHERE policy_id=? AND local_day=? "
                "AND version=?",
                (
                    version + 1,
                    state.model_dump_json(),
                    state.policy_id,
                    state.local_day.isoformat(),
                    version,
                ),
            )
            if result.rowcount != 1:
                raise VersionConflict("Daily reservation changed")
            return DailySnapshot(state, str(version + 1))


class AzureDailyStore:
    """Real ETag adapter for a separately provisioned *dry-run* Table.

    Caller supplies an authenticated async TableClient. No resource creation, credential
    discovery, live authorization or job dispatch takes place here.
    """

    def __init__(self, table: TableClient) -> None:
        self._table = table

    @staticmethod
    def _partition(policy_id: str) -> str:
        return f"dry-run:{policy_id}"

    @classmethod
    def _decode(cls, row) -> DailySnapshot:
        state = DailyState.model_validate_json(row["Payload"])
        tag = row.metadata.get("etag")
        if (
            row["PartitionKey"] != cls._partition(state.policy_id)
            or row["RowKey"] != state.local_day.isoformat()
            or not isinstance(tag, str)
            or not tag
        ):
            raise StateConflict("Daily row identity/version mismatch")
        return DailySnapshot(state, tag)

    @classmethod
    def _row(cls, state: DailyState) -> dict:
        return {
            "PartitionKey": cls._partition(state.policy_id),
            "RowKey": state.local_day.isoformat(),
            "Payload": state.model_dump_json(),
        }

    async def create(self, state: DailyState) -> DailyCreate:
        state = DailyState.model_validate(state.model_dump())
        if state.phase not in {DailyPhase.PLANNED, DailyPhase.SKIPPED}:
            raise StateConflict("A new daily row cannot be completed before reservation")
        try:
            await self._table.create_entity(self._row(state))
            created = True
        except ResourceExistsError:
            created = False
        return DailyCreate(await self.read(*state.key), created)

    async def read(self, policy_id: str, local_day: date) -> DailySnapshot:
        try:
            row = await self._table.get_entity(self._partition(policy_id), local_day.isoformat())
        except ResourceNotFoundError as exc:
            raise StateNotFound("Daily reservation not found") from exc
        return self._decode(row)

    async def recent(self, policy_id: str, before: date, *, days: int) -> list[DailyState]:
        if not 1 <= days <= 90:
            raise ValueError("Daily history window must be 1..90 days")
        rows = self._table.query_entities(
            "PartitionKey eq @pk and RowKey ge @start and RowKey lt @end",
            parameters={
                "pk": self._partition(policy_id),
                "start": (before - timedelta(days=days)).isoformat(),
                "end": before.isoformat(),
            },
        )
        states = []
        async for row in rows:
            snapshot = self._decode(row)
            state = snapshot.state
            if (
                state.policy_id != policy_id
                or not before - timedelta(days=days) <= state.local_day < before
            ):
                raise StateConflict("Daily history query returned foreign row")
            states.append(state)
        return sorted(states, key=lambda s: s.local_day)

    async def compare_exchange(self, snapshot: DailySnapshot, state: DailyState) -> DailySnapshot:
        validate_transition(snapshot, state)
        # ETag alone cannot validate a forged snapshot payload. Read and compare exact prior state.
        if await self.read(*state.key) != snapshot:
            raise VersionConflict("Daily reservation changed")
        try:
            response = await self._table.update_entity(
                self._row(state),
                mode=UpdateMode.REPLACE,
                etag=snapshot.version,
                match_condition=MatchConditions.IfNotModified,
            )
        except HttpResponseError as exc:
            if exc.status_code in (409, 412):
                raise VersionConflict("Daily reservation changed") from exc
            raise
        tag = response.get("etag")
        if not isinstance(tag, str) or not tag:
            raise StateConflict("Azure Table update returned no ETag")
        # Do not pair our state with a later reader's ETag.
        return DailySnapshot(state, tag)
