"""Async Azure Storage adapters: immutable blobs and an ETag-guarded episode partition.

Storage resources are provisioned separately. This code never creates accounts, containers
or tables. Callers supply authenticated async SDK clients.
"""

from __future__ import annotations

import hashlib
import heapq
from collections import OrderedDict
from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from azure.data.tables import UpdateMode
from azure.data.tables.aio import TableClient
from azure.storage.blob import ContentSettings
from azure.storage.blob.aio import BlobClient, ContainerClient

from backend.storage.interface import (
    ArtifactExists,
    ArtifactNotFound,
    ArtifactRef,
    sha256_hex,
    validate_key,
)
from backend.storage.workflow_state import (
    CreateResult,
    StateConflict,
    StateNotFound,
    VersionConflict,
    VersionedState,
)
from backend.workflows.contracts import EpisodeState, OwnerIdentity, RunPhase, Stage
from backend.workflows.events import MAX_EVENTS, EventKind, WorkflowEvent, new_event

_STATE_ROW = "state"
_MAX_PROPERTY_BYTES = 64 * 1024
_CAS_ATTEMPTS = 5
_VERIFIED_CACHE_SIZE = 128


def _bounded_json(payload: str) -> str:
    # Azure Table's Edm.String property limit is 64 KiB (UTF-16).
    if len(payload.encode("utf-16-le")) > _MAX_PROPERTY_BYTES:
        raise StateConflict("State or event exceeds storage property limit")
    return payload


def _conflict(exc: HttpResponseError) -> bool:
    return exc.status_code in (409, 412)


def _etag(entity) -> str:
    tag = entity.metadata.get("etag")
    if not isinstance(tag, str) or not tag:
        raise StateConflict("Azure Table response lacks version")
    return tag


def _decode(entity) -> VersionedState:
    state = EpisodeState.model_validate_json(entity["Payload"])
    if str(state.episode_id) != entity["PartitionKey"] or state.owner.key != entity["OwnerKey"]:
        raise StateConflict("Stored episode identity mismatch")
    return VersionedState(state, _etag(entity))


def _event_key(sequence: int) -> str:
    return f"event-{sequence:06d}"


class AzureTableStateStore:
    """One partition per deterministic episode UUID; state and events share an atomic batch."""

    def __init__(self, table: TableClient) -> None:
        self._table = table

    async def _entity(self, episode_id: UUID):
        try:
            return await self._table.get_entity(str(episode_id), _STATE_ROW)
        except ResourceNotFoundError as exc:
            raise StateNotFound("Episode not found") from exc

    async def create(
        self, state: EpisodeState, *, idempotency_key: str, request_hash: str
    ) -> CreateResult:
        expected = uuid5(NAMESPACE_URL, f"tao:episode:v1:{state.owner.key}:{idempotency_key}")
        if state.episode_id != expected:
            raise StateConflict("Episode ID does not match the owner's request key")
        key_hash = sha256_hex(idempotency_key.encode())
        row = {
            "PartitionKey": str(state.episode_id),
            "RowKey": _STATE_ROW,
            "OwnerKey": state.owner.key,
            "RequestKeyHash": key_hash,
            "RequestHash": request_hash,
            "Payload": _bounded_json(state.model_dump_json()),
            "EventSequence": 0,
        }
        try:
            await self._table.create_entity(row)
            created = True
        except ResourceExistsError:
            created = False
        existing = await self._entity(state.episode_id)
        if (
            existing["OwnerKey"] != state.owner.key
            or existing["RequestKeyHash"] != key_hash
            or existing["RequestHash"] != request_hash
        ):
            raise StateConflict("Idempotency key reused with a different request")
        return CreateResult(_decode(existing), created)

    async def read(self, episode_id: UUID) -> VersionedState:
        return _decode(await self._entity(episode_id))

    async def list_owned(self, owner: OwnerIdentity, *, limit: int = 50) -> list[EpisodeState]:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be 1..100")
        # V1 is a single private studio. Owner history is a filtered table scan, not an
        # indexed lookup. Keep only the requested newest rows in memory; introduce a
        # separate history index if measured volume makes scans costly.
        newest: list[tuple[object, str, EpisodeState]] = []
        rows = self._table.query_entities(
            "RowKey eq @row and OwnerKey eq @owner",
            parameters={"row": _STATE_ROW, "owner": owner.key},
        )
        async for row in rows:
            snapshot = _decode(row)
            state = snapshot.state
            if state.owner != owner:
                raise StateConflict("Stored owner does not match query")
            item = (state.created_at, str(state.episode_id), state)
            if len(newest) < limit:
                heapq.heappush(newest, item)
            elif item[:2] > newest[0][:2]:
                heapq.heapreplace(newest, item)
        return [row[2] for row in sorted(newest, reverse=True)]

    async def compare_exchange(
        self, snapshot: VersionedState, state: EpisodeState
    ) -> VersionedState:
        previous = snapshot.state
        if (
            state.episode_id != previous.episode_id
            or state.owner != previous.owner
            or state.created_at != previous.created_at
        ):
            raise StateConflict("Episode identity is immutable")
        try:
            result = await self._table.update_entity(
                {
                    "PartitionKey": str(state.episode_id),
                    "RowKey": _STATE_ROW,
                    "Payload": _bounded_json(state.model_dump_json()),
                },
                mode=UpdateMode.MERGE,
                etag=snapshot.version,
                match_condition=MatchConditions.IfNotModified,
            )
        except HttpResponseError as exc:
            if _conflict(exc):
                raise VersionConflict("State was changed by another process") from exc
            raise
        # Use the version from this update, not a later point read (which could get
        # another writer's version paired with our stale state).
        etag = result.get("etag")
        if not isinstance(etag, str) or not etag:
            raise StateConflict("Azure Table update returned no ETag")
        return VersionedState(state, etag)

    async def append_event(
        self,
        episode_id: UUID,
        revision: int,
        run_id: UUID,
        claim_id: UUID,
        stage: Stage,
        kind: EventKind,
        payload: dict,
    ) -> WorkflowEvent | None:
        for _ in range(_CAS_ATTEMPTS):
            row = await self._entity(episode_id)
            snapshot = _decode(row)
            state = snapshot.state
            if (
                state.revision != revision
                or state.active_run_id != run_id
                or state.active_run.claim_id != claim_id
                or state.active_run.phase != RunPhase.CLAIMED
                or state.next_stage != stage
            ):
                raise StateConflict("Event producer no longer owns this active stage")
            sequence = int(row["EventSequence"]) + 1
            if sequence > MAX_EVENTS:
                return None
            event = new_event(sequence, episode_id, revision, run_id, stage, kind, payload)
            try:
                # One batch commit checks the old state version, increments the cursor,
                # and inserts the event. A failed precondition cannot orphan a sequence.
                await self._table.submit_transaction(
                    [
                        (
                            "update",
                            {
                                "PartitionKey": str(episode_id),
                                "RowKey": _STATE_ROW,
                                "EventSequence": sequence,
                            },
                            {
                                "mode": UpdateMode.MERGE,
                                "etag": snapshot.version,
                                "match_condition": MatchConditions.IfNotModified,
                            },
                        ),
                        (
                            "create",
                            {
                                "PartitionKey": str(episode_id),
                                "RowKey": _event_key(sequence),
                                "Payload": _bounded_json(event.model_dump_json()),
                            },
                        ),
                    ]
                )
            except HttpResponseError as exc:
                if _conflict(exc):
                    continue
                raise
            return event
        raise VersionConflict("Event cursor contention; retry")

    async def list_events(
        self, episode_id: UUID, *, after: int = 0, limit: int = 100
    ) -> list[WorkflowEvent]:
        if not 0 <= after <= MAX_EVENTS or not 1 <= limit <= 100:
            raise ValueError("Invalid bounded event cursor")
        rows = self._table.query_entities(
            "PartitionKey eq @pk and RowKey gt @after and RowKey lt @stop",
            parameters={"pk": str(episode_id), "after": _event_key(after), "stop": "event."},
            results_per_page=limit,
        )
        result = []
        async for row in rows:
            event = WorkflowEvent.model_validate_json(row["Payload"])
            if event.episode_id != episode_id or row["RowKey"] != _event_key(event.sequence):
                raise StateConflict("Stored event identity mismatch")
            result.append(event)
            if len(result) >= limit:
                break
        return result


