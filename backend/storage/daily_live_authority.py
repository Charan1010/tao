"""Read-only policy grant in a dedicated Table of the same storage account.

The scheduler identity receives read-only access to this table; it must not
create, update or delete grants. This object makes no credentials or clients.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from azure.core.exceptions import ResourceNotFoundError
from azure.data.tables.aio import TableClient
from pydantic import model_validator

from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import AutonomousLiveBinding, OwnerIdentity, Sha256
from backend.workflows.daily import FrozenModel, local_day
from backend.workflows.daily_live_policy import LivePolicy


class GenerationGrant(FrozenModel):
    owner: OwnerIdentity
    policy_sha256: Sha256
    starts_at: datetime
    expires_at: datetime
    enabled: bool = False

    @model_validator(mode="after")
    def validate_dates(self):
        if (
            self.starts_at.tzinfo is None
            or self.expires_at.tzinfo is None
            or self.starts_at >= self.expires_at
            or self.expires_at > self.starts_at + timedelta(days=31)
        ):
            raise ValueError("Generation grant requires a bounded timezone-aware interval")
        return self


class AzureLivePolicyAuthority:
    """No create/update API; re-read on every paid boundary to honor revocation."""

    def __init__(self, table: TableClient) -> None:
        self._table = table

    async def verify(self, policy: LivePolicy, binding: AutonomousLiveBinding) -> None:
        partition = "owner-generation-grants"
        key = policy.budget.policy_id
        try:
            row = await self._table.get_entity(partition, key)
        except ResourceNotFoundError as exc:
            raise StateConflict("No owner generation grant") from exc
        tag = row.metadata.get("etag")
        if (
            row["PartitionKey"] != partition
            or row["RowKey"] != key
            or not isinstance(tag, str)
            or not tag
        ):
            raise StateConflict("Owner grant identity or version mismatch")
        grant = GenerationGrant.model_validate_json(row["Payload"])
        now = datetime.now(UTC)
        if (
            not grant.enabled
            or not grant.starts_at <= now < grant.expires_at
            or grant.owner != policy.owner
            or grant.policy_sha256 != policy.sha256
            or binding.policy_sha256 != grant.policy_sha256
            or binding.policy_id != key
            or binding.local_day != local_day(now)
        ):
            raise StateConflict("Owner generation grant is expired, disabled or does not match")
