"""Owner-pinned, globally serialized dry-run Azure Table spend ledger.

One stable owner-hash partition contains the global owner/lock row, month counters and durable
call rows. Every reservation/settlement is a single conditional three-row transaction.
An unresolved submission blocks *every* subsequent reservation, even across months.
No Azure client construction or live authorization exists in this adapter.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from hashlib import sha256
from typing import TYPE_CHECKING

from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from azure.data.tables import UpdateMode
from azure.data.tables.aio import TableClient
from pydantic import Field, model_validator

from backend.storage.daily_budget_azure import MonthCounters
from backend.storage.workflow_state import StateConflict, StateNotFound, VersionConflict
from backend.workflows.contracts import OwnerIdentity
from backend.workflows.daily import FrozenModel, local_day
from backend.workflows.daily_budget import BudgetExceeded, BudgetPolicy, ChargeReservation

if TYPE_CHECKING:
    from backend.workflows.daily_live_policy import LiveExecutionAuthority


class OwnerCounters(FrozenModel):
    owner_key: str
    policy: BudgetPolicy
    live_policy_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    pending_call_id: str | None = None
    locked: bool = False


class OwnerCall(FrozenModel):
    charge: ChargeReservation
    # True only for a confirmed successful invocation without precise meter data.
    # Keep exposure at its entire conservative ceiling, never claim meter actual.
    confirmed_ceiling: bool = False
    forced_overrun: bool = False
    reconciliation_proof_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def check_resolution(self) -> OwnerCall:
        if self.confirmed_ceiling and self.charge.state != "unknown":
            raise ValueError("Confirmed-ceiling call must retain its reservation")
        if (
            self.reconciliation_proof_sha256 or self.forced_overrun
        ) and self.charge.state != "settled":
            raise ValueError("Only metered reconciliation has a proof")
        return self


class AzureOwnerDailyBudget:
    """An owner/policy key is immutable, even at the next month boundary.

    Only an explicit reconciliation proof can clear an unknown call; proof authenticity
    is the caller's responsibility (the adapter verifies its digest shape and pins it).
    Overrun locks future calls permanently. No administrative unlock method is provided.
    """

    def __init__(
        self,
        table: TableClient,
        *,
        owner: OwnerIdentity,
        policy: BudgetPolicy,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        live_authority: LiveExecutionAuthority | None = None,
    ) -> None:
        self._table = table
        self._owner_key = owner.key
        self._policy = BudgetPolicy.model_validate(policy.model_dump())
        self._clock = clock
        self.live = live_authority is not None
        self.live_policy_sha256 = live_authority.policy.sha256 if live_authority else None
        if self.live:
            assert live_authority is not None
            if (
                live_authority.policy.owner.key != self._owner_key
                or live_authority.policy.budget != self._policy
                or not live_authority.policy.enabled
                or not live_authority.policy.allow_generation
            ):
                raise StateConflict("Live owner budget does not match enabled policy")
        namespace = "live-owner-budget" if self.live else "dry-owner-budget"
        # Policy IDs must never define the spend boundary: a newly issued grant with
        # a different ID cannot bypass unresolved charges, locks or prior exposure.
        # No legacy migration is required: this namespace has not been deployed.
        self._partition = f"{namespace}:{sha256(self._owner_key.encode('utf-8')).hexdigest()}"

    @staticmethod
    def _day(call_id: str) -> date:
        try:
            prefix, suffix = call_id.split(".", 1)
            day = date.fromisoformat(prefix)
            if prefix != day.isoformat() or not suffix:
                raise ValueError
            return day
        except ValueError as exc:
            raise ValueError("Budget call ID must start with YYYY-MM-DD.") from exc

    def _row(self, key: str, model: FrozenModel) -> dict:
        return {"PartitionKey": self._partition, "RowKey": key, "Payload": model.model_dump_json()}

    @staticmethod
    def _tag(row) -> str:
        tag = row.metadata.get("etag")
        if not isinstance(tag, str) or not tag:
            raise StateConflict("Budget row missing ETag")
        return tag

    @classmethod
    def _cas(cls, row) -> dict:
        return {
            "mode": UpdateMode.REPLACE,
            "etag": cls._tag(row),
            "match_condition": MatchConditions.IfNotModified,
        }

    async def _read(self, key: str):
        try:
            row = await self._table.get_entity(self._partition, key)
        except ResourceNotFoundError:
            return None
        if row["PartitionKey"] != self._partition or row["RowKey"] != key:
            raise StateConflict("Owner budget row identity mismatch")
        self._tag(row)
        return row

    @staticmethod
    def _month_key(day: date) -> str:
        return "month." + day.strftime("%Y-%m")

    @staticmethod
    def _call_key(call_id: str) -> str:
        return "call." + call_id

    async def _ensure(self, key: str, value: FrozenModel):
        row = await self._read(key)
        if row is None:
            try:
                await self._table.create_entity(self._row(key, value))
            except ResourceExistsError:
                pass
            row = await self._read(key)
        if row is None:
            raise StateConflict("Owner budget row creation unconfirmed")
        return row

    def _global_decode(self, row) -> OwnerCounters:
        state = OwnerCounters.model_validate_json(row["Payload"])
        if (
            state.owner_key != self._owner_key
            or state.policy != self._policy
            or state.live_policy_sha256 != self.live_policy_sha256
        ):
            raise StateConflict("Owner or budget policy differs from pinned record")
        return state

    def _month_decode(self, row, day: date) -> MonthCounters:
        state = MonthCounters.model_validate_json(row["Payload"])
        if state.policy != self._policy or state.month != day.strftime("%Y-%m"):
            raise StateConflict("Owner budget month identity mismatch")
        return state

    def _call_decode(self, row, call_id: str, day: date) -> OwnerCall:
        record = OwnerCall.model_validate_json(row["Payload"])
        if (record.charge.policy_id, record.charge.call_id, record.charge.local_day) != (
            self._policy.policy_id,
            call_id,
            day,
        ):
            raise StateConflict("Owner budget call identity mismatch")
        return record

    def _assert_policy_id(self, policy_id: str) -> None:
        if policy_id != self._policy.policy_id:
            raise StateConflict("Owner budget policy ID differs from pinned record")

    @staticmethod
    def _adjust(counters: MonthCounters, day: date, delta: int, overrun=False) -> MonthCounters:
        return MonthCounters(
            policy=counters.policy,
            month=counters.month,
            days={**counters.days, day: counters.days.get(day, 0) + delta},
            total=counters.total + delta,
            locked=counters.locked or overrun,
        )

    async def reserve(self, policy: BudgetPolicy, call: ChargeReservation) -> bool:
        call = ChargeReservation.model_validate(call.model_dump())
        if (
            BudgetPolicy.model_validate(policy.model_dump()) != self._policy
            or call.policy_id != self._policy.policy_id
            or call.local_day != self._day(call.call_id)
            or call.local_day != local_day(self._clock())
            or call.state != "reserved"
        ):
            raise StateConflict("Invalid owner budget call reservation")
        day = call.local_day
        month_key, call_key = self._month_key(day), self._call_key(call.call_id)
        for _ in range(5):
            owner_row = await self._ensure(
                "global",
                OwnerCounters(
                    owner_key=self._owner_key,
                    policy=self._policy,
                    live_policy_sha256=self.live_policy_sha256,
                ),
            )
            glob = self._global_decode(owner_row)
            old_call = await self._read(call_key)
            if old_call is not None:
                prior = self._call_decode(old_call, call.call_id, day).charge
                if prior.model_copy(update={"state": "reserved", "actual_microusd": None}) != call:
                    raise StateConflict("Call ID reused with different reservation")
                return False
            if glob.locked or glob.pending_call_id is not None:
                raise BudgetExceeded("Owner budget locked or unresolved provider invocation")
            month_row = await self._ensure(
                month_key, MonthCounters(policy=self._policy, month=day.strftime("%Y-%m"))
            )
            month = self._month_decode(month_row, day)
            if (
                month.locked
                or month.days.get(day, 0) + call.exposure > self._policy.daily_microusd
                or month.total + call.exposure > self._policy.monthly_microusd
            ):
                raise BudgetExceeded("Owner daily or monthly ceiling reached")
            if local_day(self._clock()) != day:
                raise StateConflict("Owner budget day expired before reservation commit")
            try:
                await self._table.submit_transaction(
                    [
                        (
                            "update",
                            self._row(
                                "global", glob.model_copy(update={"pending_call_id": call.call_id})
                            ),
                            self._cas(owner_row),
                        ),
                        (
                            "update",
                            self._row(month_key, self._adjust(month, day, call.exposure)),
                            self._cas(month_row),
                        ),
                        ("create", self._row(call_key, OwnerCall(charge=call))),
                    ]
                )
            except HttpResponseError as exc:
                if exc.status_code in (409, 412):
                    continue
                raise
            return True
        raise VersionConflict("Owner budget reservation contention")

    async def _finish(
        self,
        policy_id: str,
        call_id: str,
        *,
        mode: str,
        actual: int | None = None,
        proof: str | None = None,
        force_overrun: bool = False,
    ) -> ChargeReservation:
        self._assert_policy_id(policy_id)
        if actual is not None and (type(actual) is not int or not 0 <= actual <= 10**15):
            raise ValueError("Actual cost must be a bounded nonnegative integer")
        day = self._day(call_id)
        month_key, call_key = self._month_key(day), self._call_key(call_id)
        for _ in range(5):
            owner_row, month_row, call_row = (
                await self._read("global"),
                await self._read(month_key),
                await self._read(call_key),
            )
            if owner_row is None or month_row is None or call_row is None:
                raise StateNotFound("Missing owner budget reservation")
            glob, month, prior = (
                self._global_decode(owner_row),
                self._month_decode(month_row, day),
                self._call_decode(call_row, call_id, day),
            )
            charge = prior.charge
            if charge.state == "settled":
                if (
                    mode not in ("settle", "reconcile")
                    or charge.actual_microusd != actual
                    or prior.reconciliation_proof_sha256 != proof
                    or prior.forced_overrun != force_overrun
                ):
                    raise StateConflict("Cannot rewrite settled owner budget cost")
                return charge
            if mode == "unknown" and charge.state == "unknown" and not prior.confirmed_ceiling:
                if glob.pending_call_id != call_id:
                    raise StateConflict("Unresolved call does not match global lock")
                return charge
            if mode == "ceiling" and prior.confirmed_ceiling:
                return charge
            if glob.pending_call_id != call_id:
                # Confirmed successes may be reconciled later, but not while a different call
                # is pending. That prevents unlocking a competing unresolved invocation.
                if not (
                    mode == "reconcile" and prior.confirmed_ceiling and glob.pending_call_id is None
                ):
                    raise StateConflict("Owner budget call is not the active unresolved invocation")
            if mode in ("settle", "ceiling") and charge.state != "reserved":
                raise StateConflict("Unknown cost/outcome requires explicit meter reconciliation")
            if mode == "reconcile" and proof is None:
                raise StateConflict("Meter reconciliation requires explicit proof")
            result = OwnerCall(
                charge=ChargeReservation.model_validate(
                    {
                        **charge.model_dump(),
                        "state": "unknown" if actual is None else "settled",
                        "actual_microusd": actual,
                    }
                ),
                confirmed_ceiling=mode == "ceiling",
                forced_overrun=force_overrun,
                reconciliation_proof_sha256=proof,
            )
            overrun = force_overrun or (actual is not None and actual > charge.reserved_microusd)
            updated = self._adjust(month, day, result.charge.exposure - charge.exposure, overrun)
            next_global = glob.model_copy(
                update={
                    "pending_call_id": call_id if mode == "unknown" else None,
                    "locked": glob.locked or overrun,
                }
            )
            try:
                await self._table.submit_transaction(
                    [
                        ("update", self._row("global", next_global), self._cas(owner_row)),
                        ("update", self._row(month_key, updated), self._cas(month_row)),
                        ("update", self._row(call_key, result), self._cas(call_row)),
                    ]
                )
            except HttpResponseError as exc:
                if exc.status_code in (409, 412):
                    continue
                raise
            return result.charge
        raise VersionConflict("Owner budget settlement contention")

    async def settle(self, policy_id: str, call_id: str, actual_microusd: int) -> ChargeReservation:
        if actual_microusd is None:
            raise ValueError("Actual cost required")
        return await self._finish(policy_id, call_id, mode="settle", actual=actual_microusd)

    async def settle_overrun(
        self, policy_id: str, call_id: str, actual_microusd: int
    ) -> ChargeReservation:
        """Persist a provider-envelope violation globally even if cost stayed below ceiling."""
        if actual_microusd is None:
            raise ValueError("Actual cost required")
        return await self._finish(
            policy_id, call_id, mode="settle", actual=actual_microusd, force_overrun=True
        )

    async def mark_unknown(self, policy_id: str, call_id: str) -> ChargeReservation:
        return await self._finish(policy_id, call_id, mode="unknown")

    async def confirm_ceiling(self, policy_id: str, call_id: str) -> ChargeReservation:
        """Confirmed success with no invoice meter; keep full ceiling, not an invented actual."""
        return await self._finish(policy_id, call_id, mode="ceiling")

    async def reconcile(
        self, policy_id: str, call_id: str, actual_microusd: int, *, proof_sha256: str
    ) -> ChargeReservation:
        """Owner-controlled, externally verified meter proof; no autonomous unlock/retry."""
        if actual_microusd is None or proof_sha256 is None:
            raise ValueError("Meter reconciliation requires actual cost and proof digest")
        return await self._finish(
            policy_id, call_id, mode="reconcile", actual=actual_microusd, proof=proof_sha256
        )

    async def retry_safe(self, policy_id: str) -> bool:
        """Read-only prerequisite for the driver's bounded confirmed-failure retry.

        A missing/unconfirmed global record is not evidence of safety. This method
        never grants provider access and cannot guarantee a particular new call fits
        the remaining budget; every retry call still requires a fresh reservation.
        """
        self._assert_policy_id(policy_id)
        row = await self._read("global")
        if row is None:
            return False
        state = self._global_decode(row)
        if state.locked or state.pending_call_id is not None:
            return False
        day = local_day(self._clock())
        month_row = await self._read(self._month_key(day))
        if month_row is None:
            return True
        month = self._month_decode(month_row, day)
        return (
            not month.locked
            and month.total < self._policy.monthly_microusd
            and month.days.get(day, 0) < self._policy.daily_microusd
        )

    async def exposure(self, policy_id: str, day: date) -> tuple[int, int]:
        self._assert_policy_id(policy_id)
        owner_row = await self._read("global")
        if owner_row is None:
            return 0, 0
        self._global_decode(owner_row)
        row = await self._read(self._month_key(day))
        if row is None:
            return 0, 0
        month = self._month_decode(row, day)
        return month.days.get(day, 0), month.total
