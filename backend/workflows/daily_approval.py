"""Dry-run autonomous review proofs, never permission to start or publish a live job."""

from __future__ import annotations

import json
from datetime import date
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field, ValidationError, model_validator

from backend.agents.scriptwriter import (
    ScriptContext,
    ScriptDraft,
    hydrate_script_quotes,
    prepare_script_context,
    validate_script_draft,
)
from backend.core.models import EpisodeStatus
from backend.storage.interface import json_bytes, revision_key, sha256_hex
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import BlobPointer, EpisodeState, OwnerIdentity, Sha256, Stage
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.daily import FrozenModel


class JudgeRequest(FrozenModel):
    script_sha256: Sha256
    context_sha256: Sha256
    central_question: str
    script: dict
    context: dict


class JudgeAssessment(FrozenModel):
    script_sha256: Sha256
    context_sha256: Sha256
    source_alignment: int = Field(ge=1, le=5)
    hook_and_payoff: int = Field(ge=1, le=5)
    accessible_narrative: int = Field(ge=1, le=5)
    relevance: int = Field(ge=1, le=5)
    evidence_ids: tuple[str, ...] = Field(min_length=1, max_length=24)
    blocking_issues: tuple[str, ...] = Field(max_length=24)
    rationale: str = Field(min_length=20, max_length=2000)


class IndependentJudge(Protocol):
    """The future live adapter must be independently configured and spend-guarded."""

    offline_only: Literal[True]

    @property
    def version(self) -> str: ...
    async def assess(self, request: JudgeRequest) -> JudgeAssessment: ...


class MachineReviewProof(FrozenModel):
    policy_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    local_day: date
    episode_id: UUID
    revision: int = Field(ge=1, le=9999)
    owner: OwnerIdentity
    m2_sha256: Sha256
    m3_sha256: Sha256
    script_sha256: Sha256
    context_sha256: Sha256
    evaluator_version: str = Field(min_length=1, max_length=120)
    assessment: JudgeAssessment
    verified_evidence_ids: tuple[str, ...] = Field(min_length=1, max_length=128)
    source: Literal["machine_offline"] = "machine_offline"
    result: Literal["passed_offline_review"] = "passed_offline_review"
    # This is review evidence, not an Approval or paid permission.
    dry_run: Literal[True] = True

    @model_validator(mode="after")
    def _approved_assessment(self) -> MachineReviewProof:
        if not _assessment_passes(
            self.assessment,
            self.script_sha256,
            self.context_sha256,
            set(self.verified_evidence_ids),
        ) or len(self.verified_evidence_ids) != len(set(self.verified_evidence_ids)):
            raise ValueError("Machine review proof does not meet approval requirements")
        return self


class LiveMachineReviewProof(MachineReviewProof):
    source: Literal["machine_live"] = "machine_live"
    result: Literal["passed_live_review"] = "passed_live_review"
    dry_run: Literal[False] = False
    policy_sha256: Sha256


def _assessment_passes(
    assessment: JudgeAssessment, script_hash: str, context_hash: str, available: set[str]
) -> bool:
    return (
        assessment.script_sha256 == script_hash
        and assessment.context_sha256 == context_hash
        and len(assessment.evidence_ids) == len(set(assessment.evidence_ids))
        and set(assessment.evidence_ids) <= available
        and bool(assessment.evidence_ids)
        and not assessment.blocking_issues
        and min(
            assessment.source_alignment,
            assessment.hook_and_payoff,
            assessment.accessible_narrative,
            assessment.relevance,
        )
        >= 4
    )


async def _json(c: WorkflowCoordinator, pointer: BlobPointer) -> dict:
    raw = await c.artifacts.get_bytes(pointer.key)
    if len(raw) != pointer.size or sha256_hex(raw) != pointer.sha256:
        raise StateConflict("Daily review artifact integrity failure")
    try:
        result = json.loads(raw)
    except ValueError as exc:
        raise StateConflict("Daily review artifact invalid JSON") from exc
    if not isinstance(result, dict):
        raise StateConflict("Daily review artifact must be an object")
    return result


