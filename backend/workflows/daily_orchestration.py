"""Persisted offline rehearsal of the intended daily driver. Live activation is impossible."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field, model_validator

from backend.core.models import EpisodeStatus
from backend.storage.interface import sha256_hex
from backend.storage.workflow_state import StateConflict, VersionConflict
from backend.workflows.contracts import (
    AutonomousDemoBinding,
    EpisodeInput,
    EpisodeState,
    OwnerIdentity,
    Stage,
)
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.daily import DailyTopic, FrozenModel
from backend.workflows.daily_approval import IndependentJudge


class ScheduledPolicy(FrozenModel):
    policy_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    owner: OwnerIdentity
    instagram_account_id: str = Field(pattern=r"^\d{1,40}$")
    instagram_username: Literal["tao_sutradhara"] = "tao_sutradhara"
    target_seconds: int = Field(default=45, ge=15, le=75)
    max_images: int = Field(default=8, ge=1, le=10)
    enabled: bool = False
    # Live reservations and publication gates are not yet implemented.
    authorize_live: Literal[False] = False
    authorize_publication: Literal[False] = False


class Phase(StrEnum):
    SEED_PENDING = "seed_pending"
    PLANNED = "planned"
    DRAFT_PENDING = "draft_pending"
    REVIEW_PENDING = "review_pending"
    PRODUCE_PENDING = "produce_pending"
    PUBLICATION_BLOCKED = "publication_blocked"
    FAILED = "failed"
    UNCERTAIN_SEED = "uncertain_seed"
    SKIPPED = "skipped"


TERMINAL = {Phase.PUBLICATION_BLOCKED, Phase.FAILED, Phase.UNCERTAIN_SEED, Phase.SKIPPED}


class DailyExecution(FrozenModel):
    policy: ScheduledPolicy
    local_day: date
    phase: Phase = Phase.SEED_PENDING
    topic: DailyTopic | None = None
    attempt: int = Field(default=1, ge=1, le=2)
    episode_ids: tuple[UUID, ...] = Field(default=(), max_length=2)
    blocked_reason: str | None = None
    final_video_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @property
    def key(self) -> tuple[str, date]:
        return self.policy.policy_id, self.local_day

    @property
    def episode_id(self) -> UUID:
        if len(self.episode_ids) != self.attempt:
            raise StateConflict("Daily attempt has no reserved episode")
        return self.episode_ids[-1]

    @model_validator(mode="after")
    def consistent(self) -> DailyExecution:
        if len(set(self.episode_ids)) != len(self.episode_ids):
            raise ValueError("Duplicate daily episode IDs")
        if len(self.episode_ids) > self.attempt:
            raise ValueError("Episode history exceeds daily attempt")
        if self.phase in {
            Phase.DRAFT_PENDING,
            Phase.REVIEW_PENDING,
            Phase.PRODUCE_PENDING,
            Phase.PUBLICATION_BLOCKED,
        } and (self.topic is None or len(self.episode_ids) != self.attempt):
            raise ValueError("Dispatched daily attempt must have a topic and reserved episode")
        if self.phase == Phase.PLANNED and (
            self.topic is None or len(self.episode_ids) != self.attempt - 1
        ):
            raise ValueError("Planned daily attempt must have a topic and no current episode")
        if self.phase == Phase.SEED_PENDING and (self.topic is not None or self.episode_ids):
            raise ValueError("Seed pending cannot have an episode or topic")
        if (self.phase in TERMINAL) != bool(self.blocked_reason):
            raise ValueError("Terminal state requires explicit reason")
        if self.phase == Phase.PUBLICATION_BLOCKED and self.final_video_sha256 is None:
            raise ValueError("Final publication gate must identify the exact video")
        if self.phase != Phase.PUBLICATION_BLOCKED and self.final_video_sha256 is not None:
            raise ValueError("Only final publication gate records a video hash")
        return self


@dataclass(frozen=True)
class ExecutionSnapshot:
    state: DailyExecution
    version: int


class ExecutionStore(Protocol):
    async def create(self, state: DailyExecution) -> tuple[ExecutionSnapshot, bool]: ...
    async def read(self, policy_id: str, day: date) -> ExecutionSnapshot: ...
    async def recent(self, policy_id: str, day: date) -> list[DailyExecution]: ...
    async def compare_exchange(
        self, snapshot: ExecutionSnapshot, state: DailyExecution
    ) -> ExecutionSnapshot: ...


def _transition(previous: DailyExecution, current: DailyExecution) -> None:
    allowed = {
        Phase.SEED_PENDING: {Phase.PLANNED, Phase.UNCERTAIN_SEED, Phase.SKIPPED},
        Phase.PLANNED: {Phase.DRAFT_PENDING},
        Phase.DRAFT_PENDING: {Phase.REVIEW_PENDING, Phase.FAILED, Phase.PLANNED},
        Phase.REVIEW_PENDING: {Phase.PRODUCE_PENDING, Phase.FAILED},
        Phase.PRODUCE_PENDING: {Phase.PUBLICATION_BLOCKED, Phase.FAILED, Phase.PLANNED},
    }
    if (
        previous.policy != current.policy
        or previous.local_day != current.local_day
        or current.phase not in allowed.get(previous.phase, set())
        or (previous.topic is not None and previous.topic != current.topic)
    ):
        raise StateConflict("Daily execution changed immutable policy/topic or invalid phase")
    retry = current.phase == Phase.PLANNED and previous.phase != Phase.SEED_PENDING
    if current.attempt != previous.attempt + int(retry):
        raise StateConflict("Daily execution attempt counter is invalid")
    if current.phase == Phase.DRAFT_PENDING:
        if current.episode_ids[:-1] != previous.episode_ids:
            raise StateConflict("Daily attempt rewrote episode history")
    elif current.episode_ids != previous.episode_ids:
        raise StateConflict("Daily attempt rewrote episode history")


class LocalExecutionStore:
    """Separate SQLite rehearsal ledger. Azure execution-store CAS is a future integration gate."""

    def __init__(self, root: Path):
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "daily-execution-demo.sqlite3"
        with closing(self._db()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS daily_execution(
                policy TEXT, day TEXT, version INTEGER, payload TEXT, PRIMARY KEY(policy,day))""")

    def _db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _get(db, policy_id, day):
        row = db.execute(
            "SELECT * FROM daily_execution WHERE policy=? AND day=?",
            (policy_id, day.isoformat()),
        ).fetchone()
        if row is None:
            raise StateConflict("Missing daily execution")
        state = DailyExecution.model_validate_json(row["payload"])
        if state.key != (policy_id, day):
            raise StateConflict("Daily execution storage identity mismatch")
        return ExecutionSnapshot(state, row["version"])

    async def create(self, state: DailyExecution) -> tuple[ExecutionSnapshot, bool]:
        return await asyncio.to_thread(self._create, state)

    def _create(self, state):
        state = DailyExecution.model_validate(state.model_dump())
        if state.phase != Phase.SEED_PENDING:
            raise StateConflict("Daily execution must first reserve a seed")
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "INSERT OR IGNORE INTO daily_execution VALUES(?,?,1,?)",
                (state.policy.policy_id, state.local_day.isoformat(), state.model_dump_json()),
            )
            saved = self._get(db, *state.key)
            if saved.state.policy != state.policy:
                raise StateConflict("Daily execution policy changed after reservation")
            return saved, row.rowcount == 1

    async def read(self, policy_id, day):
        return await asyncio.to_thread(self._read, policy_id, day)

    def _read(self, policy_id, day):
        with closing(self._db()) as db:
            return self._get(db, policy_id, day)

    async def recent(self, policy_id: str, day: date) -> list[DailyExecution]:
        return await asyncio.to_thread(self._recent, policy_id, day)

    def _recent(self, policy_id: str, day: date) -> list[DailyExecution]:
        with closing(self._db()) as db:
            rows = db.execute(
                "SELECT payload FROM daily_execution WHERE policy=? AND day>=? AND day<? "
                "ORDER BY day",
                (policy_id, (day - timedelta(days=30)).isoformat(), day.isoformat()),
            )
            return [DailyExecution.model_validate_json(row["payload"]) for row in rows]

    async def compare_exchange(self, snapshot, state):
        return await asyncio.to_thread(self._cas, snapshot, state)

    def _cas(self, snapshot, state):
        state = DailyExecution.model_validate(state.model_dump())
        _transition(snapshot.state, state)
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self._get(db, *state.key) != snapshot:
                raise VersionConflict("Daily execution changed")
            updated = db.execute(
                "UPDATE daily_execution SET version=?,payload=? "
                "WHERE policy=? AND day=? AND version=?",
                (
                    snapshot.version + 1,
                    state.model_dump_json(),
                    state.policy.policy_id,
                    state.local_day.isoformat(),
                    snapshot.version,
                ),
            )
            if updated.rowcount != 1:
                raise VersionConflict("Daily execution changed")
            return ExecutionSnapshot(state, snapshot.version + 1)


