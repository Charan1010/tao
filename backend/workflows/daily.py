"""Offline-only daily planning contract. No provider, dispatch or publication calls."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.storage.workflow_state import StateConflict, StateNotFound, VersionConflict

IST = ZoneInfo("Asia/Kolkata")


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DailyTopic(FrozenModel):
    question: str = Field(min_length=8, max_length=300)
    theme: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,49}$")
    corpus_hint: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,49}$")

    @field_validator("question")
    @classmethod
    def clean_question(cls, value: str) -> str:
        value = " ".join(value.split())
        if len(value) < 8 or not value.endswith("?"):
            raise ValueError("Daily topic must be a specific question")
        return value

    @property
    def fingerprint(self) -> str:
        text = unicodedata.normalize("NFKC", self.question).casefold()
        text = " ".join(re.findall(r"[^\W_]+", text))
        return hashlib.sha256(text.encode()).hexdigest()


class DailyPhase(StrEnum):
    PLANNED = "planned"
    SIMULATED = "simulated"
    SKIPPED = "skipped"


class DailyState(FrozenModel):
    # Explicitly offline namespace: this record cannot authorize a live episode.
    policy_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    local_day: date
    topic: DailyTopic | None
    phase: DailyPhase
    created_at: datetime
    completed_at: datetime | None = None
    reason: str | None = None
    dry_run: bool = True

    @model_validator(mode="after")
    def check_state(self) -> DailyState:
        if not self.dry_run:
            raise ValueError("Phase 1 cannot authorize any live action")
        if self.created_at.tzinfo is None or (
            self.completed_at is not None and self.completed_at.tzinfo is None
        ):
            raise ValueError("Daily timestamps must be timezone-aware")
        if self.completed_at is not None and self.completed_at < self.created_at:
            raise ValueError("Completion cannot precede reservation")
        if self.phase == DailyPhase.PLANNED and (
            self.topic is None or self.completed_at is not None or self.reason is not None
        ):
            raise ValueError("Planned state requires a reserved topic")
        if self.phase == DailyPhase.SIMULATED and (
            self.topic is None or self.completed_at is None or self.reason is not None
        ):
            raise ValueError("Simulation requires topic and completion")
        if self.phase == DailyPhase.SKIPPED and (
            self.topic is not None
            or self.completed_at is None
            or self.reason != "no_distinct_topic"
        ):
            raise ValueError("Skipped state requires explicit reason and no topic")
        return self

    @property
    def key(self) -> tuple[str, date]:
        return self.policy_id, self.local_day


@dataclass(frozen=True)
class DailySnapshot:
    state: DailyState
    version: str


@dataclass(frozen=True)
class DailyCreate:
    snapshot: DailySnapshot
    created: bool


class DailyStore(Protocol):
    async def create(self, state: DailyState) -> DailyCreate: ...
    async def read(self, policy_id: str, local_day: date) -> DailySnapshot: ...
    async def recent(self, policy_id: str, before: date, *, days: int) -> list[DailyState]: ...
    async def compare_exchange(
        self, snapshot: DailySnapshot, state: DailyState
    ) -> DailySnapshot: ...


def validate_transition(snapshot: DailySnapshot, state: DailyState) -> None:
    """Only completion of an offline plan is allowed; nothing changes the frozen topic."""
    previous = snapshot.state
    DailyState.model_validate(state.model_dump())
    if (
        previous.phase != DailyPhase.PLANNED
        or state.phase != DailyPhase.SIMULATED
        or state.key != previous.key
        or state.topic != previous.topic
        or state.created_at != previous.created_at
        or state.dry_run != previous.dry_run
    ):
        raise StateConflict("Invalid daily transition or changed immutable reservation")


def local_day(now: datetime) -> date:
    if now.tzinfo is None:
        raise ValueError("Scheduled invocation needs a timezone-aware timestamp")
    return now.astimezone(IST).date()


# These are question prompts, not facts, citations or verified answers.
DEFAULT_TOPICS = (
    DailyTopic(
        question="How can we act well when the outcome is uncertain?",
        theme="uncertainty",
        corpus_hint="gita",
    ),
    DailyTopic(
        question="How do we distinguish a passing desire from a worthwhile choice?",
        theme="choice",
        corpus_hint="katha",
    ),
    DailyTopic(
        question="What changes when we observe a restless mind before reacting?",
        theme="attention",
        corpus_hint="yoga",
    ),
    DailyTopic(
        question="What does a sense of order mean in early Vedic thought?",
        theme="order",
        corpus_hint="vedas",
    ),
    DailyTopic(
        question="Can commitment to a task coexist with letting go of its result?",
        theme="action",
        corpus_hint="gita",
    ),
    DailyTopic(
        question="What does it mean to choose a lasting good over immediate pleasure?",
        theme="discernment",
        corpus_hint="katha",
    ),
)


class TopicSelector(Protocol):
    def select(self, day: date, recent: list[DailyState]) -> DailyTopic | None: ...


@dataclass(frozen=True)
class RotatingTopicSelector:
    """Deterministic exact normalized dedupe + least-recent theme/corpus rotation.

    Semantic near-duplicate and source adequacy checks belong to later reviewed stages.
    """

    candidates: tuple[DailyTopic, ...] = DEFAULT_TOPICS

    def select(self, day: date, recent: list[DailyState]) -> DailyTopic | None:
        history = sorted(
            (s for s in recent if s.topic and s.local_day < day), key=lambda s: s.local_day
        )
        fingerprints = {s.topic.fingerprint for s in history if s.topic}
        themes = {s.topic.theme for s in history[-2:] if s.topic}
        corpora = {s.topic.corpus_hint for s in history[-1:] if s.topic}
        # Stable date-derived tie-break. Avoid repeating a theme/corpus where alternatives exist.
        viable = [t for t in self.candidates if t.fingerprint not in fingerprints]
        if not viable:
            return None
        return min(
            viable,
            key=lambda t: (
                t.theme in themes,
                t.corpus_hint in corpora,
                hashlib.sha256(f"{day}:{t.fingerprint}".encode()).digest(),
            ),
        )


@dataclass(frozen=True)
class DryRunResult:
    snapshot: DailySnapshot
    created: bool


class DailyDryRun:
    """Reserve the day's topic and complete a dry-run without billing or job dispatch."""

    def __init__(self, store: DailyStore, selector: TopicSelector) -> None:
        self.store, self.selector = store, selector

    async def run(self, policy_id: str, *, now: datetime | None = None) -> DryRunResult:
        now = now or datetime.now(UTC)
        day = local_day(now)
        try:
            snapshot = await self.store.read(policy_id, day)
            created = False
        except StateNotFound:
            recent = await self.store.recent(policy_id, day, days=30)
            proposed = self.selector.select(day, recent)
            # The coordinator, not the selector, enforces exact dedupe.
            if proposed and any(
                s.topic and s.topic.fingerprint == proposed.fingerprint
                for s in recent
                if day - timedelta(days=30) <= s.local_day < day
            ):
                proposed = None
            result = await self.store.create(
                DailyState(
                    policy_id=policy_id,
                    local_day=day,
                    topic=proposed,
                    phase=DailyPhase.PLANNED if proposed else DailyPhase.SKIPPED,
                    created_at=now,
                    completed_at=None if proposed else now,
                    reason=None if proposed else "no_distinct_topic",
                )
            )
            snapshot, created = result.snapshot, result.created
        if snapshot.state.phase != DailyPhase.PLANNED:
            return DryRunResult(snapshot, created)
        # A crash after reservation resumes the frozen topic. CAS ensures only one completion.
        completed = snapshot.state.model_copy(
            update={
                "phase": DailyPhase.SIMULATED,
                "completed_at": max(now, snapshot.state.created_at),
            }
        )
        try:
            snapshot = await self.store.compare_exchange(snapshot, completed)
        except VersionConflict:
            snapshot = await self.store.read(policy_id, day)
            if snapshot.state.phase != DailyPhase.SIMULATED:
                raise StateConflict("Daily simulation completion not confirmed") from None
        return DryRunResult(snapshot, created)