async def _review_inputs(
    c: WorkflowCoordinator, state: EpisodeState
) -> tuple[JudgeRequest, set[str]]:
    """Rebuild exact source context from immutable M2/M3 manifests, without model calls."""
    if state.candidate_script is None:
        raise StateConflict("Offline daily review has no candidate")
    research = await c.read_manifest(state, Stage.M2, verify_outputs=True)
    script = await c.read_manifest(state, Stage.M3, verify_outputs=True)
    if script.outputs.get("script") != state.candidate_script or "context" not in script.outputs:
        raise StateConflict("Daily review requires exact M3 script and context")
    # Unlike the manual pipeline, autonomous review must not promote a partial research verdict.
    evidence = await _json(c, research.outputs["evidence"])
    if evidence.get("sufficient") is not True or research.warnings:
        raise StateConflict("Daily review refuses partial or budget-limited research")
    receipt_index = await _json(c, research.outputs["receipt_index"])
    receipt_bytes = {}
    for item in receipt_index.get("receipts", []):
        role = f"receipt_{item['receipt_id']}"
        pointer = research.outputs.get(role)
        if (
            pointer is None
            or pointer.key != item["result_blob"]
            or pointer.sha256 != item["content_sha256"]
        ):
            raise StateConflict("Daily review receipt provenance mismatch")
        receipt_bytes[item["receipt_id"]] = await c.artifacts.get_bytes(pointer.key)
    context_doc = await _json(c, script.outputs["context"])
    script_doc = await _json(c, script.outputs["script"])
    try:
        rebuilt = prepare_script_context(
            evidence,
            receipts_index=receipt_index,
            receipt_blobs=receipt_bytes,
            target_seconds_override=state.input.target_seconds,
        )
        stored = ScriptContext.model_validate(context_doc)
        if (
            rebuilt.model_dump(exclude={"provenance"}) != stored.model_dump(exclude={"provenance"})
            or stored.provenance.get("source_episode_id") != str(state.episode_id)
            or stored.provenance.get("source_revision") != state.revision
            or stored.provenance.get("source_run") != str(script.run_id)
            or stored.provenance.get("source_m2_manifest_sha256")
            != state.stage_manifests[Stage.M2].sha256
        ):
            raise StateConflict("Daily review cannot reconstruct M3 context from exact M2 receipts")
        if (
            stored.episode.question != state.input.question
            or stored.coverage.essential_missing_claims
            or stored.coverage.known_nonessential_gaps
            or script_doc.get("open_gaps")
            or script_doc.get("readiness") != "draft_for_review"
        ):
            raise StateConflict("Daily review refuses unresolved script/evidence gaps")
        draft = ScriptDraft.model_validate(
            {
                k: (
                    [{x: y for x, y in beat.items() if x != "hydrated_quote"} for beat in v]
                    if k == "story_beats"
                    else v
                )
                for k, v in script_doc.items()
                if k != "canonical_spoken_sequence"
            }
        )
        if hydrate_script_quotes(draft, stored) != script_doc:
            raise StateConflict("Daily review canonical script does not reproduce")
        if any(issue.severity == "fatal" for issue in validate_script_draft(draft, stored)):
            raise StateConflict("Daily review rejected deterministic script validation")
    except (ValidationError, ValueError, KeyError, TypeError) as exc:
        raise StateConflict("Daily review artifact validation failed") from exc
    request = JudgeRequest(
        script_sha256=state.candidate_script.sha256,
        context_sha256=script.outputs["context"].sha256,
        central_question=state.input.question,
        script=script_doc,
        context=context_doc,
    )
    available = {
        item.evidence_id
        for item in rebuilt.evidence_candidates
        if item.verification_status == "verified_quote"
    }
    if not available:
        raise StateConflict("Daily review has no verified evidence")
    return request, available


async def verify_machine_proof(
    c: WorkflowCoordinator, state: EpisodeState, pointer: BlobPointer
) -> MachineReviewProof:
    """Revalidate hashed proof, live-disable state and deterministic source evidence at claim."""
    binding = state.autonomous_live or state.autonomous_demo
    live = state.autonomous_live is not None
    if live:
        await c._check_live_binding(state)
    elif (
        not c.autonomous_demo_enabled
        or binding is None
        or state.input.mode != "demo"
        or state.input.draft_paid_authorized
    ):
        raise StateConflict("Offline machine approval disabled or missing explicit binding")
    if state.candidate_script is None:
        raise StateConflict("Machine approval missing candidate")
    assert binding is not None
    try:
        cls = LiveMachineReviewProof if live else MachineReviewProof
        proof = cls.model_validate(await _json(c, pointer))
    except ValidationError as exc:
        raise StateConflict("Offline machine approval proof invalid") from exc
    if pointer.key != revision_key(
        str(state.episode_id), state.revision, "daily-review", f"{pointer.sha256}.json"
    ):
        raise StateConflict("Offline machine approval proof key mismatch")
    request, available = await _review_inputs(c, state)
    if (
        proof.episode_id != state.episode_id
        or proof.owner != state.owner
        or proof.revision != state.revision
        or proof.policy_id != binding.policy_id
        or (
            live
            and (
                not isinstance(proof, LiveMachineReviewProof)
                or proof.policy_sha256 != state.autonomous_live.policy_sha256
            )
        )
        or proof.local_day != binding.local_day
        or proof.m2_sha256 != state.stage_manifests[Stage.M2].sha256
        or proof.m3_sha256 != state.stage_manifests[Stage.M3].sha256
        or proof.script_sha256 != request.script_sha256
        or proof.context_sha256 != request.context_sha256
        or set(proof.verified_evidence_ids) != available
        or not _assessment_passes(
            proof.assessment, request.script_sha256, request.context_sha256, available
        )
    ):
        raise StateConflict("Offline machine proof does not match exact source-backed script")
    return proof


