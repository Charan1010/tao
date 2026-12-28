from __future__ import annotations

import asyncio
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from backend.core.models import EpisodeStatus as S
from backend.core.models import JobMode
from backend.storage.interface import ArtifactNotFound, revision_key
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore, StateConflict, StateNotFound
from backend.workflows.contracts import (
    REQUIRED_OUTPUTS,
    STAGES,
    BlobPointer,
    EpisodeInput,
    EpisodeState,
    OwnerIdentity,
    RunPhase,
    Stage,
    StageManifest,
)
from backend.workflows.coordinator import WorkflowCoordinator


def make(root: Path) -> WorkflowCoordinator:
    return WorkflowCoordinator(LocalStateStore(root), LocalArtifactStore(root))


def owner() -> OwnerIdentity:
    return OwnerIdentity(tenant_id=uuid4(), object_id=uuid4())


async def reserve(
    c: WorkflowCoordinator, user: OwnerIdentity, question: str = "What is cosmic order?"
) -> EpisodeState:
    reservation = await c.create_episode(
        user, EpisodeInput(question=question), idempotency_key=uuid4().hex
    )
    assert reservation.should_start
    return reservation.state


async def manifest_for(c: WorkflowCoordinator, state: EpisodeState, stage: Stage) -> StageManifest:
    outputs = {}
    for role in sorted(REQUIRED_OUTPUTS[stage]):
        key = revision_key(
            str(state.episode_id), state.revision, "test-stage", stage.value, role + ".json"
        )
        ref = await c.artifacts.put_bytes(
            key,
            f"{stage.value} {role} {state.episode_id}".encode(),
            content_type={"narration_master": "audio/wav", "video": "video/mp4"}.get(
                role, "application/json"
            ),
        )
        outputs[role] = BlobPointer(
            key=ref.key, sha256=ref.sha256, size=ref.size, content_type=ref.content_type
        )
    return StageManifest(
        episode_id=state.episode_id,
        revision=state.revision,
        run_id=state.active_run_id,
        stage=stage,
        inputs=state.stage_manifests,
        outputs=outputs,
    )


async def run_draft(c: WorkflowCoordinator, state: EpisodeState) -> EpisodeState:
    claim_id = uuid4()
    state = await c.claim(
        state.episode_id, state.revision, state.active_run_id, JobMode.DRAFT, claim_id
    )
    for stage in STAGES[:4]:
        state = await c.publish_stage(await manifest_for(c, state, stage), claim_id)
    assert state.status == S.AWAITING_APPROVAL
    return state


async def test_entire_lifecycle_preserves_ids_and_approval_across_restart(tmp_path):
    c = make(tmp_path)
    user = owner()
    draft = await run_draft(c, await reserve(c, user, "What is citta-vrtti in Yoga Sutras?"))
    assert draft.candidate_script is not None
    assert draft.active_run.phase == RunPhase.SUCCEEDED
    original_run = draft.active_run_id

    # Restart application/state adapter before approval. Not a shared in-memory state.
    c = make(tmp_path)
    loaded = await c.read_owned(draft.episode_id, user)
    assert loaded == draft
    production = await c.approve(
        draft.episode_id,
        user,
        draft.revision,
        draft.candidate_script.sha256,
        authorize_paid_calls=False,
    )
    assert production.episode_id == draft.episode_id
    assert production.revision == draft.revision
    assert production.active_run_id != original_run
    assert production.approval is not None
    assert production.approval.script == draft.candidate_script
    assert production.stage_manifests == draft.stage_manifests

    c = make(tmp_path)
    claim_id = uuid4()
    state = await c.claim(
        production.episode_id,
        production.revision,
        production.active_run_id,
        JobMode.PRODUCE,
        claim_id,
    )
    for stage in STAGES[4:]:
        manifest = await manifest_for(c, state, stage)
        state = await c.publish_stage(manifest, claim_id)
    assert state.status == S.COMPLETE and state.next_stage is None
    assert len(state.stage_manifests) == len(STAGES)
    assert len(state.runs) == 2
    assert state.active_run.phase == RunPhase.SUCCEEDED
    assert (await make(tmp_path).read_owned(state.episode_id, user)) == state
    # A checkpoint acknowledgement lost after terminal commit is safely replayable.
    assert await c.publish_stage(manifest, claim_id) == state


