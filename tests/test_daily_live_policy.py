from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from backend.core.config import Settings, StudioMode
from backend.core.models import EpisodeStatus, JobMode
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore, StateConflict
from backend.workflows.contracts import EpisodeInput, OwnerIdentity
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.daily import local_day
from backend.workflows.daily_budget import BudgetPolicy
from backend.workflows.daily_live_policy import LiveExecutionAuthority, LivePolicy
from backend.workflows.draft import run_draft
from tests.test_daily_approval import Judge
from tests.test_draft_workflow import QUESTIONS, make_runtime


class TestAuthority:
    __test__ = False

    def __init__(self):
        self.allow = True

    async def verify(self, policy, binding):
        if not self.allow:
            raise StateConflict("Revoked test authority")


class LiveJudgeFixture(Judge):
    offline_only = False
    live_authorized = True
    version = "simulated-live-review-unit-test"


def setup(tmp_path):
    owner = OwnerIdentity(tenant_id=uuid4(), object_id=uuid4())
    guard = TestAuthority()
    policy = LivePolicy(
        owner=owner,
        budget=BudgetPolicy(
            policy_id="test", version="test-1", daily_microusd=10, monthly_microusd=20
        ),
        instagram_account_id="123",
        target_seconds=75,
        max_images=10,
        enabled=True,
        allow_generation=True,
    )
    c = WorkflowCoordinator(
        LocalStateStore(tmp_path),
        LocalArtifactStore(tmp_path),
        live_authority=LiveExecutionAuthority(policy, guard),
    )
    inputs = EpisodeInput(
        question=QUESTIONS["yoga"],
        mode="live",
        draft_paid_authorized=True,
        target_seconds=75,
        max_images=10,
    )
    return c, owner, policy, inputs, guard


async def test_private_live_binding_and_approval_proof(tmp_path):
    c, owner, policy, inputs, guard = setup(tmp_path)
    binding = policy.binding(local_day(datetime.now(UTC)), 1)
    saved = await c.reserve_autonomous_live(owner, inputs, binding)
    again = await c.reserve_autonomous_live(owner, inputs, binding)
    assert not again.should_start and saved.state == again.state
    state = saved.state
    with pytest.raises(StateConflict, match="authority"):
        await WorkflowCoordinator(c.state, c.artifacts).claim(
            state.episode_id, 1, state.active_run_id, JobMode.DRAFT, uuid4()
        )
    settings = Settings(_env_file=None, studio_data_dir=tmp_path, studio_mode=StudioMode.LIVE)
    # Synthetic developer fixture: the actual coordinator path is exercised without real transport.
    draft = await run_draft(
        c,
        episode_id=state.episode_id,
        revision=1,
        run_id=state.active_run_id,
        settings=settings,
        runtime=replace(make_runtime("yoga"), mode=StudioMode.LIVE),
    )
    assert draft.status == EpisodeStatus.AWAITING_APPROVAL
    with pytest.raises(StateConflict, match="separate machine"):
        await c.approve(
            draft.episode_id, owner, 1, draft.candidate_script.sha256, authorize_paid_calls=True
        )
    with pytest.raises(StateConflict, match="reviewer"):
        await c.approve_autonomous_live(draft.episode_id, owner, Judge())
    approved = await c.approve_autonomous_live(draft.episode_id, owner, LiveJudgeFixture())
    assert approved.approval.source == "machine_live" and approved.approval.authorize_paid_calls
    assert approved.approval.review_proof
    guard.allow = False
    with pytest.raises(StateConflict, match="Revoked"):
        await c.claim(approved.episode_id, 1, approved.active_run_id, JobMode.PRODUCE, uuid4())
    guard.allow = True
    assert (
        await c.claim(approved.episode_id, 1, approved.active_run_id, JobMode.PRODUCE, uuid4())
    ).status == EpisodeStatus.PRODUCING


async def test_live_authority_checks_owner_policy_day_and_disabled(tmp_path):
    c, owner, policy, inputs, _ = setup(tmp_path)
    day = local_day(datetime.now(UTC))
    for binding in (
        policy.binding(day - timedelta(days=1), 1),
        policy.binding(day, 1).model_copy(update={"policy_sha256": "a" * 64}),
    ):
        with pytest.raises(StateConflict):
            await c.reserve_autonomous_live(owner, inputs, binding)
    with pytest.raises(StateConflict):
        await c.reserve_autonomous_live(
            OwnerIdentity(tenant_id=uuid4(), object_id=uuid4()), inputs, policy.binding(day, 1)
        )
    c.live_authority = None
    with pytest.raises(StateConflict):
        await c.reserve_autonomous_live(owner, inputs, policy.binding(day, 1))