@dataclass(frozen=True)
class VerifiedBlob:
    client: BlobClient
    etag: str
    size: int


class AzureBlobArtifactStore:
    """Create-only Block Blob bytes, verified against exact content hash and service ETag."""

    def __init__(self, container: ContainerClient) -> None:
        self._container = container
        self._verified: OrderedDict[tuple[str, str, str, int], None] = OrderedDict()

    def _client(self, key: str) -> BlobClient:
        return self._container.get_blob_client(validate_key(key))

    async def put_bytes(self, key: str, data: bytes, *, content_type: str) -> ArtifactRef:
        client = self._client(key)
        digest = sha256_hex(data)
        try:
            await client.upload_blob(
                data,
                overwrite=False,
                metadata={"sha256": digest},
                content_settings=ContentSettings(content_type=content_type),
            )
        except ResourceExistsError:
            # Existing metadata alone is not proof: verify actual bytes, not just metadata.
            try:
                await self.verify(key, digest, len(data))
            except ArtifactNotFound as mismatch:
                raise ArtifactExists(key) from mismatch
            # An identical immutable payload is an idempotent retry.
        return ArtifactRef(key, digest, len(data), content_type)

    async def exists(self, key: str) -> bool:
        return await self._client(key).exists()

    async def get_bytes(self, key: str) -> bytes:
        client = self._client(key)
        try:
            props = await client.get_blob_properties()
            download = await client.download_blob(
                etag=props.etag, match_condition=MatchConditions.IfNotModified
            )
            data = await download.readall()
            if len(data) != props.size or sha256_hex(data) != (props.metadata or {}).get("sha256"):
                raise ArtifactNotFound("Stored blob did not pass integrity validation")
            return data
        except HttpResponseError as exc:
            if exc.status_code in (404, 412):
                raise ArtifactNotFound(key) from exc
            raise

    async def verify(self, key: str, digest: str, size: int) -> VerifiedBlob:
        client = self._client(key)
        try:
            props = await client.get_blob_properties()
            if (
                props.size != size
                or (props.metadata or {}).get("sha256") != digest
                or not props.etag
            ):
                raise ArtifactNotFound("Stored blob did not match the committed pointer")
            cache_key = (key, props.etag, digest, size)
            if cache_key in self._verified:
                self._verified.move_to_end(cache_key)
            else:
                # Stream the full SHA once for this exact ETag without loading the media into RAM.
                stream = await client.download_blob(
                    etag=props.etag, match_condition=MatchConditions.IfNotModified
                )
                hasher = hashlib.sha256()
                count = 0
                async for chunk in stream.chunks():
                    hasher.update(chunk)
                    count += len(chunk)
                if count != size or hasher.hexdigest() != digest:
                    raise ArtifactNotFound("Stored blob failed content hash validation")
                self._verified[cache_key] = None
                if len(self._verified) > _VERIFIED_CACHE_SIZE:
                    self._verified.popitem(last=False)
            return VerifiedBlob(client, props.etag, size)
        except HttpResponseError as exc:
            if exc.status_code in (404, 412):
                raise ArtifactNotFound(key) from exc
            raise
