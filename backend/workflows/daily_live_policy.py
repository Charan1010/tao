"""Separate owner-controlled live authority contract, never public input.

No constructed policy grants provider access by itself. Scheduled process must configure
an independent durable reservation authority and exact trusted provider adapters.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal, Protocol

from pydantic import Field

from backend.storage.interface import json_bytes, sha256_hex
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import (
    AutonomousLiveBinding,
    EpisodeInput,
    EpisodeState,
    OwnerIdentity,
    Sha256,
)
from backend.workflows.daily import FrozenModel, local_day
from backend.workflows.daily_budget import BudgetPolicy


class LivePolicy(FrozenModel):
    owner: OwnerIdentity
    budget: BudgetPolicy
    instagram_account_id: str = Field(pattern=r"^\d{1,40}$")
    target_seconds: int = Field(ge=15, le=75)
    max_images: int = Field(ge=1, le=10)
    preview_scale: Literal[0.5, 1.0] = 0.5
    visual_style: Literal[0, 1, 2, 3] = 2
    enabled: bool = False
    # Publication needs an independent exact-output authorization.
    allow_generation: bool = False
    provider_policy_sha256: Sha256 | None = None

    @property
    def sha256(self) -> str:
        return sha256_hex(json_bytes(self.model_dump(mode="json")))

    def binding(self, day: date, attempt: int) -> AutonomousLiveBinding:
        return AutonomousLiveBinding(
            policy_id=self.budget.policy_id,
            local_day=day,
            attempt=attempt,
            policy_sha256=self.sha256,
        )


class RuntimeAuthority(Protocol):
    """Privileged scheduler's independent durable policy authority."""

    async def verify(self, policy: LivePolicy, binding: AutonomousLiveBinding) -> None: ...


class LiveExecutionAuthority:
    def __init__(self, policy: LivePolicy, authority: RuntimeAuthority):
        self.policy = LivePolicy.model_validate(policy.model_dump())
        self.authority = authority

    async def verify(
        self, owner: OwnerIdentity, inputs: EpisodeInput, binding: AutonomousLiveBinding
    ) -> None:
        policy = self.policy
        if (
            not policy.enabled
            or not policy.allow_generation
            or owner != policy.owner
            or binding != policy.binding(local_day(datetime.now(UTC)), binding.attempt)
            or inputs.mode != "live"
            or not inputs.draft_paid_authorized
            or inputs.target_seconds != policy.target_seconds
            or inputs.max_images != policy.max_images
            or inputs.preview_scale != policy.preview_scale
            or inputs.visual_style != policy.visual_style
        ):
            raise StateConflict("Scheduled live policy is not authorized for this owner/date/input")
        await self.authority.verify(policy, binding)

    async def verify_episode(self, state: EpisodeState) -> None:
        if state.autonomous_live is None:
            raise StateConflict("No scheduled live binding")
        await self.verify(state.owner, state.input, state.autonomous_live)
