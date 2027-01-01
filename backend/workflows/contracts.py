"""Small durable workflow contracts; media and evidence remain immutable artifacts."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from backend.core.models import EpisodeStatus, JobMode, StrictModel
from backend.storage.interface import revision_key, validate_key

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Revision = Annotated[int, Field(ge=1, le=9999)]


class Stage(StrEnum):
    M0 = "M0"
    M1 = "M1"
    M2 = "M2"
    M3 = "M3"
    M4 = "M4"
    M5 = "M5"
    M6 = "M6"
    M7 = "M7"

    @property
    def mode(self) -> JobMode:
        return JobMode.DRAFT if self in DRAFT_STAGES else JobMode.PRODUCE


STAGES = tuple(Stage)
DRAFT_STAGES = STAGES[:4]
PRODUCE_STAGES = STAGES[4:]

# Semantic roles, not file names or corpus-specific routing.
REQUIRED_OUTPUTS: dict[Stage, frozenset[str]] = {
    Stage.M0: frozenset({"input"}),
    Stage.M1: frozenset({"catalog", "compatibility"}),
    Stage.M2: frozenset({"evidence", "receipt_index"}),
    Stage.M3: frozenset({"script", "review"}),
    Stage.M4: frozenset({"storyboard"}),
    Stage.M5: frozenset({"narration_master", "measured_timeline"}),
    Stage.M6: frozenset({"asset_manifest"}),
    Stage.M7: frozenset({"video", "render_report"}),
}


class OwnerIdentity(StrictModel):
    tenant_id: UUID
    object_id: UUID

    @property
    def key(self) -> str:
        return f"{self.tenant_id}/{self.object_id}"


class EpisodeInput(StrictModel):
    question: str = Field(min_length=3, max_length=300)
    target_seconds: int = Field(default=90, ge=15, le=180)
    visual_style: Literal[0, 1, 2, 3] = 2
    preview_scale: Literal[0.25, 0.5, 1.0] = 0.5
    max_images: int = Field(default=17, ge=1, le=60)
    mode: Literal["demo", "live"] = "demo"
    draft_paid_authorized: bool = False

    @field_validator("question")
    @classmethod
    def _question(cls, value: str) -> str:
        if len(value.strip()) < 3:
            raise ValueError("Question must be at least 3 non-whitespace characters")
        return value.strip()

    @model_validator(mode="after")
    def _paid_mode(self) -> EpisodeInput:
        if self.draft_paid_authorized != (self.mode == "live"):
            raise ValueError("Live draft requires explicit paid authorization; demo is free")
        if self.mode == "live" and self.preview_scale == 0.25:
            raise ValueError("Quarter-resolution is for explicitly labelled demo only")
        return self


class BlobPointer(StrictModel):
    key: str
    sha256: Sha256
    size: int = Field(ge=1)
    content_type: str = Field(min_length=1, max_length=128)

    @field_validator("key")
    @classmethod
    def _key(cls, value: str) -> str:
        return validate_key(value)


class StageManifest(StrictModel):
    schema_version: Literal[1] = 1
    episode_id: UUID
    revision: Revision
    run_id: UUID
    stage: Stage
    attempt: int = Field(default=1, ge=1, le=9999)
    status: Literal["ready", "needs_review", "failed"] = "ready"
    review_reason: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,99}$")
    failure_reason: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,99}$")
    inputs: dict[Stage, BlobPointer] = Field(default_factory=dict)
    outputs: dict[str, BlobPointer] = Field(min_length=1)
    warnings: list[str] = Field(default_factory=list, max_length=100)

    @property
    def key(self) -> str:
        return revision_key(
            str(self.episode_id),
            self.revision,
            "stage-manifests",
            self.stage.value,
            str(self.run_id),
            f"{self.attempt:04d}.json",
        )

    @model_validator(mode="after")
    def _owned_complete(self) -> StageManifest:
        required = REQUIRED_OUTPUTS[self.stage]
        if self.status == "needs_review":
            if self.stage not in {Stage.M2, Stage.M3} or not self.review_reason:
                raise ValueError("Only M2/M3 may publish a bounded review outcome with a reason")
            if self.stage == Stage.M3:
                required = frozenset({"review"})
        elif self.status == "failed":
            if not self.failure_reason or self.review_reason is not None:
                raise ValueError("Failed manifest requires a failure reason")
            required = frozenset({"diagnostic"})
        elif self.review_reason is not None or self.failure_reason is not None:
            raise ValueError("Ready stage cannot have a diagnostic reason")
        if self.status != "failed" and self.failure_reason is not None:
            raise ValueError("Only failed manifest can have a failure reason")
        missing = required - self.outputs.keys()
        if missing:
            raise ValueError(f"Missing required outputs for {self.stage}: {sorted(missing)}")
        for role in required:
            expected_type = {"narration_master": "audio/wav", "video": "video/mp4"}.get(
                role, "application/json"
            )
            if self.outputs[role].content_type != expected_type:
                raise ValueError(
                    f"Wrong media type for required role {role}: expected {expected_type}"
                )
        expected = set(STAGES[: STAGES.index(self.stage)])
        if self.inputs.keys() != expected:
            raise ValueError("Manifest must reference exactly all preceding stages")
        prefix = revision_key(str(self.episode_id), self.revision) + "/"
        for pointer in (*self.inputs.values(), *self.outputs.values()):
            if not pointer.key.startswith(prefix):
                raise ValueError("Artifact belongs to another episode or revision")
        if len({x.key for x in self.outputs.values()}) != len(self.outputs):
            raise ValueError("Output roles must identify distinct artifacts")
        if any(x.key == self.key for x in self.outputs.values()):
            raise ValueError("Manifest cannot contain itself")
        if any(x.key.startswith(prefix + "stage-manifests/") for x in self.outputs.values()):
            raise ValueError("Stage manifests cannot be outputs")
        return self


class RunPhase(StrEnum):
    RESERVED = "reserved"
    START_UNKNOWN = "start_unknown"
    CLAIMED = "claimed"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    NEEDS_REVIEW = "needs_review"


class WorkflowRun(StrictModel):
    run_id: UUID
    mode: JobMode
    phase: RunPhase = RunPhase.RESERVED
    created_at: datetime
    claim_id: UUID | None = None
    execution_ref: str | None = Field(default=None, min_length=1, max_length=512)
    launch_recorded_at: datetime | None = None
    operation_ref: str | None = Field(default=None, min_length=1, max_length=1024)


class AutonomousDemoBinding(StrictModel):
    """Internal-only scheduling provenance; never accepted by public EpisodeInput."""

    policy_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    local_day: date
    attempt: int = Field(ge=1, le=2)
    dry_run: Literal[True] = True

    @property
    def request_key(self) -> str:
        return f"daily-demo-{self.policy_id}-{self.local_day.isoformat()}-{self.attempt}"


class AutonomousLiveBinding(StrictModel):
    """Dedicated internal schedule mode; cannot be supplied through public EpisodeInput."""

    policy_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    local_day: date
    attempt: int = Field(ge=1, le=2)
    policy_sha256: Sha256

    @property
    def request_key(self) -> str:
        return f"daily-live-{self.policy_id}-{self.local_day.isoformat()}-{self.attempt}"


class Approval(StrictModel):
    owner: OwnerIdentity
    revision: Revision
    script: BlobPointer
    draft_manifest: BlobPointer
    approved_at: datetime
    authorize_paid_calls: bool
    source: Literal["human", "machine_offline", "machine_live"] = "human"
    review_proof: BlobPointer | None = None

    @model_validator(mode="after")
    def _machine_proof(self) -> Approval:
        if self.source == "machine_offline":
            if self.authorize_paid_calls or self.review_proof is None:
                raise ValueError("Offline machine approval requires review proof and no paid calls")
        elif self.source == "machine_live":
            if not self.authorize_paid_calls or self.review_proof is None:
                raise ValueError("Live machine approval requires review proof and paid permission")
        elif self.review_proof is not None:
            raise ValueError("Human approval must not carry an autonomous review proof")
        return self


class EpisodeState(StrictModel):
    schema_version: Literal[1] = 1
    episode_id: UUID
    owner: OwnerIdentity
    input: EpisodeInput
    revision: Revision = 1
    created_at: datetime
    updated_at: datetime
    status: EpisodeStatus
    next_stage: Stage | None = Stage.M0
    active_run_id: UUID
    runs: dict[UUID, WorkflowRun]
    stage_manifests: dict[Stage, BlobPointer] = Field(default_factory=dict)
    review_manifest: BlobPointer | None = None
    failure_manifest: BlobPointer | None = None
    candidate_script: BlobPointer | None = None
    approval: Approval | None = None
    autonomous_demo: AutonomousDemoBinding | None = None
    autonomous_live: AutonomousLiveBinding | None = None
    safe_error: str | None = None

    @model_validator(mode="after")
    def _autonomous_integrity(self) -> EpisodeState:
        if self.autonomous_demo is not None and self.autonomous_live is not None:
            raise ValueError("Cannot combine autonomous modes")
        if self.autonomous_live is not None:
            if self.input.mode != "live" or not self.input.draft_paid_authorized:
                raise ValueError("Live autonomous binding requires paid live input")
            if self.approval is not None and self.approval.source != "machine_live":
                raise ValueError("Autonomous live cannot use human approval provenance")
        elif self.autonomous_demo is not None:
            if self.input.mode != "demo" or self.input.draft_paid_authorized:
                raise ValueError("Autonomous offline binding cannot authorize live input")
            if self.approval is not None and self.approval.source != "machine_offline":
                raise ValueError("Autonomous demo cannot use human approval provenance")
        elif self.approval is not None and self.approval.source != "human":
            raise ValueError("Machine approval requires explicit offline binding")
        return self

    @property
    def active_run(self) -> WorkflowRun:
        return self.runs[self.active_run_id]
