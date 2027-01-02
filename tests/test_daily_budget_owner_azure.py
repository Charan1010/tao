"""Offline SDK-shaped transaction tests for globally serialized owner budget."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from azure.core import MatchConditions
from azure.data.tables import UpdateMode

from backend.storage.daily_budget_owner_azure import AzureOwnerDailyBudget
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import OwnerIdentity
from backend.workflows.daily_budget import BudgetExceeded, BudgetPolicy, ChargeReservation
from tests.test_daily_budget_azure import AtomicTable

DAY = date(2027, 1, 31)
NEXT = date(2027, 2, 1)
OWNER = OwnerIdentity(
    tenant_id=UUID("11111111-1111-1111-1111-111111111111"),
    object_id=UUID("22222222-2222-2222-2222-222222222222"),
)
POLICY = BudgetPolicy(
    policy_id="tao-owner-test", version="meter-v1", daily_microusd=100, monthly_microusd=150
)
PROOF = "a" * 64


class OwnerAtomicTable(AtomicTable):
    async def submit_transaction(self, operations):
        assert len(operations) == 3
        assert len({row[1]["PartitionKey"] for row in operations}) == 1
        assert len({row[1]["RowKey"] for row in operations}) == 3
        if self.reject_once:
            self.reject_once = False
            raise self.conflict(412)
        for operation, row, *kwargs in operations:
            key = row["PartitionKey"], row["RowKey"]
            if operation == "create":
                if key in self.rows:
                    raise self.conflict(409)
            else:
                assert kwargs[0]["match_condition"] == MatchConditions.IfNotModified
                assert kwargs[0]["mode"] == UpdateMode.REPLACE
                if self.rows[key].metadata["etag"] != kwargs[0]["etag"]:
                    raise self.conflict(412)
        for _, row, *_ in operations:
            self.rows[(row["PartitionKey"], row["RowKey"])] = self.entity(row)
        if self.lose_reply:
            self.lose_reply = False
            raise TimeoutError("Transaction reply lost")


def call(i, amount=60, day=DAY):
    return ChargeReservation(
        policy_id=POLICY.policy_id,
        local_day=day,
        call_id=f"{day.isoformat()}.call-{i}",
        action="llm",
        reserved_microusd=amount,
    )


def clock(day):
    return lambda: datetime(day.year, day.month, day.day, 12, tzinfo=UTC)


def budget(table, *, day=DAY, owner=OWNER, policy=POLICY):
    return AzureOwnerDailyBudget(table, owner=owner, policy=policy, clock=clock(day))


async def test_concurrent_reservations_are_globally_single_flight():
    table = OwnerAtomicTable()
    a, b = budget(table), budget(table)
    result = await asyncio.gather(
        a.reserve(POLICY, call(1, 20)),
        b.reserve(POLICY, call(2, 20)),
        return_exceptions=True,
    )
    assert result.count(True) == 1
    assert sum(isinstance(r, BudgetExceeded) for r in result) == 1
    winner = call(1, 20) if result[0] is True else call(2, 20)
    await a.settle(POLICY.policy_id, winner.call_id, 10)
    assert await a.exposure(POLICY.policy_id, DAY) == (10, 10)
    assert await b.reserve(POLICY, call(3, 20))


async def test_lost_reply_and_cross_month_unknown_require_reconciliation():
    table = OwnerAtomicTable()
    a = budget(table)
    table.reject_once = True
    table.lose_reply = True
    with pytest.raises(TimeoutError):
        await a.reserve(POLICY, call(1))
    assert not await a.reserve(POLICY, call(1))
    assert await a.exposure(POLICY.policy_id, DAY) == (60, 60)
    await a.mark_unknown(POLICY.policy_id, call(1).call_id)
    b = budget(table, day=NEXT)
    with pytest.raises(BudgetExceeded, match="unresolved"):
        await b.reserve(POLICY, call(2, 1, NEXT))
    with pytest.raises(StateConflict, match="reconciliation"):
        await b.settle(POLICY.policy_id, call(1).call_id, 0)
    with pytest.raises(ValueError):
        await b.reconcile(POLICY.policy_id, call(1).call_id, -1, proof_sha256=PROOF)
    with pytest.raises(ValueError):
        await b.reconcile(POLICY.policy_id, call(1).call_id, 10, proof_sha256="wrong")
    assert await b.reconcile(POLICY.policy_id, call(1).call_id, 10, proof_sha256=PROOF)
    assert await b.reconcile(POLICY.policy_id, call(1).call_id, 10, proof_sha256=PROOF)
    with pytest.raises(StateConflict):
        await b.reconcile(POLICY.policy_id, call(1).call_id, 10, proof_sha256="b" * 64)
    assert await b.reserve(POLICY, call(2, 1, NEXT))
    assert await b.exposure(POLICY.policy_id, DAY) == (10, 10)
    assert await b.exposure(POLICY.policy_id, NEXT) == (1, 1)


async def test_confirmed_ceiling_retains_exposure_not_fake_actual():
    a = budget(OwnerAtomicTable())
    assert await a.reserve(POLICY, call(1))
    result = await a.confirm_ceiling(POLICY.policy_id, call(1).call_id)
    assert result.actual_microusd is None and result.exposure == 60
    assert await a.confirm_ceiling(POLICY.policy_id, call(1).call_id) == result
    with pytest.raises(BudgetExceeded):
        await a.reserve(POLICY, call(2, 41))
    assert await a.reserve(POLICY, call(2, 40))
    with pytest.raises(StateConflict):
        await a.reconcile(POLICY.policy_id, call(1).call_id, 30, proof_sha256=PROOF)
    await a.settle(POLICY.policy_id, call(2, 40).call_id, 20)
    await a.reconcile(POLICY.policy_id, call(1).call_id, 30, proof_sha256=PROOF)
    assert await a.exposure(POLICY.policy_id, DAY) == (50, 50)


async def test_owner_and_policy_pinned_across_months_and_overrun_global_lock():
    table = OwnerAtomicTable()
    a = budget(table)
    assert await a.reserve(POLICY, call(1, 20))
    await a.settle(POLICY.policy_id, call(1, 20).call_id, 21)
    with pytest.raises(BudgetExceeded, match="locked"):
        await budget(table, day=NEXT).reserve(POLICY, call(2, 1, NEXT))
    changed = POLICY.model_copy(update={"monthly_microusd": 200})
    with pytest.raises(StateConflict, match="pinned"):
        await budget(table, day=NEXT, policy=changed).reserve(changed, call(4, 1, NEXT))


async def test_successful_settlement_lost_response_and_stale_ist_day():
    table = OwnerAtomicTable()
    a = budget(table)
    assert await a.reserve(POLICY, call(1))
    table.lose_reply = True
    with pytest.raises(TimeoutError):
        await a.settle(POLICY.policy_id, call(1).call_id, 10)
    assert (await a.settle(POLICY.policy_id, call(1).call_id, 10)).actual_microusd == 10
    with pytest.raises(StateConflict):
        await budget(table, day=NEXT).reserve(POLICY, call(2))
    assert await budget(table, day=NEXT).reserve(POLICY, call(2, day=NEXT))


async def test_retry_safe_requires_confirmed_unlocked_global_state():
    table = OwnerAtomicTable()
    a = budget(table)
    assert not await a.retry_safe(POLICY.policy_id)
    assert await a.reserve(POLICY, call(1, 20))
    assert not await a.retry_safe(POLICY.policy_id)
    await a.mark_unknown(POLICY.policy_id, call(1, 20).call_id)
    assert not await budget(table, day=NEXT).retry_safe(POLICY.policy_id)
    await a.reconcile(POLICY.policy_id, call(1, 20).call_id, 10, proof_sha256=PROOF)
    assert await a.retry_safe(POLICY.policy_id)
    assert await a.reserve(POLICY, call(2, 90))
    await a.confirm_ceiling(POLICY.policy_id, call(2, 90).call_id)
    assert not await a.retry_safe(POLICY.policy_id)  # daily ceiling exhausted
    b = budget(table, day=NEXT)
    assert await b.retry_safe(POLICY.policy_id)
    assert await b.reserve(POLICY, call(3, 10, NEXT))
    await b.settle_overrun(POLICY.policy_id, call(3, 10, NEXT).call_id, 9)
    assert not await b.retry_safe(POLICY.policy_id)


async def test_owner_partition_cannot_be_rotated_with_new_policy_id_even_across_months():
    table = OwnerAtomicTable()
    first = budget(table)
    assert await first.reserve(POLICY, call(1, 20))
    await first.mark_unknown(POLICY.policy_id, call(1, 20).call_id)
    policy_b = POLICY.model_copy(update={"policy_id": "tao-owner-new"})
    second = budget(table, day=NEXT, policy=policy_b)
    second_call = call(2, 20, NEXT).model_copy(update={"policy_id": policy_b.policy_id})
    with pytest.raises(StateConflict, match="pinned"):
        await second.reserve(policy_b, second_call)
    with pytest.raises(StateConflict, match="pinned"):
        await second.retry_safe(policy_b.policy_id)
    # Even after reconciliation, policy rotation is intentionally not exposed.
    await first.reconcile(POLICY.policy_id, call(1, 20).call_id, 10, proof_sha256=PROOF)
    with pytest.raises(StateConflict, match="pinned"):
        await second.reserve(policy_b, second_call)
    assert await first.exposure(POLICY.policy_id, DAY) == (10, 10)


async def test_distinct_owners_have_isolated_partitions():
    table = OwnerAtomicTable()
    first = budget(table)
    independent = OwnerIdentity(tenant_id=OWNER.tenant_id, object_id=UUID(int=7))
    second = budget(table, owner=independent)
    assert await first.reserve(POLICY, call(1))
    assert await second.reserve(POLICY, call(1))
    await first.mark_unknown(POLICY.policy_id, call(1).call_id)
    await second.settle(POLICY.policy_id, call(1).call_id, 10)
    assert not await first.retry_safe(POLICY.policy_id)
    assert await second.retry_safe(POLICY.policy_id)
    assert await first.exposure(POLICY.policy_id, DAY) == (60, 60)
    assert await second.exposure(POLICY.policy_id, DAY) == (10, 10)
