"""Local transactional spend reservation prototype, with unknown outcomes kept charged."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

from backend.storage.workflow_state import StateConflict, StateNotFound
from backend.workflows.daily_budget import BudgetExceeded, BudgetPolicy, ChargeReservation


class LocalDailyBudget:
    """No cloud charges occur here. A future distributed adapter must preserve these invariants."""

    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "daily-budget-dry-run.sqlite3"
        with closing(self._db()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS budgets(
                policy TEXT, month TEXT, payload TEXT, PRIMARY KEY(policy,month))""")
            db.execute("""CREATE TABLE IF NOT EXISTS calls(
                policy TEXT, call_id TEXT, day TEXT, month TEXT, exposure INTEGER,
                actual INTEGER, state TEXT, payload TEXT, PRIMARY KEY(policy,call_id))""")

    def _db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    def _reserve(self, policy: BudgetPolicy, call: ChargeReservation) -> bool:
        policy = BudgetPolicy.model_validate(policy.model_dump())
        call = ChargeReservation.model_validate(call.model_dump())
        if (
            call.policy_id != policy.policy_id
            or call.state != "reserved"
            or call.actual_microusd is not None
        ):
            raise StateConflict("Invalid spend reservation")
        month = call.local_day.strftime("%Y-%m")
        day = call.local_day.isoformat()
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT payload FROM calls WHERE policy=? AND call_id=?",
                (policy.policy_id, call.call_id),
            ).fetchone()
            if old:
                prior = ChargeReservation.model_validate_json(old["payload"])
                if prior.model_copy(update={"state": "reserved", "actual_microusd": None}) != call:
                    raise StateConflict("Spend reservation key reused with different request")
                # False means already reserved; never permission to repeat a provider call.
                return False
            existing = db.execute(
                "SELECT payload FROM budgets WHERE policy=? AND month=?", (policy.policy_id, month)
            ).fetchone()
            if existing and BudgetPolicy.model_validate_json(existing["payload"]) != policy:
                raise StateConflict("Cannot change a budget policy during its active month")
            daily = db.execute(
                "SELECT COALESCE(SUM(exposure),0) FROM calls WHERE policy=? AND day=?",
                (policy.policy_id, day),
            ).fetchone()[0]
            monthly = db.execute(
                "SELECT COALESCE(SUM(exposure),0) FROM calls WHERE policy=? AND month=?",
                (policy.policy_id, month),
            ).fetchone()[0]
            if (
                daily + call.exposure > policy.daily_microusd
                or monthly + call.exposure > policy.monthly_microusd
            ):
                raise BudgetExceeded("Daily or monthly reservation ceiling reached")
            # Any price underestimate locks new reservations until explicitly reconciled.
            underestimated = db.execute(
                "SELECT payload FROM calls WHERE policy=? AND month=? AND state='settled'",
                (policy.policy_id, month),
            ).fetchall()
            if any(
                (r := ChargeReservation.model_validate_json(row["payload"])).actual_microusd
                > r.reserved_microusd
                for row in underestimated
            ):
                raise BudgetExceeded("Actual cost exceeded reserved amount; new calls blocked")
            db.execute(
                "INSERT OR IGNORE INTO budgets VALUES (?,?,?)",
                (policy.policy_id, month, policy.model_dump_json()),
            )
            db.execute(
                "INSERT INTO calls VALUES (?,?,?,?,?,?,?,?)",
                (
                    policy.policy_id,
                    call.call_id,
                    day,
                    month,
                    call.exposure,
                    None,
                    call.state,
                    call.model_dump_json(),
                ),
            )
            return True

    async def reserve(self, policy: BudgetPolicy, call: ChargeReservation) -> bool:
        return await asyncio.to_thread(self._reserve, policy, call)

    def _finish(self, policy_id: str, call_id: str, actual: int | None) -> ChargeReservation:
        if actual is not None and (
            not isinstance(actual, int) or isinstance(actual, bool) or actual < 0
        ):
            raise ValueError("Actual cost must be a nonnegative integer in micro-USD")
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT payload FROM calls WHERE policy=? AND call_id=?", (policy_id, call_id)
            ).fetchone()
            if not row:
                raise StateNotFound("No spend reservation")
            prior = ChargeReservation.model_validate_json(row["payload"])
            if prior.state == "settled":
                if actual != prior.actual_microusd:
                    raise StateConflict("Settled cost cannot be rewritten")
                return prior
            result = prior.model_copy(
                update={
                    "state": "unknown" if actual is None else "settled",
                    "actual_microusd": actual,
                }
            )
            result = ChargeReservation.model_validate(result.model_dump())
            db.execute(
                "UPDATE calls SET exposure=?,actual=?,state=?,payload=? "
                "WHERE policy=? AND call_id=?",
                (
                    result.exposure,
                    actual,
                    result.state,
                    result.model_dump_json(),
                    policy_id,
                    call_id,
                ),
            )
            return result

    async def settle(self, policy_id: str, call_id: str, actual_microusd: int) -> ChargeReservation:
        # Caller must supply reconciled provider meter data. Never settle a timeout to zero.
        return await asyncio.to_thread(self._finish, policy_id, call_id, actual_microusd)

    async def mark_unknown(self, policy_id: str, call_id: str) -> ChargeReservation:
        return await asyncio.to_thread(self._finish, policy_id, call_id, None)

    async def exposure(self, policy_id: str, day: date) -> tuple[int, int]:
        return await asyncio.to_thread(self._exposure, policy_id, day)

    def _exposure(self, policy_id: str, day: date) -> tuple[int, int]:
        with closing(self._db()) as db:
            a = db.execute(
                "SELECT COALESCE(SUM(exposure),0) FROM calls WHERE policy=? AND day=?",
                (policy_id, day.isoformat()),
            ).fetchone()[0]
            b = db.execute(
                "SELECT COALESCE(SUM(exposure),0) FROM calls WHERE policy=? AND month=?",
                (policy_id, day.strftime("%Y-%m")),
            ).fetchone()[0]
            return int(a), int(b)
