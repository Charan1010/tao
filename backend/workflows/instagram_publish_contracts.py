"""Immutable one-shot Instagram intent and authorization; no network or publishing here."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from backend.storage.interface import json_bytes, sha256_hex
from backend.workflows.contracts import BlobPointer, OwnerIdentity, Sha256
from backend.workflows.daily import IST, FrozenModel


class PublishIntent(FrozenModel):
    """Exact live output identity, computed by a trusted M7/M8 integration."""

    owner: OwnerIdentity
    policy_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    local_day: date
    episode_id: UUID
    revision: int = Field(ge=1, le=9999)
    account_id: str = Field(pattern=r"^\d{1,40}$")
    account_username: Literal["tao_sutradhara"] = "tao_sutradhara"
    mode: Literal["live"] = "live"
    script_sha256: Sha256
    approval_sha256: Sha256
    final_manifest_sha256: Sha256
    source_video: BlobPointer  # Exact final M7 source, including music output when present.
    derivative_proof_sha256: Sha256
    video: BlobPointer  # Exact conforming M8 derivative.
    metadata_sha256: Sha256
    semantic_review_sha256: Sha256
    caption_sha256: Sha256
    is_ai_generated: Literal[True] = True

    @model_validator(mode="after")
    def artifact_identity(self) -> PublishIntent:
        prefix = f"{self.episode_id}/revisions/{self.revision:04d}/"
        if (
            not self.source_video.key.startswith(prefix)
            or self.source_video.content_type != "video/mp4"
            or self.video.key != f"{prefix}m8-instagram/{self.video.sha256}.mp4"
            or self.video.content_type != "video/mp4"
            or self.source_video.key == self.video.key
        ):
            raise ValueError("Publication video or source belongs to another revision or format")
        if max(self.source_video.size, self.video.size) > 300_000_000:
            raise ValueError("Publication video exceeds limit")
        return self


class PublishPermit(FrozenModel):
    """Owner approval from a separately permissioned, read-only authorization source."""

    permit_id: UUID
    intent: PublishIntent
    approved_at: AwareDatetime
    expires_at: AwareDatetime
    approved_by: OwnerIdentity
    source: Literal["owner_one_shot", "owner_standing"] = "owner_one_shot"
    standing_grant_id: UUID | None = None
    standing_grant_sha256: Sha256 | None = None

    @model_validator(mode="after")
    def exact_approval(self) -> PublishPermit:
        if (
            self.approved_by != self.intent.owner
            or not self.approved_at < self.expires_at <= self.approved_at + timedelta(hours=24)
            or self.approved_at.astimezone(IST).date() != self.intent.local_day
        ):
            raise ValueError("Invalid owner publication permit")
        if self.source == "owner_standing":
            if (
                self.standing_grant_id is None
                or self.standing_grant_sha256 is None
                or self.permit_id != standing_permit_id(self.standing_grant_id, self.intent)
            ):
                raise ValueError("Standing permit must identify exact grant and candidate")
        elif self.standing_grant_id is not None or self.standing_grant_sha256 is not None:
            raise ValueError("One-shot permit must not claim standing authorization")
        return self

    def assert_current(self, intent: PublishIntent, now: datetime) -> None:
        if (
            self.intent != intent
            or now.tzinfo is None
            or not self.approved_at <= now.astimezone(UTC) < self.expires_at
            or now.astimezone(IST).date() != intent.local_day
        ):
            raise ValueError("No current exact publication permit")


class StandingPublicationGrant(FrozenModel):
    """Bounded owner-approved policy, not a human review of each candidate."""

    grant_id: UUID
    owner: OwnerIdentity
    approved_by: OwnerIdentity
    policy_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    generation_policy_sha256: Sha256
    account_id: str = Field(pattern=r"^\d{1,40}$")
    account_username: Literal["tao_sutradhara"] = "tao_sutradhara"
    approved_at: AwareDatetime
    starts_at: AwareDatetime
    expires_at: AwareDatetime
    max_daily_posts: Literal[1] = 1
    enabled: bool = False

    @model_validator(mode="after")
    def bounded(self) -> StandingPublicationGrant:
        if (
            self.owner != self.approved_by
            or not self.approved_at <= self.starts_at < self.expires_at
            or self.expires_at > self.starts_at + timedelta(days=31)
            or self.expires_at > self.approved_at + timedelta(days=31)
        ):
            raise ValueError("Standing publication requires bounded exact owner approval")
        return self

    @property
    def sha256(self) -> str:
        return sha256_hex(json_bytes(self.model_dump(mode="json")))


def standing_permit_id(grant_id: UUID, intent: PublishIntent) -> UUID:
    digest = sha256_hex(json_bytes(intent.model_dump(mode="json")))
    return uuid5(NAMESPACE_URL, f"tao-standing-publication-v1:{grant_id}:{digest}")


def derive_standing_permit(
    grant: StandingPublicationGrant,
    intent: PublishIntent,
    *,
    policy_sha256: str,
    now: datetime,
) -> PublishPermit:
    """Derive deterministic exact-output authority from a verified standing grant.

    The approved_at of the derived permit is the daily window admission time,
    NOT a representation that the owner personally reviewed this video.
    """
    grant = StandingPublicationGrant.model_validate(grant.model_dump())
    intent = PublishIntent.model_validate(intent.model_dump())
    if (
        not grant.enabled
        or now.tzinfo is None
        or not grant.starts_at <= now < grant.expires_at
        or intent.local_day != now.astimezone(IST).date()
        or grant.owner != intent.owner
        or grant.policy_id != intent.policy_id
        or grant.generation_policy_sha256 != policy_sha256
        or grant.account_id != intent.account_id
        or grant.account_username != intent.account_username
    ):
        raise ValueError("Standing publication grant not current or exact")
    day_start = datetime.combine(intent.local_day, time.min, tzinfo=IST).astimezone(UTC)
    day_end = day_start + timedelta(days=1)
    permit = PublishPermit(
        permit_id=standing_permit_id(grant.grant_id, intent),
        intent=intent,
        approved_by=grant.owner,
        approved_at=max(grant.starts_at.astimezone(UTC), day_start),
        expires_at=min(grant.expires_at.astimezone(UTC), day_end),
        source="owner_standing",
        standing_grant_id=grant.grant_id,
        standing_grant_sha256=grant.sha256,
    )
    permit.assert_current(intent, now)
    return permit


class PublishPhase(StrEnum):
    READY = "ready"
    CREATE_PENDING = "create_pending"
    CONTAINER_CREATED = "container_created"
    PUBLISH_PENDING = "publish_pending"
    PUBLISHED = "published"
    PUBLISHED_UNKNOWN = "published_unknown"
    ERROR = "error"
    EXPIRED = "expired"


class PublicationRecord(FrozenModel):
    permit: PublishPermit
    phase: PublishPhase = PublishPhase.READY
    polls: int = Field(default=0, ge=0, le=5)
    container_id: str | None = Field(default=None, pattern=r"^\d{1,40}$")
    media_id: str | None = Field(default=None, pattern=r"^\d{1,40}$")

    @model_validator(mode="after")
    def phase_fields(self) -> PublicationRecord:
        requires_container = self.phase not in {PublishPhase.READY, PublishPhase.CREATE_PENDING}
        if not requires_container and self.polls != 0:
            raise ValueError("A container must exist before polling")
        if requires_container != (self.container_id is not None):
            raise ValueError("Publication container does not match phase")
        if (self.phase == PublishPhase.PUBLISHED) != (self.media_id is not None):
            raise ValueError("Publication receipt does not match phase")
        return self


ALLOWED = {
    PublishPhase.READY: {PublishPhase.CREATE_PENDING},
    PublishPhase.CREATE_PENDING: {PublishPhase.CONTAINER_CREATED},
    PublishPhase.CONTAINER_CREATED: {
        PublishPhase.PUBLISH_PENDING,
        PublishPhase.ERROR,
        PublishPhase.EXPIRED,
        PublishPhase.PUBLISHED_UNKNOWN,
    },
    PublishPhase.PUBLISH_PENDING: {
        PublishPhase.PUBLISHED,
        PublishPhase.PUBLISHED_UNKNOWN,
    },
}


def validate_transition(previous: PublicationRecord, current: PublicationRecord) -> None:
    if previous.phase == current.phase:
        expected = previous.model_copy(update={"polls": previous.polls + 1})
        if (
            previous.phase not in {PublishPhase.CONTAINER_CREATED, PublishPhase.PUBLISH_PENDING}
            or current != expected
        ):
            raise ValueError("Invalid durable publication poll reservation")
        return
    if (
        previous.permit != current.permit
        or previous.polls != current.polls
        or current.phase not in ALLOWED.get(previous.phase, set())
        or (previous.container_id is not None and previous.container_id != current.container_id)
    ):
        raise ValueError("Invalid publication state transition")