async def test_create_idempotency_one_launch_per_request(tmp_path):
    c = make(tmp_path)
    user = owner()
    inputs = EpisodeInput(question="What does duty mean in the Ramayana?")
    results = await asyncio.gather(
        *[c.create_episode(user, inputs, idempotency_key="one-request") for _ in range(8)]
    )
    assert sum(r.should_start for r in results) == 1
    assert len({r.state.episode_id for r in results}) == 1
    assert len({r.state.active_run_id for r in results}) == 1
    with pytest.raises(StateConflict, match="different request"):
        await c.create_episode(
            user, EpisodeInput(question="Another question entirely"), idempotency_key="one-request"
        )
    other = await c.create_episode(owner(), inputs, idempotency_key="one-request")
    assert other.should_start
    assert other.state.episode_id != results[0].state.episode_id


async def test_wrong_owner_and_approval_hash_rejected(tmp_path):
    c = make(tmp_path)
    user = owner()
    draft = await run_draft(c, await reserve(c, user))
    with pytest.raises(StateNotFound):
        await c.read_owned(draft.episode_id, owner())
    with pytest.raises(StateNotFound):
        await c.approve(draft.episode_id, owner(), 1, "a" * 64, authorize_paid_calls=False)
    with pytest.raises(StateConflict):
        await c.approve(
            draft.episode_id, user, 2, draft.candidate_script.sha256, authorize_paid_calls=False
        )
    with pytest.raises(StateConflict):
        await c.approve(draft.episode_id, user, 1, "a" * 64, authorize_paid_calls=False)
    assert await c.state.list_owned(owner()) == []
    assert await c.state.list_owned(user) == [draft]


async def test_duplicate_approval_only_one_new_run(tmp_path):
    c = make(tmp_path)
    user = owner()
    draft = await run_draft(c, await reserve(c, user))
    results = await asyncio.gather(
        *[
            c.approve(
                draft.episode_id,
                user,
                draft.revision,
                draft.candidate_script.sha256,
                authorize_paid_calls=False,
            )
            for _ in range(6)
        ],
        return_exceptions=True,
    )
    assert sum(isinstance(result, EpisodeState) for result in results) == 1
    assert sum(isinstance(result, StateConflict) for result in results) == 5
    state = await c.read_owned(draft.episode_id, user)
    assert state.status == S.STARTING_PRODUCTION
    assert len(state.runs) == 2


def _claim_worker(root: str, eid: str, rid: str) -> bool:
    async def go():
        c = make(Path(root))
        try:
            await c.claim(UUID(eid), 1, UUID(rid), JobMode.DRAFT, uuid4())
        except StateConflict:
            return False
        return True

    return asyncio.run(go())


