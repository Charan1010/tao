"""ETag-protected persistent daily execution state, in the existing Storage Account.

This adapter holds the full offline orchestration record. It does not grant production
permissions, create resources, or dispatch any jobs. A production policy namespace will
require a separate authorization boundary.
"""

from __future__ import annotations

from datetime import date, timedelta

from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from azure.data.tables import UpdateMode
from azure.data.tables.aio import TableClient

from backend.storage.interface import sha256_hex
from backend.storage.workflow_state import StateConflict, StateNotFound, VersionConflict
from backend.workflows.contracts import OwnerIdentity
from backend.workflows.daily_orchestration import (
    DailyExecution,
    ExecutionSnapshot,
    LiveScheduledPolicy,
    Phase,
    _transition,
)


class DuplicateTopic(StateConflict):
    """Exact topic fingerprint already reserved in the daily policy."""


class AzureExecutionStore:
    def __init__(
        self, table: TableClient, *, live: bool = False, owner: OwnerIdentity | None = None
    ) -> None:
        if live != (owner is not None):
            raise StateConflict("Live daily store requires exact owner identity")
        self._table = table
        self.live = live
        self.owner = owner

    @property
    def supports_live(self) -> bool:
        return self.live

    def _pk(self, policy_id: str) -> str:
        if self.live:
            assert self.owner is not None
            return "daily-execution-live:" + sha256_hex(self.owner.key.encode())
        return f"daily-execution-offline:{policy_id}"

    def _row(self, state: DailyExecution) -> dict:
        return {
            "PartitionKey": self._pk(state.policy.policy_id),
            "RowKey": state.local_day.isoformat(),
            "Payload": state.model_dump_json(),
        }

    def _decode(self, row) -> ExecutionSnapshot:
        state = DailyExecution.model_validate_json(row["Payload"])
        tag = row.metadata.get("etag")
        if isinstance(state.policy, LiveScheduledPolicy) != self.live or (
            self.live and state.policy.owner != self.owner
        ):
            raise StateConflict("Daily execution namespace or owner mismatch")
        if (
            row["PartitionKey"] != self._pk(state.policy.policy_id)
            or row["RowKey"] != state.local_day.isoformat()
            or not isinstance(tag, str)
            or not tag
        ):
            raise StateConflict("Daily execution identity or ETag mismatch")
        return ExecutionSnapshot(state, tag)

    async def create(self, state: DailyExecution) -> tuple[ExecutionSnapshot, bool]:
        state = DailyExecution.model_validate(state.model_dump())
        if isinstance(state.policy, LiveScheduledPolicy) != self.live or (
            self.live and state.policy.owner != self.owner
        ):
            raise StateConflict("Daily execution namespace or owner mismatch")
        if state.phase != Phase.SEED_PENDING:
            raise StateConflict("Daily execution must first reserve a seed")
        try:
            await self._table.create_entity(self._row(state))
            created = True
        except ResourceExistsError:
            created = False
        saved = await self.read(*state.key)
        if saved.state.policy != state.policy:
            raise StateConflict("Daily execution policy changed after reservation")
        return saved, created

    async def read(self, policy_id: str, day: date) -> ExecutionSnapshot:
        try:
            row = await self._table.get_entity(self._pk(policy_id), day.isoformat())
        except ResourceNotFoundError as exc:
            raise StateNotFound("Missing daily execution") from exc
        snapshot = self._decode(row)
        if snapshot.state.key != (policy_id, day):
            raise StateConflict("Daily execution foreign row")
        return snapshot

    async def recent(self, policy_id: str, day: date) -> list[DailyExecution]:
        start = day - timedelta(days=30)
        rows = self._table.query_entities(
            "PartitionKey eq @pk and RowKey ge @start and RowKey lt @end",
            parameters={
                "pk": self._pk(policy_id),
                "start": start.isoformat(),
                "end": day.isoformat(),
            },
        )
        states = []
        async for row in rows:
            state = self._decode(row).state
            if (
                (not self.live and state.policy.policy_id != policy_id)
                or (self.live and state.policy.owner != self.owner)
                or not start <= state.local_day < day
            ):
                raise StateConflict("Daily execution history returned foreign row")
            states.append(state)
        return sorted(states, key=lambda state: state.local_day)

    async def compare_exchange(
        self, snapshot: ExecutionSnapshot, state: DailyExecution
    ) -> ExecutionSnapshot:
        state = DailyExecution.model_validate(state.model_dump())
        _transition(snapshot.state, state)
        if await self.read(*state.key) != snapshot:
            raise VersionConflict("Daily execution changed")
        if (
            self.live
            and snapshot.state.phase == Phase.SEED_PENDING
            and state.phase == Phase.PLANNED
        ):
            assert state.topic is not None
            # Exact topic reservation and planned state are one ETag conditional transaction.
            # Permanent fingerprint dedupe is conservative; no cross-day race.
            topic_key = "topic-" + state.topic.fingerprint
            try:
                await self._table.submit_transaction(
                    [
                        (
                            "update",
                            self._row(state),
                            {
                                "mode": UpdateMode.REPLACE,
                                "etag": snapshot.version,
                                "match_condition": MatchConditions.IfNotModified,
                            },
                        ),
                        (
                            "create",
                            {
                                "PartitionKey": self._pk(state.policy.policy_id),
                                "RowKey": topic_key,
                                "Day": state.local_day.isoformat(),
                            },
                        ),
                    ]
                )
            except HttpResponseError as exc:
                if exc.status_code not in (409, 412):
                    raise
                try:
                    topic = await self._table.get_entity(
                        self._pk(state.policy.policy_id), topic_key
                    )
                except ResourceNotFoundError:
                    raise VersionConflict("Daily execution changed") from exc
                if topic.get("Day") != state.local_day.isoformat():
                    raise DuplicateTopic("Topic already reserved on an earlier date") from exc
                raise VersionConflict("Daily execution changed") from exc
            # No dispatch after uncertain reply. Confirm committed exact state.
            saved = await self.read(*state.key)
            if saved.state != state:
                raise VersionConflict("Daily topic reservation changed")
            return saved
        try:
            response = await self._table.update_entity(
                self._row(state),
                mode=UpdateMode.REPLACE,
                etag=snapshot.version,
                match_condition=MatchConditions.IfNotModified,
            )
        except HttpResponseError as exc:
            if exc.status_code in (409, 412):
                raise VersionConflict("Daily execution changed") from exc
            raise
        tag = response.get("etag")
        if not isinstance(tag, str) or not tag:
            raise StateConflict("Daily execution update returned no ETag")
        return ExecutionSnapshot(state, tag)
