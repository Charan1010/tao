"""Pure budget reservation contract (micro-USD), intentionally not wired to live providers."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field, model_validator

from backend.workflows.daily import FrozenModel


class BudgetPolicy(FrozenModel):
    # Both limits are explicit per owner-controlled policy; changing limits mid-month is rejected.
    policy_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    version: str = Field(min_length=1, max_length=100)
    daily_microusd: int = Field(gt=0, le=1_000_000_000)
    monthly_microusd: int = Field(gt=0, le=10_000_000_000)


class ChargeReservation(FrozenModel):
    policy_id: str
    local_day: date
    call_id: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,128}$")
    action: Literal["topic", "llm", "judge", "image", "speech", "render"]
    reserved_microusd: int = Field(gt=0, le=1_000_000_000)
    state: Literal["reserved", "settled", "unknown"] = "reserved"
    actual_microusd: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _consistent(self) -> ChargeReservation:
        if (self.state == "settled") != (self.actual_microusd is not None):
            raise ValueError("Only settled reservations have actual costs")
        return self

    @property
    def exposure(self) -> int:
        return self.actual_microusd if self.state == "settled" else self.reserved_microusd


class BudgetExceeded(RuntimeError):
    pass