class SeedSource(Protocol):
    offline_only: Literal[True]

    async def seed(self, day: date, history: list[DailyExecution]) -> DailyTopic: ...


class DemoDispatcher(Protocol):
    """Injected offline executor only. Real AzureJobStarter is not accepted by this prototype."""

    offline_only: Literal[True]

    async def draft(self, state: EpisodeState) -> None: ...
    async def produce(self, state: EpisodeState) -> None: ...


class DailyDemoDriver:
    def __init__(
        self,
        store: ExecutionStore,
        coordinator: WorkflowCoordinator,
        seed: SeedSource,
        dispatcher: DemoDispatcher,
        judge: IndependentJudge,
    ):
        self.store, self.c = store, coordinator
        self.seed, self.dispatcher, self.judge = seed, dispatcher, judge

    async def _save(self, snapshot: ExecutionSnapshot, **updates) -> ExecutionSnapshot:
        return await self.store.compare_exchange(
            snapshot, snapshot.state.model_copy(update=updates)
        )

    async def run(self, policy: ScheduledPolicy, day: date) -> DailyExecution:
        policy = ScheduledPolicy.model_validate(policy.model_dump())
        if not policy.enabled or not self.c.autonomous_demo_enabled:
            raise StateConflict("Daily orchestration disabled")
        if not all(
            getattr(adapter, "offline_only", False) is True
            for adapter in (self.seed, self.dispatcher, self.judge)
        ):
            raise StateConflict("Non-offline daily execution adapters are disabled")
        saved, created = await self.store.create(DailyExecution(policy=policy, local_day=day))
        try:
            if created:
                try:
                    history = await self.store.recent(policy.policy_id, day)
                    topic = DailyTopic.model_validate(
                        (await self.seed.seed(day, history)).model_dump()
                    )
                except Exception:
                    return (
                        await self._save(
                            saved, phase=Phase.UNCERTAIN_SEED, blocked_reason="seed_not_confirmed"
                        )
                    ).state
                if any(
                    prior.topic and prior.topic.fingerprint == topic.fingerprint
                    for prior in history
                ):
                    return (
                        await self._save(
                            saved, phase=Phase.SKIPPED, blocked_reason="duplicate_recent_topic"
                        )
                    ).state
                saved = await self._save(saved, phase=Phase.PLANNED, topic=topic)
            # A seed owner that crashed after reserve is not allowed to request another seed.
            for _ in range(12):
                row = saved.state
                if row.phase in TERMINAL or row.phase == Phase.SEED_PENDING:
                    return row
                if row.phase == Phase.PLANNED:
                    assert row.topic is not None
                    binding = AutonomousDemoBinding(
                        policy_id=policy.policy_id, local_day=day, attempt=row.attempt
                    )
                    reservation = await self.c.reserve_autonomous_demo(
                        policy.owner,
                        EpisodeInput(
                            question=row.topic.question,
                            target_seconds=policy.target_seconds,
                            max_images=policy.max_images,
                            mode="demo",
                        ),
                        binding,
                    )
                    # Reserve durable daily ownership *before* dispatch. A CAS loser never starts.
                    saved = await self._save(
                        saved,
                        phase=Phase.DRAFT_PENDING,
                        episode_ids=(*row.episode_ids, reservation.state.episode_id),
                    )
                    try:
                        await self.dispatcher.draft(reservation.state)
                    except Exception:
                        # Unknown invocation; never call draft again from DRAFT_PENDING.
                        return saved.state
                    continue
                episode = await self.c.read_owned(row.episode_id, policy.owner)
                if episode.input.mode != "demo" or episode.autonomous_demo is None:
                    raise StateConflict(
                        "Daily driver cannot dispatch or approve a live/manual episode"
                    )
                if episode.autonomous_demo != AutonomousDemoBinding(
                    policy_id=policy.policy_id, local_day=day, attempt=row.attempt
                ):
                    raise StateConflict("Daily episode binding mismatch")
                if episode.status in {EpisodeStatus.FAILED, EpisodeStatus.NEEDS_REVIEW}:
                    # Only this proven rejection can retry. Generic worker/provider errors may
                    # conceal billed work or unresolved quality and must remain blocked.
                    if (
                        row.phase in {Phase.DRAFT_PENDING, Phase.PRODUCE_PENDING}
                        and episode.status == EpisodeStatus.FAILED
                        and episode.safe_error == "job_start_rejected"
                        and row.attempt == 1
                    ):
                        saved = await self._save(saved, phase=Phase.PLANNED, attempt=2)
                        continue
                    return (
                        await self._save(
                            saved, phase=Phase.FAILED, blocked_reason="generation_or_review_failed"
                        )
                    ).state
                if (
                    row.phase == Phase.DRAFT_PENDING
                    and episode.status == EpisodeStatus.AWAITING_APPROVAL
                ):
                    saved = await self._save(saved, phase=Phase.REVIEW_PENDING)
                    try:
                        await self.c.approve_autonomous_demo(
                            row.episode_id, policy.owner, self.judge
                        )
                    except StateConflict:
                        # A deterministic or judge rejection must never launch production.
                        return (
                            await self._save(
                                saved,
                                phase=Phase.FAILED,
                                blocked_reason="machine_review_not_confirmed",
                            )
                        ).state
                    continue
                if (
                    row.phase == Phase.REVIEW_PENDING
                    and episode.status == EpisodeStatus.STARTING_PRODUCTION
                ):
                    if episode.approval is None or episode.approval.source != "machine_offline":
                        raise StateConflict(
                            "Daily production requires exact machine review approval"
                        )
                    saved = await self._save(saved, phase=Phase.PRODUCE_PENDING)
                    try:
                        await self.dispatcher.produce(episode)
                    except Exception:
                        return saved.state
                    continue
                if row.phase == Phase.PRODUCE_PENDING and episode.status == EpisodeStatus.COMPLETE:
                    # Publication gate: verify actual M7 bytes, but demo can never publish.
                    manifest = await self.c.read_manifest(episode, Stage.M7, verify_outputs=True)
                    video = manifest.outputs["video"]
                    if sha256_hex(await self.c.artifacts.get_bytes(video.key)) != video.sha256:
                        raise StateConflict("Daily final artifact hash mismatch")
                    return (
                        await self._save(
                            saved,
                            phase=Phase.PUBLICATION_BLOCKED,
                            blocked_reason="synthetic_demo_never_publish",
                            final_video_sha256=video.sha256,
                        )
                    ).state
                # Reserved/claimed/unknown phase remains pending; no blind dispatch/review repeat.
                return row
            raise StateConflict("Daily orchestration transition bound reached")
        except VersionConflict:
            return (await self.store.read(policy.policy_id, day)).state
