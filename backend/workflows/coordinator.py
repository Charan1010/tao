"""Lifecycle and integrity rules above storage adapters, independent of Azure/CLI/UI."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from backend.core.models import EpisodeStatus as S
from backend.core.models import JobMode
from backend.core.state import check_transition
from backend.storage.interface import ArtifactStore, json_bytes, sha256_hex
from backend.storage.workflow_state import StateConflict, StateNotFound, StateStore, VersionConflict
from backend.workflows.contracts import (
    STAGES,
    Approval,
    AutonomousDemoBinding,
    AutonomousLiveBinding,
    BlobPointer,
    EpisodeInput,
    EpisodeState,
    OwnerIdentity,
    RunPhase,
    Stage,
    StageManifest,
    WorkflowRun,
)

if TYPE_CHECKING:
    from backend.workflows.daily_approval import IndependentJudge
    from backend.workflows.daily_live_policy import LiveExecutionAuthority

_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _now() -> datetime:
    return datetime.now(UTC)


def _transition(state: EpisodeState, status: S) -> None:
    check_transition(state.status, status)
    state.status = status


def _owned(state: EpisodeState, owner: OwnerIdentity) -> None:
    if state.owner != owner:
        raise StateNotFound("Episode not found")


def _current_run(
    state: EpisodeState, revision: int, run_id: UUID, mode: JobMode | None = None
) -> WorkflowRun:
    if state.revision != revision or state.active_run_id != run_id:
        raise StateConflict("Stale or foreign run/revision")
    run = state.active_run
    if mode is not None and run.mode != mode:
        raise StateConflict("Run mode does not match reserved job")
    return run


def _claimed(state: EpisodeState, revision: int, run_id: UUID, claim_id: UUID) -> WorkflowRun:
    run = _current_run(state, revision, run_id)
    if run.phase != RunPhase.CLAIMED or run.claim_id != claim_id:
        raise StateConflict("Run is not owned by this execution")
    return run


@dataclass(frozen=True)
class LaunchReservation:
    state: EpisodeState
    should_start: bool


def _replay_allowed(state: EpisodeState, manifest: StageManifest, claim_id: UUID) -> None:
    run = _current_run(state, manifest.revision, manifest.run_id, manifest.stage.mode)
    if run.claim_id != claim_id or run.phase not in {
        RunPhase.CLAIMED,
        RunPhase.SUCCEEDED,
        RunPhase.NEEDS_REVIEW,
        RunPhase.FAILED,
    }:
        raise StateConflict("Only the owning execution can replay a committed checkpoint")


class WorkflowCoordinator:
    def __init__(
        self,
        state: StateStore,
        artifacts: ArtifactStore,
        *,
        autonomous_demo_enabled: bool = False,
        live_authority: LiveExecutionAuthority | None = None,
    ) -> None:
        self.state = state
        self.artifacts = artifacts
        self.autonomous_demo_enabled = autonomous_demo_enabled
        self.live_authority = live_authority

    async def create_episode(
        self, owner: OwnerIdentity, inputs: EpisodeInput, *, idempotency_key: str
    ) -> LaunchReservation:
        return await self._create_episode(owner, inputs, idempotency_key=idempotency_key)

    async def reserve_autonomous_demo(
        self, owner: OwnerIdentity, inputs: EpisodeInput, binding: AutonomousDemoBinding
    ) -> LaunchReservation:
        if (
            not self.autonomous_demo_enabled
            or inputs.mode != "demo"
            or inputs.draft_paid_authorized
        ):
            raise StateConflict("Autonomous live dispatch is not implemented")
        binding = AutonomousDemoBinding.model_validate(binding.model_dump())
        return await self._create_episode(
            owner, inputs, idempotency_key=binding.request_key, binding=binding
        )

    async def reserve_autonomous_live(
        self, owner: OwnerIdentity, inputs: EpisodeInput, binding: AutonomousLiveBinding
    ) -> LaunchReservation:
        if self.live_authority is None:
            raise StateConflict("Scheduled live authority is not configured")
        binding = AutonomousLiveBinding.model_validate(binding.model_dump())
        await self.live_authority.verify(owner, inputs, binding)
        return await self._create_episode(
            owner, inputs, idempotency_key=binding.request_key, live_binding=binding
        )

    async def _check_live_binding(self, state: EpisodeState) -> None:
        if state.autonomous_live is not None:
            if self.live_authority is None:
                raise StateConflict("Scheduled live worker authority is not configured")
            await self.live_authority.verify_episode(state)

    async def _create_episode(
        self,
        owner: OwnerIdentity,
        inputs: EpisodeInput,
        *,
        idempotency_key: str,
        binding: AutonomousDemoBinding | None = None,
        live_binding: AutonomousLiveBinding | None = None,
    ) -> LaunchReservation:
        if not _IDEMPOTENCY_KEY.fullmatch(idempotency_key):
            raise ValueError("Invalid idempotency key")
        inputs = EpisodeInput.model_validate(inputs.model_dump())
        owner = OwnerIdentity.model_validate(owner.model_dump())
        now = _now()
        run_id = uuid4()
        # Same owner + request key -> same partition in Azure Table. Create-only insertion
        # and request hash comparison need no cross-partition transaction. IDs are not auth.
        episode_id = uuid5(NAMESPACE_URL, f"tao:episode:v1:{owner.key}:{idempotency_key}")
        state = EpisodeState(
            episode_id=episode_id,
            owner=owner,
            input=inputs,
            autonomous_demo=binding,
            autonomous_live=live_binding,
            created_at=now,
            updated_at=now,
            status=S.DRAFT_REQUESTED,
            active_run_id=run_id,
            runs={run_id: WorkflowRun(run_id=run_id, mode=JobMode.DRAFT, created_at=now)},
        )
        # Reserve before ARM start. A worker can claim immediately after acceptance.
        _transition(state, S.STARTING_DRAFT)
        created = await self.state.create(
            state,
            idempotency_key=idempotency_key,
            request_hash=sha256_hex(
                json_bytes(
                    inputs.model_dump(mode="json")
                    if binding is None and live_binding is None
                    else {
                        "input": inputs.model_dump(mode="json"),
                        **(
                            {"autonomous_demo": binding.model_dump(mode="json")}
                            if binding
                            else {"autonomous_live": live_binding.model_dump(mode="json")}
                        ),
                    }
                )
            ),
        )
        return LaunchReservation(created.snapshot.state, created.created)

    async def read_owned(self, episode_id: UUID, owner: OwnerIdentity) -> EpisodeState:
        state = (await self.state.read(episode_id)).state
        _owned(state, owner)
        return state

    async def _mutate(
        self, episode_id: UUID, change: Callable[[EpisodeState], None]
    ) -> EpisodeState:
        # A conditional write losing a race re-reads the latest state and rechecks all guards.
        for _ in range(5):
            current = await self.state.read(episode_id)
            changed = current.state.model_copy(deep=True)
            change(changed)
            if changed == current.state:
                return current.state
            changed.updated_at = _now()
            try:
                return (await self.state.compare_exchange(current, changed)).state
            except VersionConflict:
                continue
        raise StateConflict("State is busy; reload before retrying")

    async def mark_start_unknown(
        self, episode_id: UUID, revision: int, run_id: UUID
    ) -> EpisodeState:
        def change(state: EpisodeState) -> None:
            run = _current_run(state, revision, run_id)
            if run.phase != RunPhase.RESERVED:
                # Claim/result may win before the ARM response; never overwrite it.
                return
            _transition(state, S.START_UNKNOWN)
            run.phase = RunPhase.START_UNKNOWN

        return await self._mutate(episode_id, change)

    async def mark_launch_failed(
        self, episode_id: UUID, revision: int, run_id: UUID
    ) -> EpisodeState:
        """Only call for a confirmed rejection, never a timeout/uncertain start."""

        def change(state: EpisodeState) -> None:
            run = _current_run(state, revision, run_id)
            if run.phase not in {RunPhase.RESERVED, RunPhase.START_UNKNOWN}:
                return
            _transition(state, S.FAILED)
            run.phase = RunPhase.FAILED
            state.safe_error = "job_start_rejected"

        return await self._mutate(episode_id, change)

    async def record_execution(
        self, episode_id: UUID, revision: int, run_id: UUID, execution_ref: str
    ) -> EpisodeState:
        """Record accepted dispatch without regressing a concurrently claimed/finished run."""
        if (
            not execution_ref
            or len(execution_ref) > 512
            or any(ch in execution_ref for ch in "\r\n")
        ):
            raise ValueError("Invalid execution reference")

        def change(state: EpisodeState) -> None:
            if state.revision != revision or run_id not in state.runs:
                raise StateConflict("Execution reference belongs to a stale or foreign run")
            run = state.runs[run_id]
            if run.execution_ref is not None and run.execution_ref != execution_ref:
                raise StateConflict("Run already has a different accepted execution reference")
            if run.execution_ref is None:
                run.execution_ref = execution_ref
                run.launch_recorded_at = _now()

        return await self._mutate(episode_id, change)

    async def record_operation(
        self, episode_id: UUID, revision: int, run_id: UUID, operation_ref: str
    ) -> EpisodeState:
        """Record an ARM accepted-but-pending reference, never a fabricated execution ID."""
        if (
            not operation_ref.startswith("https://management.azure.com/")
            or len(operation_ref) > 1024
        ):
            raise ValueError("Invalid ARM operation reference")

        def change(state: EpisodeState) -> None:
            if state.revision != revision or run_id not in state.runs:
                raise StateConflict("Operation reference belongs to stale or foreign run")
            run = state.runs[run_id]
            if run.operation_ref not in {None, operation_ref}:
                raise StateConflict("Run already has another operation reference")
            if run.operation_ref is None:
                run.operation_ref = operation_ref

        return await self._mutate(episode_id, change)

    async def claim(
        self,
        episode_id: UUID,
        revision: int,
        run_id: UUID,
        mode: JobMode,
        claim_id: UUID,
    ) -> EpisodeState:
        initial = (await self.state.read(episode_id)).state
        _current_run(initial, revision, run_id, mode)
        if initial.autonomous_demo is not None and not self.autonomous_demo_enabled:
            raise StateConflict("Offline autonomous claim disabled")
        await self._check_live_binding(initial)
        if mode == JobMode.PRODUCE:
            if initial.approval is None:
                raise StateConflict("Production has no approval")
            await self._verify(initial.approval.script)
            await self._verify(initial.approval.draft_manifest)
            if initial.approval.source in {"machine_offline", "machine_live"}:
                from backend.workflows.daily_approval import verify_machine_proof

                assert initial.approval.review_proof is not None
                await verify_machine_proof(self, initial, initial.approval.review_proof)

        def change(state: EpisodeState) -> None:
            run = _current_run(state, revision, run_id, mode)
            if run.phase not in {RunPhase.RESERVED, RunPhase.START_UNKNOWN}:
                raise StateConflict("Run already claimed or finished")
            if mode == JobMode.PRODUCE and (
                state.approval is None
                or state.approval != initial.approval
                or state.autonomous_demo != initial.autonomous_demo
                or state.autonomous_live != initial.autonomous_live
                or state.stage_manifests != initial.stage_manifests
                or state.approval.revision != revision
                or state.candidate_script != state.approval.script
                or state.stage_manifests.get(Stage.M3) != state.approval.draft_manifest
                or state.approval.authorize_paid_calls != (state.input.mode == "live")
            ):
                raise StateConflict("Production requires exact approved revision and manifest")
            _transition(state, S.RESEARCHING if mode == JobMode.DRAFT else S.PRODUCING)
            run.phase = RunPhase.CLAIMED
            run.claim_id = claim_id

        return await self._mutate(episode_id, change)

    async def _verify(self, pointer: BlobPointer) -> None:
        data = await self.artifacts.get_bytes(pointer.key)
        if len(data) != pointer.size or sha256_hex(data) != pointer.sha256:
            raise StateConflict(f"Artifact hash or size mismatch: {pointer.key}")

    async def read_manifest(
        self, state: EpisodeState, stage: Stage, *, verify_outputs: bool = False
    ) -> StageManifest:
        """Read only the exact committed manifest, never a latest-file or topic lookup."""
        p = state.stage_manifests.get(stage)
        if p is None:
            raise StateConflict("Stage has no committed manifest")
        data = await self.artifacts.get_bytes(p.key)
        if len(data) != p.size or sha256_hex(data) != p.sha256:
            raise StateConflict("Committed manifest bytes do not match pointer")
        manifest = StageManifest.model_validate_json(data)
        upstream = {s: state.stage_manifests[s] for s in STAGES[: STAGES.index(stage)]}
        if (
            manifest.episode_id != state.episode_id
            or manifest.revision != state.revision
            or manifest.stage != stage
            or manifest.status != "ready"
            or manifest.key != p.key
            or manifest.inputs != upstream
            or manifest.run_id not in state.runs
            or state.runs[manifest.run_id].mode != stage.mode
        ):
            raise StateConflict("Committed manifest provenance mismatch")
        if verify_outputs:
            for output in manifest.outputs.values():
                await self._verify(output)
        return manifest

    async def read_review_manifest(self, state: EpisodeState) -> StageManifest:
        p = state.review_manifest
        if p is None or state.status != S.NEEDS_REVIEW:
            raise StateConflict("No committed review diagnostic")
        raw = await self.artifacts.get_bytes(p.key)
        if len(raw) != p.size or sha256_hex(raw) != p.sha256:
            raise StateConflict("Review manifest hash mismatch")
        manifest = StageManifest.model_validate_json(raw)
        if (
            manifest.episode_id != state.episode_id
            or manifest.revision != state.revision
            or manifest.status != "needs_review"
            or manifest.stage != state.next_stage
            or manifest.inputs != state.stage_manifests
            or manifest.key != p.key
            or manifest.run_id != state.active_run_id
        ):
            raise StateConflict("Review manifest provenance mismatch")
        return manifest

    async def read_failure_manifest(self, state: EpisodeState) -> StageManifest:
        p = state.failure_manifest
        if p is None or state.status != S.FAILED:
            raise StateConflict("No committed failure diagnostic")
        raw = await self.artifacts.get_bytes(p.key)
        if len(raw) != p.size or sha256_hex(raw) != p.sha256:
            raise StateConflict("Failure manifest hash mismatch")
        manifest = StageManifest.model_validate_json(raw)
        if (
            manifest.episode_id != state.episode_id
            or manifest.revision != state.revision
            or manifest.status != "failed"
            or manifest.stage != state.next_stage
            or manifest.inputs != state.stage_manifests
            or manifest.key != p.key
            or manifest.run_id != state.active_run_id
        ):
            raise StateConflict("Failure manifest provenance mismatch")
        return manifest

    async def assert_stage_owner(
        self, episode_id: UUID, revision: int, run_id: UUID, claim_id: UUID, stage: Stage
    ) -> EpisodeState:
        """Worker preflight, called before executing each stage or issuing a paid call."""
        state = (await self.state.read(episode_id)).state
        await self._check_live_binding(state)
        run = _claimed(state, revision, run_id, claim_id)
        if state.next_stage != stage or stage.mode != run.mode:
            raise StateConflict("Run is not permitted to execute that stage")
        if run.mode == JobMode.PRODUCE:
            if (
                state.approval is None
                or state.approval.revision != revision
                or state.approval.script != state.candidate_script
                or state.approval.draft_manifest != state.stage_manifests.get(Stage.M3)
                or state.approval.authorize_paid_calls != (state.input.mode == "live")
            ):
                raise StateConflict("Production approval is not valid")
        return state

    @staticmethod
    def _stage_guard(state: EpisodeState, manifest: StageManifest, claim_id: UUID) -> None:
        run = _claimed(state, manifest.revision, manifest.run_id, claim_id)
        if run.mode != manifest.stage.mode:
            raise StateConflict("Stage belongs to a different job mode")
        if state.next_stage != manifest.stage:
            raise StateConflict("Stage is not the next incomplete stage")
        if manifest.inputs != state.stage_manifests:
            raise StateConflict("Manifest inputs must equal the committed upstream pointers")

    async def publish_stage(self, manifest: StageManifest, claim_id: UUID) -> EpisodeState:
        """Verify bytes, create immutable manifest, then CAS the public pointer.

        No model/provider is run here. Caller marks a stage ready only after its existing
        stage validation passed. A failed CAS can leave an unreferenced immutable blob;
        it is never advertised as a completed stage. Retrying identical publication is safe.
        """
        # Revalidate even model_copy constructed by internal callers.
        manifest = StageManifest.model_validate(manifest.model_dump())
        initial = (await self.state.read(manifest.episode_id)).state
        # Recheck before storage I/O, and again inside final transaction.
        prior = {
            "needs_review": initial.review_manifest,
            "failed": initial.failure_manifest,
            "ready": initial.stage_manifests.get(manifest.stage),
        }[manifest.status]
        if prior is not None:
            # Idempotent checkpoint retry only by the still-active claimed execution.
            _replay_allowed(initial, manifest, claim_id)
            payload = json_bytes(manifest.model_dump(mode="json"))
            if prior.key == manifest.key and prior.sha256 == sha256_hex(payload):
                await self._verify(prior)
                return initial
            raise StateConflict("Stage already committed with different content")
        self._stage_guard(initial, manifest, claim_id)
        for pointer in (*manifest.inputs.values(), *manifest.outputs.values()):
            await self._verify(pointer)
        payload = json_bytes(manifest.model_dump(mode="json"))
        stored = await self.artifacts.put_bytes(
            manifest.key, payload, content_type="application/json"
        )
        pointer = BlobPointer(
            key=stored.key,
            sha256=stored.sha256,
            size=stored.size,
            content_type=stored.content_type,
        )
        await self._verify(pointer)

        def change(state: EpisodeState) -> None:
            # A duplicate concurrent publisher may have committed this exact manifest.
            # Do not let a stale or completed run publish new output.
            if (
                state.stage_manifests.get(manifest.stage) == pointer
                or state.review_manifest == pointer
                or state.failure_manifest == pointer
            ):
                _replay_allowed(state, manifest, claim_id)
                return
            run = _claimed(state, manifest.revision, manifest.run_id, claim_id)
            self._stage_guard(state, manifest, claim_id)
            if manifest.status == "failed":
                _transition(state, S.FAILED)
                state.failure_manifest = pointer
                state.safe_error = manifest.failure_reason
                run.phase = RunPhase.FAILED
                return
            if manifest.status == "needs_review":
                _transition(state, S.NEEDS_REVIEW)
                state.review_manifest = pointer
                state.safe_error = manifest.review_reason
                run.phase = RunPhase.NEEDS_REVIEW
                return
            state.stage_manifests[manifest.stage] = pointer
            index = STAGES.index(manifest.stage)
            state.next_stage = STAGES[index + 1] if index + 1 < len(STAGES) else None
            if manifest.stage == Stage.M2:
                _transition(state, S.SCRIPTING)
            elif manifest.stage == Stage.M3:
                state.candidate_script = manifest.outputs["script"]
                _transition(state, S.REVIEWING)
                _transition(state, S.AWAITING_APPROVAL)
                run.phase = RunPhase.SUCCEEDED
            elif manifest.stage == Stage.M6:
                _transition(state, S.RENDERING)
            elif manifest.stage == Stage.M7:
                _transition(state, S.VERIFYING)
                _transition(state, S.COMPLETE)
                run.phase = RunPhase.SUCCEEDED

        return await self._mutate(manifest.episode_id, change)

    async def approve(
        self,
        episode_id: UUID,
        owner: OwnerIdentity,
        revision: int,
        script_sha256: str,
        *,
        authorize_paid_calls: bool,
    ) -> EpisodeState:
        return await self._approve_exact(
            episode_id,
            owner,
            revision,
            script_sha256,
            authorize_paid_calls=authorize_paid_calls,
            machine_proof=None,
        )

    async def approve_autonomous_demo(
        self, episode_id: UUID, owner: OwnerIdentity, judge: IndependentJudge
    ) -> EpisodeState:
        """Internal offline transition: generate and verify proof; no caller-provided proof."""
        from backend.workflows.daily_approval import review_dry_run

        initial = await self.read_owned(episode_id, owner)
        binding = initial.autonomous_demo
        if not self.autonomous_demo_enabled or binding is None or initial.input.mode != "demo":
            raise StateConflict("Autonomous live approval is not implemented")
        proof, pointer = await review_dry_run(
            self, owner, episode_id, policy_id=binding.policy_id, day=binding.local_day, judge=judge
        )
        await self._verify(pointer)
        return await self._approve_exact(
            episode_id,
            owner,
            proof.revision,
            proof.script_sha256,
            authorize_paid_calls=False,
            machine_proof=pointer,
        )

    async def approve_autonomous_live(
        self, episode_id: UUID, owner: OwnerIdentity, judge: IndependentJudge
    ) -> EpisodeState:
        from backend.workflows.daily_approval import review_live

        initial = await self.read_owned(episode_id, owner)
        if initial.autonomous_live is None:
            raise StateConflict("Not a scheduled live episode")
        await self._check_live_binding(initial)
        proof, pointer = await review_live(self, owner, episode_id, judge=judge)
        return await self._approve_exact(
            episode_id,
            owner,
            proof.revision,
            proof.script_sha256,
            authorize_paid_calls=True,
            machine_proof=pointer,
        )

    async def _approve_exact(
        self,
        episode_id: UUID,
        owner: OwnerIdentity,
        revision: int,
        script_sha256: str,
        *,
        authorize_paid_calls: bool,
        machine_proof: BlobPointer | None,
    ) -> EpisodeState:
        initial = await self.read_owned(episode_id, owner)
        if (
            initial.status != S.AWAITING_APPROVAL
            or initial.revision != revision
            or initial.candidate_script is None
            or initial.candidate_script.sha256 != script_sha256
        ):
            raise StateConflict("Approval does not identify the current reviewed script")
        if machine_proof is None and (
            initial.autonomous_demo is not None or initial.autonomous_live is not None
        ):
            raise StateConflict("Autonomous episode requires its separate machine approval")
        if machine_proof is not None:
            if initial.autonomous_live is not None:
                await self._check_live_binding(initial)
                if not authorize_paid_calls:
                    raise StateConflict("Live machine approval requires policy permission")
            elif (
                not self.autonomous_demo_enabled
                or initial.autonomous_demo is None
                or initial.input.mode != "demo"
                or authorize_paid_calls
            ):
                raise StateConflict("Offline machine approval cannot authorize live work")
            from backend.workflows.daily_approval import verify_machine_proof

            proof = await verify_machine_proof(self, initial, machine_proof)
            if proof.script_sha256 != script_sha256:
                raise StateConflict("Machine approval provenance does not match reserved episode")
        # Check immutable exact bytes before approval, not only a client-provided hash.
        await self._verify(initial.candidate_script)
        await self._verify(initial.stage_manifests[Stage.M3])
        run_id = uuid4()
        now = _now()

        def change(state: EpisodeState) -> None:
            _owned(state, owner)
            if (
                state.status != S.AWAITING_APPROVAL
                or state.revision != revision
                or state.candidate_script != initial.candidate_script
                or state.autonomous_demo != initial.autonomous_demo
                or state.autonomous_live != initial.autonomous_live
                or state.stage_manifests != initial.stage_manifests
            ):
                raise StateConflict("Approval lost the revision/state race")
            if authorize_paid_calls != (state.input.mode == "live"):
                raise StateConflict("Production paid authorization must match execution mode")
            assert state.candidate_script is not None
            state.approval = Approval(
                owner=owner,
                revision=revision,
                script=state.candidate_script,
                draft_manifest=state.stage_manifests[Stage.M3],
                approved_at=now,
                authorize_paid_calls=authorize_paid_calls,
                source=("machine_live" if state.autonomous_live is not None else "machine_offline")
                if machine_proof is not None
                else "human",
                review_proof=machine_proof,
            )
            _transition(state, S.PRODUCTION_REQUESTED)
            _transition(state, S.STARTING_PRODUCTION)
            state.runs[run_id] = WorkflowRun(run_id=run_id, mode=JobMode.PRODUCE, created_at=now)
            state.active_run_id = run_id

        return await self._mutate(episode_id, change)

    async def fail(
        self,
        episode_id: UUID,
        revision: int,
        run_id: UUID,
        claim_id: UUID,
        *,
        safe_error: str,
    ) -> EpisodeState:
        # Use an application-owned safe code/message, never raw provider responses or secrets.
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,99}", safe_error):
            raise ValueError("Failure reason must be an application-owned safe code")

        def change(state: EpisodeState) -> None:
            run = _claimed(state, revision, run_id, claim_id)
            _transition(state, S.FAILED)
            run.phase = RunPhase.FAILED
            state.safe_error = safe_error

        return await self._mutate(episode_id, change)

    async def stop_for_review(
        self,
        episode_id: UUID,
        revision: int,
        run_id: UUID,
        claim_id: UUID,
        *,
        safe_reason: str,
    ) -> EpisodeState:
        """Insufficient source evidence is a bounded review outcome, not a fake draft."""
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,99}", safe_reason):
            raise ValueError("Review reason must be an application-owned safe code")

        def change(state: EpisodeState) -> None:
            run = _claimed(state, revision, run_id, claim_id)
            if run.mode != JobMode.DRAFT:
                raise StateConflict("Only the draft job can request script/evidence review")
            _transition(state, S.NEEDS_REVIEW)
            run.phase = RunPhase.NEEDS_REVIEW
            state.safe_error = safe_reason

        return await self._mutate(episode_id, change)
