from datetime import date, timedelta

import pytest

from backend.storage.daily_execution_azure import AzureExecutionStore
from backend.storage.workflow_state import StateConflict, VersionConflict
from backend.workflows.contracts import OwnerIdentity
from backend.workflows.daily import DailyTopic
from backend.workflows.daily_orchestration import DailyExecution, Phase, ScheduledPolicy
from tests.test_daily_azure import FakeTable

DAY = date(2027, 1, 1)


def state():
    return DailyExecution(
        policy=ScheduledPolicy(
            policy_id="test",
            owner=OwnerIdentity(
                tenant_id="10000000-0000-4000-8000-000000000001",
                object_id="10000000-0000-4000-8000-000000000002",
            ),
            instagram_account_id="123",
            enabled=True,
        ),
        local_day=DAY,
    )


async def test_durable_reservation_history_and_stale_cas():
    table = FakeTable()
    store = AzureExecutionStore(table)
    initial, created = await store.create(state())
    assert created
    same, created = await AzureExecutionStore(table).create(state())
    assert not created and same == initial
    planned = initial.state.model_copy(
        update={
            "phase": Phase.PLANNED,
            "topic": DailyTopic(
                question="How do we face uncertainty?", theme="choice", corpus_hint="gita"
            ),
        }
    )
    saved = await store.compare_exchange(initial, planned)
    assert saved.version == "opaque-2"
    assert await store.recent("test", DAY + timedelta(days=1)) == [planned]
    with pytest.raises(VersionConflict):
        await store.compare_exchange(initial, planned)


async def test_changed_owner_policy_rejected():
    store = AzureExecutionStore(FakeTable())
    await store.create(state())
    changed = state().model_copy(
        update={
            "policy": state().policy.model_copy(update={"target_seconds": 60}),
        }
    )
    with pytest.raises(StateConflict):
        await store.create(changed)


async def test_live_namespace_atomic_cross_day_topic_dedupe():
    from backend.storage.daily_execution_azure import DuplicateTopic
    from backend.workflows.daily_orchestration import LiveScheduledPolicy
    from tests.test_daily_budget_azure import AtomicTable

    table = AtomicTable()
    offline = state()
    store = AzureExecutionStore(table, live=True, owner=offline.policy.owner)
    live_policy = LiveScheduledPolicy(
        **{
            **offline.policy.model_dump(),
            "authorize_live": True,
            "live_policy_sha256": "a" * 64,
        }
    )
    earlier = DailyExecution(policy=live_policy, local_day=DAY)
    later = DailyExecution(policy=live_policy, local_day=DAY + timedelta(days=1))
    a, _ = await store.create(earlier)
    b, _ = await store.create(later)
    topic = DailyTopic(question="How do we face uncertainty?", theme="choice", corpus_hint="gita")
    a_next = earlier.model_copy(update={"phase": Phase.PLANNED, "topic": topic})
    b_next = later.model_copy(update={"phase": Phase.PLANNED, "topic": topic})
    assert (await store.compare_exchange(a, a_next)).state == a_next
    with pytest.raises(DuplicateTopic):
        await store.compare_exchange(b, b_next)
    assert (await store.read("test", later.local_day)).state == later
    with pytest.raises(StateConflict):
        await store.create(offline)


async def test_same_owner_policy_change_cannot_bypass_day_or_topic_lock():
    from backend.storage.daily_execution_azure import DuplicateTopic
    from backend.workflows.daily_orchestration import LiveScheduledPolicy
    from tests.test_daily_budget_azure import AtomicTable

    table = AtomicTable()
    offline = state()
    store = AzureExecutionStore(table, live=True, owner=offline.policy.owner)
    first_policy = LiveScheduledPolicy(
        **{
            **offline.policy.model_dump(),
            "authorize_live": True,
            "live_policy_sha256": "a" * 64,
        }
    )
    next_policy = first_policy.model_copy(
        update={"policy_id": "different", "live_policy_sha256": "b" * 64}
    )
    first = DailyExecution(policy=first_policy, local_day=DAY)
    a, _ = await store.create(first)
    with pytest.raises(StateConflict):
        await store.create(DailyExecution(policy=next_policy, local_day=DAY))
    topic = DailyTopic(question="How do we face uncertainty?", theme="choice", corpus_hint="gita")
    await store.compare_exchange(
        a, first.model_copy(update={"phase": Phase.PLANNED, "topic": topic})
    )
    later = DailyExecution(policy=next_policy, local_day=DAY + timedelta(days=1))
    b, _ = await store.create(later)
    with pytest.raises(DuplicateTopic):
        await store.compare_exchange(
            b, later.model_copy(update={"phase": Phase.PLANNED, "topic": topic})
        )
