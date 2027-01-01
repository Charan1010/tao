from __future__ import annotations

import asyncio
from datetime import date

import pytest

from backend.storage.daily_budget import LocalDailyBudget
from backend.storage.workflow_state import StateConflict
from backend.workflows.daily_budget import BudgetExceeded, BudgetPolicy, ChargeReservation

DAY = date(2027, 1, 1)
POLICY = BudgetPolicy(
    policy_id="tao-test", version="rates-1", daily_microusd=100, monthly_microusd=150
)


def call(i, amount=60, day=DAY):
    return ChargeReservation(
        policy_id=POLICY.policy_id,
        local_day=day,
        action="llm",
        call_id=f"call-{i}",
        reserved_microusd=amount,
    )


async def test_atomic_concurrent_ceiling_and_no_repeated_call(tmp_path):
    a, b = LocalDailyBudget(tmp_path), LocalDailyBudget(tmp_path)
    attempts = await asyncio.gather(
        a.reserve(POLICY, call(1)), b.reserve(POLICY, call(2)), return_exceptions=True
    )
    assert attempts.count(True) == 1
    assert sum(isinstance(row, BudgetExceeded) for row in attempts) == 1
    chosen = 1 if attempts[0] is True else 2
    assert not await a.reserve(POLICY, call(chosen))
    with pytest.raises(StateConflict):
        await a.reserve(POLICY, call(chosen, 61))
    assert await a.exposure(POLICY.policy_id, DAY) == (60, 60)


async def test_unknown_remains_reserved_and_actual_settlement_releases_capacity(tmp_path):
    ledger = LocalDailyBudget(tmp_path)
    assert await ledger.reserve(POLICY, call(1))
    assert (await ledger.mark_unknown(POLICY.policy_id, "call-1")).exposure == 60
    with pytest.raises(BudgetExceeded):
        await ledger.reserve(POLICY, call(2))
    assert (await ledger.settle(POLICY.policy_id, "call-1", 30)).exposure == 30
    assert await ledger.reserve(POLICY, call(2))
    assert await ledger.exposure(POLICY.policy_id, DAY) == (90, 90)
    with pytest.raises(StateConflict):
        await ledger.settle(POLICY.policy_id, "call-1", 0)


async def test_monthly_ceiling_and_policy_immutable(tmp_path):
    ledger = LocalDailyBudget(tmp_path)
    await ledger.reserve(POLICY, call(1, 90))
    tomorrow = date(2027, 1, 2)
    with pytest.raises(BudgetExceeded):
        await ledger.reserve(POLICY, call(2, 61, tomorrow))
    changed = POLICY.model_copy(update={"monthly_microusd": 200})
    with pytest.raises(StateConflict):
        await ledger.reserve(changed, call(3, 50, tomorrow))
    assert await ledger.reserve(POLICY, call(4, 60, tomorrow))
    assert await ledger.exposure(POLICY.policy_id, tomorrow) == (60, 150)


async def test_underestimated_actual_preserved_and_further_calls_blocked(tmp_path):
    ledger = LocalDailyBudget(tmp_path)
    await ledger.reserve(POLICY, call(1, 20))
    await ledger.settle(POLICY.policy_id, "call-1", 25)
    assert await ledger.exposure(POLICY.policy_id, DAY) == (25, 25)
    with pytest.raises(BudgetExceeded):
        await ledger.reserve(POLICY, call(2, 1))
