"""Dry-run autonomous review proofs, never permission to start or publish a live job."""

from __future__ import annotations

import json
from datetime import date
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field, ValidationError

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
from backend.workflows.contracts import BlobPointer, OwnerIdentity, Sha256, Stage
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
    source: Literal["machine_offline"] = "machine_offline"
    result: Literal["passed_offline_review"] = "passed_offline_review"
    # This is review evidence, not an Approval or paid permission.
    dry_run: Literal[True] = True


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
    state = await c.read_owned(episode_id, owner)
    if state.input.mode != "demo" or state.status != EpisodeStatus.AWAITING_APPROVAL:
        raise StateConflict("Offline daily review requires an awaiting demo episode")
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
    # Any timeout/abstention is a failure, not an automatic pass.
    try:
        assessment = JudgeAssessment.model_validate((await judge.assess(request)).model_dump())
    except Exception as exc:
        raise StateConflict("Independent daily judge did not provide a valid verdict") from exc
    available = {
        item.evidence_id
        for item in rebuilt.evidence_candidates
        if item.verification_status == "verified_quote"
    }
    if (
        assessment.script_sha256 != request.script_sha256
        or assessment.context_sha256 != request.context_sha256
        or not set(assessment.evidence_ids) <= available
        or assessment.blocking_issues
        or min(
            assessment.source_alignment,
            assessment.hook_and_payoff,
            assessment.accessible_narrative,
            assessment.relevance,
        )
        < 4
    ):
        raise StateConflict(
            "Independent daily judge did not approve the exact source-backed script"
        )
    # Re-read after the independent check; a concurrent human approval cannot become machine proof.
    latest = await c.read_owned(episode_id, owner)
    if latest != state:
        raise StateConflict("Daily review lost the episode/state race")
    proof = MachineReviewProof(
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
    )
    payload = json_bytes(proof.model_dump(mode="json"))
    key = revision_key(
        str(episode_id), state.revision, "daily-review", f"{sha256_hex(payload)}.json"
    )
    ref = await c.artifacts.put_bytes(key, payload, content_type="application/json")
    return proof, BlobPointer(
        key=ref.key, sha256=ref.sha256, size=ref.size, content_type=ref.content_type
    )
