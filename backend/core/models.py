"""Typed contracts shared by API, job and providers (docs/architecture 00–06).

Models that validate LLM output use ``extra="forbid"`` so unexpected fields are rejected
instead of silently ignored.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SEGMENT_ID = re.compile(r"^seg\d{2}$")
SCENE_ID = re.compile(r"^scene\d{2}$")
EVIDENCE_ID = re.compile(r"^E\d{2,3}$")
RECEIPT_ID = re.compile(r"^R\d{2,3}$")

# Search selectors accepted by search_canon's `text` argument (live tools/list, 24 Dec 2026).
SUPPORTED_CORPORA: dict[str, str] = {
    "vedas": "Vedic Saṃhitās",
    "upan": "Principal Upanishads",
    "bhagavad-gita": "Bhagavad Gita",
    "mbh": "Mahabharata",
    "ramayana": "Valmiki Ramayana",
    "trika": "Kashmir Shaivism (Trika)",
    "ashta": "Ashtavakra Gita",
    "devi": "Devi Mahatmya",
    "yoga": "Yoga Sutras",
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class JobMode(StrEnum):
    DRAFT = "draft"
    PRODUCE = "produce"


class EpisodeStatus(StrEnum):
    DRAFT_REQUESTED = "draft_requested"
    STARTING_DRAFT = "starting_draft"
    RESEARCHING = "researching"
    SCRIPTING = "scripting"
    REVIEWING = "reviewing"
    AWAITING_APPROVAL = "awaiting_approval"
    NEEDS_REVIEW = "needs_review"
    PRODUCTION_REQUESTED = "production_requested"
    STARTING_PRODUCTION = "starting_production"
    PRODUCING = "producing"
    RENDERING = "rendering"
    VERIFYING = "verifying"
    COMPLETE = "complete"
    START_UNKNOWN = "start_unknown"
    FAILED = "failed"


# --- Draft: planning and research -------------------------------------------------------


class ResearchPlan(StrictModel):
    class ResearchQuestion(StrictModel):
        id: str = Field(
            pattern=r"^rq\d{2}$",
            description="Stable objective id, ordered by sequence (rq01, rq02, ...).",
        )
        objective: str = Field(
            min_length=8,
            max_length=400,
            description="One distinct research objective that helps answer the topic.",
        )

    topic: str = Field(
        min_length=3,
        max_length=300,
        description="Original user question/topic, preserved faithfully.",
    )
    angle: str = Field(
        min_length=3,
        max_length=500,
        description="Specific perspective for this episode without changing the user intent.",
    )
    audience: str = Field(
        min_length=2,
        max_length=200,
        description="Target audience profile for downstream scriptwriting.",
    )
    target_seconds: int = Field(
        ge=15, le=600, description="Target episode duration in seconds (owner-controlled budget)."
    )
    research_questions: list[ResearchQuestion] = Field(
        min_length=1,
        max_length=8,
        description="Ordered, distinct research objectives with stable IDs.",
    )

    @field_validator("research_questions")
    @classmethod
    def _unique_question_ids(cls, value: list[ResearchQuestion]) -> list[ResearchQuestion]:
        ids = [q.id for q in value]
        if len(ids) != len(set(ids)):
            raise ValueError("Research question IDs must be unique")
        return value


class ToolReceipt(BaseModel):
    """Index entry for one MCP tool call. The raw response bytes live in receipts/Rxx.json."""

    receipt_id: Annotated[str, Field(pattern=RECEIPT_ID.pattern)]
    tool_name: str
    arguments: dict[str, object]
    mcp_message_id: int
    llm_call_id: str | None = None
    retrieved_at: str
    result_blob: str
    content_sha256: str
    content_type: str = "application/json"
    success: bool
    is_tool_error: bool = False
    latency_ms: int | None = None


class EvidenceRecord(StrictModel):
    """Built by Python from a get_verse receipt's structuredContent (06 B3), never by the LLM."""

    evidence_id: Annotated[str, Field(pattern=EVIDENCE_ID.pattern)]
    receipt_id: Annotated[str, Field(pattern=RECEIPT_ID.pattern)]
    work: str
    locus: str
    source_url: str
    original_text: str | None = None
    original_text_iast: str | None = None
    original_text_source: str | None = None
    original_text_license: str | None = None
    english_translation: str | None = None
    translator: str | None = None
    translation_license: str | None = None
    translation_alignment: Literal["verse"] | None = None
    translation_status: str | None = None
    speaker: str | None = None
    context: str | None = None
    interpretation: str | None = None
    verification_status: Literal["verified_quote", "verified_locus_only"]

    @model_validator(mode="after")
    def _translation_requires_attribution(self) -> EvidenceRecord:
        if self.english_translation and not (
            self.translator and self.translation_license and self.translation_alignment == "verse"
        ):
            raise ValueError("A verse translation needs translator, licence and verse alignment")
        if self.original_text and not (self.original_text_source and self.original_text_license):
            raise ValueError("Original text needs its source and licence")
        if self.verification_status == "verified_quote" and not (
            self.original_text or self.english_translation
        ):
            raise ValueError("verified_quote requires attributable quoted text from the receipt")
        return self


