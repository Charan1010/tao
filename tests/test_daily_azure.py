"""Offline Azure ETag adapter regression tests with SDK-shaped fake responses."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from azure.data.tables import UpdateMode

from backend.storage.daily import AzureDailyStore
from backend.storage.workflow_state import StateConflict, VersionConflict
from backend.workflows.daily import DailyPhase, DailyState, DailyTopic, local_day

NOW = datetime(2027, 1, 1, 11, 30, tzinfo=UTC)


class Entity(dict):
    def __init__(self, row, tag):
        super().__init__(row)
        self.metadata = {"etag": tag}


class FakeTable:
    def __init__(self):
        self.rows = {}
        self.lose_next_cas = False

    async def create_entity(self, row):
        key = row["PartitionKey"], row["RowKey"]
        if key in self.rows:
            raise ResourceExistsError()
        self.rows[key] = Entity(row, "opaque-1")

    async def get_entity(self, partition_key, row_key):
        try:
            row = self.rows[(partition_key, row_key)]
            return Entity(row, row.metadata["etag"])
        except KeyError:
            raise ResourceNotFoundError() from None

    async def update_entity(self, row, *, mode, etag, match_condition):
        assert match_condition == MatchConditions.IfNotModified
        assert mode == UpdateMode.REPLACE
        key = row["PartitionKey"], row["RowKey"]
        if etag != self.rows[key].metadata["etag"] or self.lose_next_cas:
            self.lose_next_cas = False
            error = HttpResponseError()
            error.status_code = 412
            raise error
        self.rows[key] = Entity(row, "opaque-2")
        return {"etag": "opaque-2"}

    async def query_entities(self, query, *, parameters):
        assert query == "PartitionKey eq @pk and RowKey ge @start and RowKey lt @end"
        for (pk, day), row in self.rows.items():
            if pk == parameters["pk"] and parameters["start"] <= day < parameters["end"]:
                yield Entity(row, row.metadata["etag"])


def planned(question: str) -> DailyState:
    return DailyState(
        policy_id="tao-test",
        local_day=local_day(NOW),
        phase=DailyPhase.PLANNED,
        topic=DailyTopic(question=question, theme="choice", corpus_hint="gita"),
        created_at=NOW,
    )


async def test_create_competing_and_cas_only_one_wins():
    table = FakeTable()
    store = AzureDailyStore(table)
    a, b = await asyncio.gather(
        store.create(planned("How can we face uncertainty?")),
        store.create(planned("How can we choose what matters?")),
    )
    assert a.created != b.created
    assert a.snapshot == b.snapshot
    snapshot = a.snapshot
    assert next(iter(table.rows))[0] == "dry-run:tao-test"
    state = snapshot.state.model_copy(update={"phase": DailyPhase.SIMULATED, "completed_at": NOW})
    updated = await store.compare_exchange(snapshot, state)
    assert updated.version == "opaque-2"
    with pytest.raises(VersionConflict):
        await store.compare_exchange(snapshot, state)


async def test_azure_412_mapped_to_version_conflict():
    table = FakeTable()
    store = AzureDailyStore(table)
    snapshot = (await store.create(planned("How can we face uncertainty?"))).snapshot
    table.lose_next_cas = True
    done = snapshot.state.model_copy(update={"phase": DailyPhase.SIMULATED, "completed_at": NOW})
    with pytest.raises(VersionConflict):
        await store.compare_exchange(snapshot, done)


async def test_reject_corrupted_identity_or_missing_etag():
    table = FakeTable()
    store = AzureDailyStore(table)
    await store.create(planned("How can we face uncertainty?"))
    row = next(iter(table.rows.values()))
    row["RowKey"] = "not-the-date"
    with pytest.raises(StateConflict):
        await store.read("tao-test", local_day(NOW))