async def review_dry_run(
    c: WorkflowCoordinator,
    owner: OwnerIdentity,
    episode_id: UUID,
    *,
    policy_id: str,
    day: date,
    judge: IndependentJudge,
) -> tuple[MachineReviewProof, BlobPointer]:
    """Fail closed on invalid evidence or review; persist an immutable dry-run proof.

    The episode remains AWAITING_APPROVAL. A later autonomous-only state transition
    must check policy, machine identity and aggregate spend before accepting a live proof.
    """
    if getattr(judge, "offline_only", False) is not True:
        raise StateConflict("Actual independent judge transport is disabled in this foundation")
    state = await c.read_owned(episode_id, owner)
    if state.input.mode != "demo" or state.status != EpisodeStatus.AWAITING_APPROVAL:
        raise StateConflict("Offline daily review requires an awaiting demo episode")
    return await _review_with_judge(c, owner, state, policy_id, day, judge)


async def review_live(
    c: WorkflowCoordinator, owner: OwnerIdentity, episode_id: UUID, *, judge: IndependentJudge
) -> tuple[MachineReviewProof, BlobPointer]:
    """Only a private, authorized live runtime may submit an independent verdict."""
    state = await c.read_owned(episode_id, owner)
    binding = state.autonomous_live
    if (
        binding is None
        or state.input.mode != "live"
        or state.status != EpisodeStatus.AWAITING_APPROVAL
        or getattr(judge, "live_authorized", False) is not True
        or getattr(judge, "offline_only", False) is True
    ):
        raise StateConflict("Scheduled live independent reviewer not authorized")
    await c._check_live_binding(state)
    return await _review_with_judge(c, owner, state, binding.policy_id, binding.local_day, judge)


async def _review_with_judge(
    c: WorkflowCoordinator,
    owner: OwnerIdentity,
    state: EpisodeState,
    policy_id: str,
    day: date,
    judge: IndependentJudge,
) -> tuple[MachineReviewProof, BlobPointer]:
    episode_id = state.episode_id
    request, available = await _review_inputs(c, state)
    # Any timeout/abstention is a failure, not an automatic pass.
    try:
        assessment = JudgeAssessment.model_validate((await judge.assess(request)).model_dump())
    except Exception as exc:
        raise StateConflict("Independent daily judge did not provide a valid verdict") from exc
    if not _assessment_passes(assessment, request.script_sha256, request.context_sha256, available):
        raise StateConflict(
            "Independent daily judge did not approve the exact source-backed script"
        )
    # Re-read after the independent check; a concurrent human approval cannot become machine proof.
    latest = await c.read_owned(episode_id, owner)
    if latest != state:
        raise StateConflict("Daily review lost the episode/state race")
    live = state.autonomous_live is not None
    if live:
        await c._check_live_binding(latest)
    cls = LiveMachineReviewProof if live else MachineReviewProof
    proof = cls(
        **({"policy_sha256": state.autonomous_live.policy_sha256} if live else {}),
        policy_id=policy_id,
        local_day=day,
        episode_id=episode_id,
        revision=state.revision,
        owner=owner,
        m2_sha256=state.stage_manifests[Stage.M2].sha256,
        m3_sha256=state.stage_manifests[Stage.M3].sha256,
        script_sha256=request.script_sha256,
        context_sha256=request.context_sha256,
        evaluator_version=judge.version,
        assessment=assessment,
        verified_evidence_ids=tuple(sorted(available)),
    )
    payload = json_bytes(proof.model_dump(mode="json"))
    key = revision_key(
        str(episode_id), state.revision, "daily-review", f"{sha256_hex(payload)}.json"
    )
    ref = await c.artifacts.put_bytes(key, payload, content_type="application/json")
    return proof, BlobPointer(
        key=ref.key, sha256=ref.sha256, size=ref.size, content_type=ref.content_type
    )