# --- Draft: script and review -----------------------------------------------------------


class ScriptSegment(StrictModel):
    id: Annotated[str, Field(pattern=SEGMENT_ID.pattern)]
    kind: Literal["hook", "context", "explanation", "quote", "illustration", "closing"]
    narration: str = Field(min_length=1, max_length=1200)
    evidence_ids: list[Annotated[str, Field(pattern=EVIDENCE_ID.pattern)]] = Field(
        default_factory=list
    )


class Script(StrictModel):
    script_revision: int = Field(ge=1)
    title: str = Field(min_length=3, max_length=120)
    description: str = Field(default="", max_length=5000)
    target_seconds: int = Field(ge=15, le=600)
    segments: list[ScriptSegment] = Field(min_length=1, max_length=40)

    @field_validator("segments")
    @classmethod
    def _unique_ids(cls, value: list[ScriptSegment]) -> list[ScriptSegment]:
        ids = [s.id for s in value]
        if len(ids) != len(set(ids)):
            raise ValueError("Segment IDs must be unique")
        return value


class ReviewFinding(StrictModel):
    segment_id: str | None
    severity: Literal["blocker", "major", "minor"]
    category: Literal["unsupported_claim", "citation", "quote", "context", "style", "other"]
    message: str
    repair: Literal["research", "rewrite", "none"]


class Review(StrictModel):
    passed: bool
    findings: list[ReviewFinding] = Field(default_factory=list)


# --- Produce: storyboard and timeline ---------------------------------------------------


class Motion(StrictModel):
    type: Literal["static", "slow_zoom_in", "slow_zoom_out", "slow_pan_left", "slow_pan_right"] = (
        "static"
    )
    start_zoom: float = Field(default=1.0, ge=1.0, le=1.2)
    end_zoom: float = Field(default=1.0, ge=1.0, le=1.2)


class Overlay(StrictModel):
    label: str = Field(max_length=80)
    evidence_id: Annotated[str, Field(pattern=EVIDENCE_ID.pattern)]


class StoryboardScene(StrictModel):
    scene_id: Annotated[str, Field(pattern=SCENE_ID.pattern)]
    script_segment_id: Annotated[str, Field(pattern=SEGMENT_ID.pattern)]
    narration: str
    image_prompt: str = Field(min_length=5, max_length=1500)
    media_type: Literal["image", "animated_clip"] = "image"
    motion: Motion = Field(default_factory=Motion)
    animation_prompt: str | None = Field(default=None, max_length=1000)
    overlay: Overlay | None = None
    evidence_ids: list[Annotated[str, Field(pattern=EVIDENCE_ID.pattern)]] = Field(
        default_factory=list
    )


class Storyboard(StrictModel):
    schema_version: Literal[1] = 1
    approved_script_revision: int = Field(ge=1)
    style: str = Field(min_length=5, max_length=1000)
    scenes: list[StoryboardScene] = Field(min_length=1, max_length=40)


class TimelineScene(BaseModel):
    scene_id: str
    audio: str
    visual: str
    audio_sample_rate_hz: int
    audio_samples: int
    start_sample: int
    end_sample: int
    start_ms: int
    duration_ms: int
    start_frame: int
    frame_count: int
    visual_strategy: str
    caption_source: Literal["tts_word_boundaries", "estimated"]


class Timeline(BaseModel):
    width: int = 1920
    height: int = 1080
    fps: int = 24
    audio_sample_rate_hz: int = 48000
    scenes: list[TimelineScene]
    total_samples: int
    total_frames: int
    total_duration_ms: int


# --- API contracts ------------------------------------------------------------------------


class CreateEpisodeRequest(StrictModel):
    question: str | None = Field(default=None, max_length=500)
    target_seconds: int = Field(default=75, ge=15, le=600)
    channel_profile: str = Field(default="default-in-philosophy", pattern=r"^[a-z0-9-]{1,64}$")
    corpus_constraints: list[
        Annotated[str, Field(json_schema_extra={"enum": list(SUPPORTED_CORPORA)})]
    ] = Field(default_factory=list, max_length=9)
    tradition_constraints: list[str] = Field(default_factory=list, max_length=6)
    allow_animation: bool = False
    max_animated_scenes: int = Field(default=0, ge=0, le=4)
    idempotency_key: str | None = Field(default=None, max_length=64)

    @field_validator("corpus_constraints")
    @classmethod
    def _supported_constraints_only(cls, value: list[str]) -> list[str]:
        unknown = [c for c in value if c not in SUPPORTED_CORPORA]
        if unknown:
            raise ValueError(f"Unsupported corpus constraints: {unknown}")
        return value


class EpisodeLaunchResponse(BaseModel):
    episode_id: str
    run_id: str
    revision: int
    status: EpisodeStatus
    status_url: str


class ApproveRequest(StrictModel):
    revision: int = Field(ge=1)
    # Hash of the exact stored bytes of draft_manifest.json (06 B6).
    draft_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    allow_animation: bool = False
    max_animated_scenes: int = Field(default=0, ge=0, le=4)
