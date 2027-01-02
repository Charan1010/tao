from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from backend.storage.daily_live_authority import AzureLivePolicyAuthority, GenerationGrant
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import OwnerIdentity
from backend.workflows.daily import local_day
from backend.workflows.daily_budget import BudgetPolicy
from backend.workflows.daily_live_policy import LivePolicy
from tests.test_daily_azure import FakeTable


async def test_authority_readonly_pinned_and_revocable():
    table = FakeTable()
    auth = AzureLivePolicyAuthority(table)
    now = datetime.now(UTC)
    policy = LivePolicy(
        owner=OwnerIdentity(tenant_id=uuid4(), object_id=uuid4()),
        budget=BudgetPolicy(
            policy_id="daily", version="v1", daily_microusd=100, monthly_microusd=1000
        ),
        instagram_account_id="123",
        target_seconds=45,
        max_images=6,
        enabled=True,
        allow_generation=True,
    )
    binding = policy.binding(local_day(now), 1)
    with pytest.raises(StateConflict):
        await auth.verify(policy, binding)
    grant = GenerationGrant(
        owner=policy.owner,
        policy_sha256=policy.sha256,
        starts_at=now - timedelta(seconds=1),
        expires_at=now + timedelta(minutes=1),
        enabled=True,
    )
    row = {
        "PartitionKey": "owner-generation-grants",
        "RowKey": "daily",
        "Payload": grant.model_dump_json(),
    }
    await table.create_entity(row)
    await auth.verify(policy, binding)
    with pytest.raises(StateConflict):
        await auth.verify(policy.model_copy(update={"max_images": 7}), binding)
    table.rows[("owner-generation-grants", "daily")]["Payload"] = grant.model_copy(
        update={"enabled": False}
    ).model_dump_json()
    with pytest.raises(StateConflict):
        await auth.verify(policy, binding)
