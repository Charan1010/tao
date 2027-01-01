"""Distributed Azure Table budget reference. No clients or live calls are created here.

One policy/month partition contains counter row and immutable-ID call rows. Every charge
change and counter adjustment commits in one conditional transaction (no lost exposure).
"""

from __future__ import annotations

from datetime import date

from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from azure.data.tables import UpdateMode
from azure.data.tables.aio import TableClient
from pydantic import Field, model_validator

from backend.storage.workflow_state import StateConflict, StateNotFound, VersionConflict
from backend.workflows.daily import FrozenModel
from backend.workflows.daily_budget import BudgetExceeded, BudgetPolicy, ChargeReservation


class MonthCounters(FrozenModel):
    policy: BudgetPolicy
    month: str = Field(pattern=r"^\d{4}-\d{2}$")
    days: dict[date, int] = Field(default_factory=dict, max_length=31)
    total: int = Field(default=0, ge=0)
    locked: bool = False

    @model_validator(mode="after")
    def consistent(self) -> MonthCounters:
        if (
            any(
                key.strftime("%Y-%m") != self.month or value < 0 for key, value in self.days.items()
            )
            or sum(self.days.values()) != self.total
        ):
            raise ValueError("Monthly budget counters inconsistent")
        return self


class AzureDailyBudget:
    """Production-shaped transaction adapter; reviewed rates and provider wiring are separate.

    Caller injects TableClient for a separately provisioned dedicated budget table.
    This offline reference uses an explicit dry-run prefix, never shared with live spending.
    Call IDs must begin with their original IST date plus '.' so cross-day/month recovery uses
    the same partition. The same deterministic ID may never authorize another provider call.
    """

    def __init__(self, table: TableClient) -> None:
        self._table = table

    @staticmethod
    def _pk(policy_id: str, day: date) -> str:
        return f"dry-budget:{policy_id}:{day.strftime('%Y-%m')}"

    @staticmethod
    def _day(call_id: str) -> date:
        try:
            prefix, suffix = call_id.split(".", 1)
            value = date.fromisoformat(prefix)
            if prefix != value.isoformat() or not suffix:
                raise ValueError
            return value
        except ValueError as exc:
            raise ValueError("Budget call ID must start with YYYY-MM-DD.") from exc

    @staticmethod
    def _tag(row) -> str:
        tag = row.metadata.get("etag")
        if not isinstance(tag, str) or not tag:
            raise StateConflict("Budget row missing ETag")
        return tag

    @staticmethod
    def _row(pk: str, rk: str, model: FrozenModel) -> dict:
        return {"PartitionKey": pk, "RowKey": rk, "Payload": model.model_dump_json()}

    @staticmethod
    def _cas(row) -> dict:
        return {
            "mode": UpdateMode.REPLACE,
            "etag": AzureDailyBudget._tag(row),
            "match_condition": MatchConditions.IfNotModified,
        }

    async def _read(self, pk: str, rk: str):
        try:
            row = await self._table.get_entity(pk, rk)
            if row["PartitionKey"] != pk or row["RowKey"] != rk:
                raise StateConflict("Budget row identity mismatch")
            self._tag(row)
            return row
        except ResourceNotFoundError:
            return None

    async def _month(self, policy: BudgetPolicy, day: date):
        pk = self._pk(policy.policy_id, day)
        current = await self._read(pk, "counters")
        if current is None:
            counters = MonthCounters(policy=policy, month=day.strftime("%Y-%m"))
            try:
                await self._table.create_entity(self._row(pk, "counters", counters))
            except ResourceExistsError:
                pass
            current = await self._read(pk, "counters")
        if current is None:
            raise StateConflict("Budget counter creation not confirmed")
        counters = MonthCounters.model_validate_json(current["Payload"])
        if counters.policy != policy or counters.month != day.strftime("%Y-%m"):
            raise StateConflict("Budget policy cannot change within an active month")
        return current, counters

    @staticmethod
    def _adjust(counters: MonthCounters, day: date, delta: int, *, lock=False) -> MonthCounters:
        days = {**counters.days, day: counters.days.get(day, 0) + delta}
        return MonthCounters(
            policy=counters.policy,
            month=counters.month,
            days=days,
            total=counters.total + delta,
            locked=counters.locked or lock,
        )

    @staticmethod
    def _load_call(row, policy_id: str, call_id: str, day: date) -> ChargeReservation:
        call = ChargeReservation.model_validate_json(row["Payload"])
        if (call.policy_id, call.call_id, call.local_day) != (policy_id, call_id, day):
            raise StateConflict("Budget call identity mismatch")
        return call

    async def reserve(self, policy: BudgetPolicy, call: ChargeReservation) -> bool:
        policy = BudgetPolicy.model_validate(policy.model_dump())
        call = ChargeReservation.model_validate(call.model_dump())
        day = self._day(call.call_id)
        if (
            day != call.local_day
            or call.policy_id != policy.policy_id
            or call.state != "reserved"
            or call.actual_microusd is not None
        ):
            raise StateConflict("Invalid aggregate spend reservation")
        pk = self._pk(policy.policy_id, day)
        rk = "call." + call.call_id
        for _ in range(5):
            current, counters = await self._month(policy, day)
            prior_row = await self._read(pk, rk)
            if prior_row is not None:
                prior = self._load_call(prior_row, policy.policy_id, call.call_id, day)
                if prior.model_copy(update={"state": "reserved", "actual_microusd": None}) != call:
                    raise StateConflict("Spend reservation key reused with different request")
                return False
            if (
                counters.locked
                or counters.days.get(day, 0) + call.exposure > policy.daily_microusd
                or counters.total + call.exposure > policy.monthly_microusd
            ):
                raise BudgetExceeded("Aggregate spending ceiling or underestimate lock reached")
            updated = self._adjust(counters, day, call.exposure)
            try:
                await self._table.submit_transaction(
                    [
                        ("update", self._row(pk, "counters", updated), self._cas(current)),
                        ("create", self._row(pk, rk, call)),
                    ]
                )
            except HttpResponseError as exc:
                if exc.status_code in (409, 412):
                    continue
                # Unknown outcome is not success; do not grant a caller permission.
                raise
            return True
        raise VersionConflict("Budget reservation contention")

    async def _finish(self, policy_id: str, call_id: str, actual: int | None) -> ChargeReservation:
        if actual is not None and (
            not isinstance(actual, int) or isinstance(actual, bool) or actual < 0
        ):
            raise ValueError("Actual cost must be a nonnegative integer")
        day = self._day(call_id)
        pk, rk = self._pk(policy_id, day), "call." + call_id
        for _ in range(5):
            counter_row = await self._read(pk, "counters")
            call_row = await self._read(pk, rk)
            if counter_row is None or call_row is None:
                raise StateNotFound("Missing budget reservation")
            counters = MonthCounters.model_validate_json(counter_row["Payload"])
            if counters.policy.policy_id != policy_id or counters.month != day.strftime("%Y-%m"):
                raise StateConflict("Budget counter identity mismatch")
            prior = self._load_call(call_row, policy_id, call_id, day)
            if prior.state == "settled":
                if prior.actual_microusd != actual:
                    raise StateConflict("Cannot rewrite settled cost")
                return prior
            result = ChargeReservation.model_validate(
                {
                    **prior.model_dump(),
                    "state": "unknown" if actual is None else "settled",
                    "actual_microusd": actual,
                }
            )
            updated = self._adjust(
                counters,
                day,
                result.exposure - prior.exposure,
                lock=actual is not None and actual > prior.reserved_microusd,
            )
            try:
                await self._table.submit_transaction(
                    [
                        ("update", self._row(pk, "counters", updated), self._cas(counter_row)),
                        ("update", self._row(pk, rk, result), self._cas(call_row)),
                    ]
                )
            except HttpResponseError as exc:
                if exc.status_code in (409, 412):
                    continue
                raise
            return result
        raise VersionConflict("Budget settlement contention")

    async def settle(self, policy_id: str, call_id: str, actual_microusd: int) -> ChargeReservation:
        return await self._finish(policy_id, call_id, actual_microusd)

    async def mark_unknown(self, policy_id: str, call_id: str) -> ChargeReservation:
        return await self._finish(policy_id, call_id, None)

    async def exposure(self, policy_id: str, day: date) -> tuple[int, int]:
        row = await self._read(self._pk(policy_id, day), "counters")
        if row is None:
            return 0, 0
        counters = MonthCounters.model_validate_json(row["Payload"])
        if counters.policy.policy_id != policy_id or counters.month != day.strftime("%Y-%m"):
            raise StateConflict("Budget counter identity mismatch")
        return counters.days.get(day, 0), counters.total