async def test_two_independent_os_processes_claim_once(tmp_path):
    c = make(tmp_path)
    state = await reserve(c, owner())
    loop = asyncio.get_running_loop()
    # Each process opens its own adapter and transaction on the same durable local file.
    with ProcessPoolExecutor(
        max_workers=2, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        args = (str(tmp_path), str(state.episode_id), str(state.active_run_id))
        results = await asyncio.gather(
            loop.run_in_executor(pool, _claim_worker, *args),
            loop.run_in_executor(pool, _claim_worker, *args),
        )
    assert sum(results) == 1


async def test_wrong_run_mode_and_foreign_claim_fail_closed(tmp_path):
    c = make(tmp_path)
    state = await reserve(c, owner())
    with pytest.raises(StateConflict):
        await c.claim(state.episode_id, 1, state.active_run_id, JobMode.PRODUCE, uuid4())
    claim_id = uuid4()
    state = await c.claim(state.episode_id, 1, state.active_run_id, JobMode.DRAFT, claim_id)
    with pytest.raises(StateConflict):
        await c.publish_stage(await manifest_for(c, state, Stage.M0), uuid4())
    with pytest.raises(StateConflict):
        await c.claim(state.episode_id, 1, state.active_run_id, JobMode.DRAFT, claim_id)
    assert state.status == S.RESEARCHING


async def test_manifest_rejects_missing_foreign_and_corrupt_artifacts(tmp_path):
    c = make(tmp_path)
    state = await reserve(c, owner())
    claim_id = uuid4()
    state = await c.claim(state.episode_id, 1, state.active_run_id, JobMode.DRAFT, claim_id)
    good = await manifest_for(c, state, Stage.M0)
    real = good.outputs["input"]
    missing = real.model_copy(update={"key": real.key + ".absent"})
    with pytest.raises(ArtifactNotFound):
        await c.publish_stage(good.model_copy(update={"outputs": {"input": missing}}), claim_id)
    wrong_hash = real.model_copy(update={"sha256": "a" * 64})
    with pytest.raises(StateConflict, match="hash"):
        await c.publish_stage(good.model_copy(update={"outputs": {"input": wrong_hash}}), claim_id)
    assert (await c.state.read(state.episode_id)).state.stage_manifests == {}
    with pytest.raises(ValueError, match="another episode"):
        StageManifest(
            episode_id=uuid4(),
            revision=1,
            run_id=state.active_run_id,
            stage=Stage.M0,
            outputs=good.outputs,
        )
    # Orphan blob saved before pointer is not a completion.
    await c.artifacts.put_bytes(good.key, b"orphan", content_type="application/json")
    assert (await c.state.read(state.episode_id)).state.stage_manifests == {}


async def test_replayed_same_checkpoint_and_wrong_predecessor_hash(tmp_path):
    c = make(tmp_path)
    state = await reserve(c, owner())
    claim_id = uuid4()
    state = await c.claim(state.episode_id, 1, state.active_run_id, JobMode.DRAFT, claim_id)
    m0 = await manifest_for(c, state, Stage.M0)
    state = await c.publish_stage(m0, claim_id)
    assert await c.publish_stage(m0, claim_id) == state
    m1 = await manifest_for(c, state, Stage.M1)
    bad_inputs = {Stage.M0: state.stage_manifests[Stage.M0].model_copy(update={"sha256": "b" * 64})}
    with pytest.raises(StateConflict, match="upstream"):
        await c.publish_stage(m1.model_copy(update={"inputs": bad_inputs}), claim_id)
    assert state.next_stage == Stage.M1
    state = await c.publish_stage(m1, claim_id)
    assert state.next_stage == Stage.M2


async def test_ambiguous_launch_then_worker_claim_and_late_response(tmp_path):
    c = make(tmp_path)
    state = await reserve(c, owner())
    unknown = await c.mark_start_unknown(state.episode_id, 1, state.active_run_id)
    assert unknown.status == S.START_UNKNOWN
    claim = await c.claim(state.episode_id, 1, state.active_run_id, JobMode.DRAFT, uuid4())
    assert claim.status == S.RESEARCHING
    assert await c.mark_start_unknown(state.episode_id, 1, state.active_run_id) == claim


async def test_paid_mode_requires_separate_production_authorization(tmp_path):
    c = make(tmp_path)
    user = owner()
    with pytest.raises(ValueError):
        EpisodeInput(question="What is dharma?", mode="live")
    res = await c.create_episode(
        user,
        EpisodeInput(question="What is dharma?", mode="live", draft_paid_authorized=True),
        idempotency_key="live-reservation-no-calls",
    )
    # Test only the state machine; no inference is invoked.
    draft = await run_draft(c, res.state)
    with pytest.raises(StateConflict, match="authorization"):
        await c.approve(
            draft.episode_id, user, 1, draft.candidate_script.sha256, authorize_paid_calls=False
        )
    production = await c.approve(
        draft.episode_id, user, 1, draft.candidate_script.sha256, authorize_paid_calls=True
    )
    assert production.approval.authorize_paid_calls


async def test_failure_keeps_completed_manifest_and_revokes_claim(tmp_path):
    c = make(tmp_path)
    state = await reserve(c, owner())
    claim_id = uuid4()
    state = await c.claim(state.episode_id, 1, state.active_run_id, JobMode.DRAFT, claim_id)
    state = await c.publish_stage(await manifest_for(c, state, Stage.M0), claim_id)
    failed = await c.fail(
        state.episode_id, 1, state.active_run_id, claim_id, safe_error="m1_unavailable"
    )
    assert failed.status == S.FAILED
    assert failed.stage_manifests == state.stage_manifests
    with pytest.raises(StateConflict):
        await c.publish_stage(await manifest_for(c, state, Stage.M1), claim_id)


async def test_insufficient_evidence_stops_without_approval_or_media(tmp_path):
    c = make(tmp_path)
    user = owner()
    state = await reserve(c, user)
    claim_id = uuid4()
    state = await c.claim(state.episode_id, 1, state.active_run_id, JobMode.DRAFT, claim_id)
    state = await c.publish_stage(await manifest_for(c, state, Stage.M0), claim_id)
    state = await c.publish_stage(await manifest_for(c, state, Stage.M1), claim_id)
    stopped = await c.stop_for_review(
        state.episode_id, 1, state.active_run_id, claim_id, safe_reason="insufficient_evidence"
    )
    assert stopped.status == S.NEEDS_REVIEW
    assert stopped.active_run.phase == RunPhase.NEEDS_REVIEW
    assert not stopped.approval and stopped.next_stage == Stage.M2
    with pytest.raises(StateConflict):
        await c.approve(stopped.episode_id, user, 1, "a" * 64, authorize_paid_calls=False)


async def test_read_exact_manifest_rejects_tampered_content(tmp_path):
    c = make(tmp_path)
    state = await reserve(c, owner())
    claim_id = uuid4()
    state = await c.claim(state.episode_id, 1, state.active_run_id, JobMode.DRAFT, claim_id)
    manifest = await manifest_for(c, state, Stage.M0)
    state = await c.publish_stage(manifest, claim_id)
    assert await c.read_manifest(state, Stage.M0, verify_outputs=True) == manifest
    (tmp_path / "artifacts" / manifest.outputs["input"].key).write_bytes(b"tampered")
    with pytest.raises(StateConflict, match="hash"):
        await c.read_manifest(state, Stage.M0, verify_outputs=True)


async def test_production_claim_fails_when_approved_bytes_are_tampered(tmp_path):
    c = make(tmp_path)
    user = owner()
    draft = await run_draft(c, await reserve(c, user))
    state = await c.approve(
        draft.episode_id, user, 1, draft.candidate_script.sha256, authorize_paid_calls=False
    )
    (tmp_path / "artifacts" / draft.candidate_script.key).write_bytes(b"tampered")
    with pytest.raises(StateConflict, match="hash"):
        await c.claim(state.episode_id, 1, state.active_run_id, JobMode.PRODUCE, uuid4())
    assert (await c.read_owned(state.episode_id, user)).status == S.STARTING_PRODUCTION


async def test_stage_owner_check_cannot_skip_approval_or_stages(tmp_path):
    c = make(tmp_path)
    state = await reserve(c, owner())
    claim_id = uuid4()
    state = await c.claim(state.episode_id, 1, state.active_run_id, JobMode.DRAFT, claim_id)
    assert (
        await c.assert_stage_owner(state.episode_id, 1, state.active_run_id, claim_id, Stage.M0)
        == state
    )
    for stage in [Stage.M1, Stage.M4, Stage.M7]:
        with pytest.raises(StateConflict):
            await c.assert_stage_owner(state.episode_id, 1, state.active_run_id, claim_id, stage)


async def test_confirmed_launch_rejection_never_allows_claim(tmp_path):
    c = make(tmp_path)
    user = owner()
    state = await reserve(c, user)
    failed = await c.mark_launch_failed(state.episode_id, 1, state.active_run_id)
    assert failed.status == S.FAILED and failed.safe_error == "job_start_rejected"
    with pytest.raises(StateConflict):
        await c.claim(state.episode_id, 1, state.active_run_id, JobMode.DRAFT, uuid4())
    assert (await c.read_owned(state.episode_id, user)).active_run.phase == RunPhase.FAILED


async def test_manifest_written_before_failed_cas_can_be_reconciled(tmp_path, monkeypatch):
    c = make(tmp_path)
    state = await reserve(c, owner())
    claim_id = uuid4()
    state = await c.claim(state.episode_id, 1, state.active_run_id, JobMode.DRAFT, claim_id)
    manifest = await manifest_for(c, state, Stage.M0)

    from backend.storage.workflow_state import VersionConflict

    async def temporarily_unavailable(*args):
        raise VersionConflict("simulated metadata write conflict")

    with monkeypatch.context() as patch:
        patch.setattr(c.state, "compare_exchange", temporarily_unavailable)
        with pytest.raises(StateConflict, match="busy"):
            await c.publish_stage(manifest, claim_id)
    assert await c.artifacts.exists(manifest.key)
    assert (await c.state.read(state.episode_id)).state.stage_manifests == {}
    # Reconcile only the same verified bytes and a still-owned stage.
    patched = await c.publish_stage(manifest, claim_id)
    assert patched.stage_manifests[Stage.M0].key == manifest.key
