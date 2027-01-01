from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest

from backend import job
from backend.core.config import Settings
from backend.core.models import EpisodeStatus, JobMode
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore, StateConflict
from backend.workflows.contracts import EpisodeInput, OwnerIdentity
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.daily_approval import JudgeAssessment, review_dry_run
from tests.test_draft_workflow import QUESTIONS, make_runtime


class Judge:
    offline_only = True

    version = "offline-independent-test-double-v1"

    def __init__(self, *, mutate=None):
        self.mutate = mutate or {}
        self.requests = []

    async def assess(self, request):
        self.requests.append(request)
        return JudgeAssessment(
            script_sha256=request.script_sha256,
            context_sha256=request.context_sha256,
            source_alignment=5,
            hook_and_payoff=4,
            accessible_narrative=4,
            relevance=5,
            evidence_ids=tuple(
                e["evidence_id"]
                for e in request.context["evidence_candidates"]
                if e["verification_status"] == "verified_quote"
            ),
            blocking_issues=(),
            rationale="Offline scripted test verdict, not a real evaluation.",
        ).model_copy(update=self.mutate)


async def create_draft(tmp_path, monkeypatch, *, insufficient=False):
    settings = Settings(_env_file=None, studio_data_dir=tmp_path)
    monkeypatch.setattr(job, "get_settings", lambda: settings)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    owner = OwnerIdentity(tenant_id=uuid4(), object_id=uuid4())
    reservation = await c.create_episode(
        owner,
        EpisodeInput(question=QUESTIONS["yoga"], target_seconds=75),
        idempotency_key=uuid4().hex,
    )
    state = reservation.state
    await job.job_main(
        job.RunArgs(str(state.episode_id), JobMode.DRAFT, 1, str(state.active_run_id)),
        runtime=make_runtime("yoga", insufficient=insufficient),
    )
    return c, owner, await c.read_owned(state.episode_id, owner)


async def test_machine_review_exact_proof_does_not_approve_or_dispatch(tmp_path, monkeypatch):
    c, owner, state = await create_draft(tmp_path, monkeypatch)
    judge = Judge()
    proof, pointer = await review_dry_run(
        c,
        owner,
        state.episode_id,
        policy_id="tao-test",
        day=date(2027, 1, 1),
        judge=judge,
    )
    assert proof.dry_run
    assert proof.result == "passed_offline_review"
    assert proof.script_sha256 == state.candidate_script.sha256
    assert await c.artifacts.exists(pointer.key)
    assert len(judge.requests) == 1
    saved = await c.read_owned(state.episode_id, owner)
    assert saved.status == EpisodeStatus.AWAITING_APPROVAL
    assert saved.approval is None
    assert len(saved.runs) == 1


@pytest.mark.parametrize(
    "mutation",
    [
        {"script_sha256": "a" * 64},
        {"evidence_ids": ("E99",)},
        {"source_alignment": 3},
        {"blocking_issues": ("unresolved quote",)},
    ],
)
async def test_machine_review_rejects_wrong_hash_unsupported_or_low_quality(
    tmp_path, monkeypatch, mutation
):
    c, owner, state = await create_draft(tmp_path, monkeypatch)
    with pytest.raises(StateConflict):
        await review_dry_run(
            c,
            owner,
            state.episode_id,
            policy_id="tao-test",
            day=date(2027, 1, 1),
            judge=Judge(mutate=mutation),
        )
    assert (await c.read_owned(state.episode_id, owner)).approval is None


async def test_partial_research_refuses_before_independent_judge(tmp_path, monkeypatch):
    c, owner, state = await create_draft(tmp_path, monkeypatch, insufficient=True)
    judge = Judge()
    with pytest.raises(StateConflict):
        await review_dry_run(
            c,
            owner,
            state.episode_id,
            policy_id="tao-test",
            day=date(2027, 1, 1),
            judge=judge,
        )
    assert not judge.requests


async def test_unmarked_judge_refused_without_assessment(tmp_path, monkeypatch):
    c, owner, state = await create_draft(tmp_path, monkeypatch)
    judge = Judge()
    judge.offline_only = False
    with pytest.raises(StateConflict, match="Actual independent judge"):
        await review_dry_run(
            c, owner, state.episode_id, policy_id="tao-test", day=date(2027, 1, 1), judge=judge
        )
    assert not judge.requests
