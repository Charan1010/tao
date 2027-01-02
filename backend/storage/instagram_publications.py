"""Azure atomic publication dedupe and ETag claims. Credentials are injected."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError
from azure.data.tables import UpdateMode
from azure.data.tables.aio import TableClient

from backend.providers.instagram import PublishError
from backend.workflows.instagram_publish_contracts import (
    PublicationRecord,
    PublishIntent,
    PublishPermit,
    StandingPublicationGrant,
    derive_standing_permit,
    standing_permit_id,
    validate_transition,
)


@dataclass(frozen=True)
class PublicationSnapshot:
    record: PublicationRecord
    etag: str


class PermitSource(Protocol):
    async def read(self, permit_id: UUID) -> PublishPermit: ...


class PublicationLedger(Protocol):
    async def reserve(self, permit: PublishPermit) -> PublicationSnapshot: ...
    async def read(self, permit: PublishPermit) -> PublicationSnapshot: ...
    async def compare_exchange(
        self, previous: PublicationSnapshot, next_record: PublicationRecord
    ) -> bool: ...


class AzurePermitReader:
    """Use a separate authorization table with read-only runtime identity.

    No create/update method exists here. A trusted owner authorization path must
    issue the complete immutable permit into that table. LLM results cannot do so.
    """

    def __init__(self, table: TableClient) -> None:
        self._table = table

    async def read(self, permit_id: UUID) -> PublishPermit:
        try:
            key = str(permit_id)
            entity = await self._table.get_entity("owner-publication-permits", key)
            permit = PublishPermit.model_validate_json(entity["Payload"])
            if (
                entity["PartitionKey"] != "owner-publication-permits"
                or entity["RowKey"] != key
                or permit.permit_id != permit_id
                or permit.source != "owner_one_shot"
            ):
                raise ValueError
            return permit
        except Exception:
            raise PublishError("Owner publication authorization unavailable") from None


class AzureStandingPermitReader:
    """Read-only bounded standing authorization, bound to one trusted candidate.

    Each read re-fetches the current owner grant. Derived candidate permits are
    never written to the authority table, and exact equality is checked by the
    publisher immediately before either POST.
    """

    def __init__(
        self,
        table: TableClient,
        intent: PublishIntent,
        policy_sha256: str,
        grant_id: UUID,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._table = table
        self._intent = PublishIntent.model_validate(intent.model_dump())
        self._policy_sha256, self._grant_id, self._clock = policy_sha256, grant_id, clock
        self.permit_id = standing_permit_id(grant_id, self._intent)

    async def read(self, permit_id: UUID) -> PublishPermit:
        partition = "owner-standing-publication-grants"
        try:
            if permit_id != self.permit_id:
                raise ValueError
            key = str(self._grant_id)
            row = await self._table.get_entity(partition, key)
            grant = StandingPublicationGrant.model_validate_json(row["Payload"])
            if (
                row["PartitionKey"] != partition
                or row["RowKey"] != key
                or grant.grant_id != self._grant_id
            ):
                raise ValueError
            return derive_standing_permit(
                grant, self._intent, policy_sha256=self._policy_sha256, now=self._clock()
            )
        except Exception:
            raise PublishError("Current standing publication authorization unavailable") from None


class AzurePublicationLedger:
    """Account partition: atomically reserve episode, day, source and derivative SHA."""

    def __init__(self, table: TableClient) -> None:
        self._table = table

    @staticmethod
    def _keys(permit: PublishPermit) -> tuple[str, str]:
        i = permit.intent
        return f"instagram:{i.account_id}", f"episode:{i.episode_id}"

    @classmethod
    def _entity(cls, record: PublicationRecord) -> dict:
        pk, rk = cls._keys(record.permit)
        return {"PartitionKey": pk, "RowKey": rk, "Payload": record.model_dump_json()}

    @staticmethod
    def _tag(entity) -> str:
        etag = entity.metadata.get("etag")
        if not isinstance(etag, str) or not etag:
            raise ValueError
        return etag

    @staticmethod
    def _marker_keys(permit: PublishPermit) -> tuple[str, ...]:
        intent = permit.intent
        # One common content namespace prevents cross-role reuse of a former source
        # as a derivative (or vice versa); equal digests need only one marker.
        return tuple(
            sorted(
                {
                    f"content:{intent.video.sha256}",
                    f"content:{intent.source_video.sha256}",
                    f"day:{intent.local_day.isoformat()}",
                }
            )
        )

    async def read(self, permit: PublishPermit) -> PublicationSnapshot:
        pk, rk = self._keys(permit)
        try:
            entity = await self._table.get_entity(pk, rk)
            record = PublicationRecord.model_validate_json(entity["Payload"])
            if entity["PartitionKey"] != pk or entity["RowKey"] != rk or record.permit != permit:
                raise ValueError
            for marker_key in self._marker_keys(permit):
                marker = await self._table.get_entity(pk, marker_key)
                if (
                    marker["PartitionKey"] != pk
                    or marker["RowKey"] != marker_key
                    or marker["Episode"] != rk
                ):
                    raise ValueError
                self._tag(marker)
            return PublicationSnapshot(record, self._tag(entity))
        except Exception:
            raise PublishError("Publication ledger identity unavailable") from None

    async def reserve(self, permit: PublishPermit) -> PublicationSnapshot:
        permit = PublishPermit.model_validate(permit.model_dump())
        pk, rk = self._keys(permit)
        record = PublicationRecord(permit=permit)
        # Alternate uniqueness keys live in the same Azure partition.
        markers = [
            {"PartitionKey": pk, "RowKey": key, "Episode": rk} for key in self._marker_keys(permit)
        ]
        try:
            await self._table.submit_transaction(
                [("create", self._entity(record)), *[("create", m) for m in markers]]
            )
        except HttpResponseError as exc:
            if exc.status_code not in (409, 412):
                raise PublishError("Publication reservation failed") from None
        except Exception:
            # Lost acknowledgment grants no dispatch permission.
            raise PublishError("Publication reservation outcome unknown") from None
        # A different episode with same day/content has no matching row.
        return await self.read(permit)

    async def compare_exchange(
        self, previous: PublicationSnapshot, next_record: PublicationRecord
    ) -> bool:
        next_record = PublicationRecord.model_validate(next_record.model_dump())
        validate_transition(previous.record, next_record)
        if await self.read(previous.record.permit) != previous:
            return False
        try:
            result = await self._table.update_entity(
                self._entity(next_record),
                mode=UpdateMode.REPLACE,
                etag=previous.etag,
                match_condition=MatchConditions.IfNotModified,
            )
            # Never dispatch because an update produced an ambiguous or missing acknowledgement.
            if not isinstance(result.get("etag"), str) or not result["etag"]:
                raise ValueError
            return True
        except HttpResponseError as exc:
            if exc.status_code in (409, 412):
                return False
            raise PublishError("Publication state update failed") from None
        except Exception:
            raise PublishError("Publication state update outcome unknown") from None
