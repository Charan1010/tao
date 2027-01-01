"""Offline SDK-shaped atomic transaction fake; no Azure credentials or networking."""

from __future__ import annotations

import asyncio
from datetime import date

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from azure.data.tables import UpdateMode

from backend.storage.daily_budget_azure import AzureDailyBudget
from backend.storage.workflow_state import StateConflict
from backend.workflows.daily_budget import BudgetExceeded, BudgetPolicy, ChargeReservation

DAY = date(2027, 1, 1)
POLICY = BudgetPolicy(
    policy_id="tao-test", version="rates-1", daily_microusd=100, monthly_microusd=150
)


class Entity(dict):
    def __init__(self, row, tag):
        super().__init__(row)
        self.metadata = {"etag": tag}


class AtomicTable:
    def __init__(self):
        self.rows = {}
        self.version = 0
        self.lose_reply = False
        self.reject_once = False

    def entity(self, row):
        self.version += 1
        return Entity(row, f"etag-{self.version}")

    async def create_entity(self, row):
        key = row["PartitionKey"], row["RowKey"]
        if key in self.rows:
            raise ResourceExistsError()
        self.rows[key] = self.entity(row)

    async def get_entity(self, pk, rk):
        try:
            row = self.rows[(pk, rk)]
            # Yield to expose counter/settlement contention.
            copy = Entity(row, row.metadata["etag"])
            await asyncio.sleep(0)
            return copy
        except KeyError:
            raise ResourceNotFoundError() from None

    @staticmethod
    def conflict(status):
        error = HttpResponseError()
        error.status_code = status
        return error

    async def submit_transaction(self, operations):
        assert len(operations) == 2
        assert len({row[1]["PartitionKey"] for row in operations}) == 1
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


async def test_competing_distributed_reservations_and_lost_reply():
    client = AtomicTable()
    a, b = AzureDailyBudget(client), AzureDailyBudget(client)
    results = await asyncio.gather(
        a.reserve(POLICY, call(1)), b.reserve(POLICY, call(2)), return_exceptions=True
    )
    assert results.count(True) == 1
    assert sum(isinstance(x, BudgetExceeded) for x in results) == 1
    assert await a.exposure(POLICY.policy_id, DAY) == (60, 60)
    client.reject_once = True
    client.lose_reply = True
    with pytest.raises(TimeoutError):
        await a.reserve(POLICY, call(3, 40))
    # The transaction actually committed. Unknown reply grants no permission to bill.
    assert not await b.reserve(POLICY, call(3, 40))
    assert await b.exposure(POLICY.policy_id, DAY) == (100, 100)


async def test_unknown_settlement_monthly_and_underestimate_lock():
    a = AzureDailyBudget(AtomicTable())
    assert await a.reserve(POLICY, call(1))
    assert (await a.mark_unknown(POLICY.policy_id, call(1).call_id)).exposure == 60
    assert (await a.settle(POLICY.policy_id, call(1).call_id, 30)).exposure == 30
    with pytest.raises(StateConflict):
        await a.settle(POLICY.policy_id, call(1).call_id, 0)
    tomorrow = date(2027, 1, 2)
    assert await a.reserve(POLICY, call(2, 100, tomorrow))
    with pytest.raises(BudgetExceeded):
        await a.reserve(POLICY, call(3, 21))
    assert await a.exposure(POLICY.policy_id, tomorrow) == (100, 130)
    await a.settle(POLICY.policy_id, call(2, 100, tomorrow).call_id, 101)
    assert await a.exposure(POLICY.policy_id, tomorrow) == (101, 131)
    with pytest.raises(BudgetExceeded):
        await a.reserve(POLICY, call(4, 1, date(2027, 1, 3)))


async def test_invalid_date_and_policy_change_fail_closed():
    a = AzureDailyBudget(AtomicTable())
    with pytest.raises(StateConflict):
        await a.reserve(POLICY, call(1).model_copy(update={"local_day": date(2027, 1, 2)}))
    assert await a.reserve(POLICY, call(1))
    with pytest.raises(StateConflict):
        await a.reserve(POLICY.model_copy(update={"monthly_microusd": 200}), call(2, 1))
