"""Offline-only Instagram protocol rehearsal; real transport is prohibited in this foundation."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit


class PublishError(RuntimeError):
    """Sanitized operational failure."""


@dataclass(frozen=True)
class Config:
    expected_user_id: str
    expected_username: str = "tao_sutradhara"
    version: str = "v27.0"
    enabled: bool = False
    staging_host: str = ""
    max_polls: int = 5
    login_mode: str = "unified"
    # These describe the configuration and token the owner verified in Meta.
    granted_scopes: frozenset[str] = frozenset()
    token_expires_at: datetime | None = None
    token_nonexpiring_verified: bool = False

    def __post_init__(self) -> None:
        if not re.fullmatch(r"\d+", self.expected_user_id):
            raise ValueError("invalid expected Instagram ID")
        if not re.fullmatch(r"v\d+\.\d+", self.version):
            raise ValueError("invalid API version")
        if self.expected_username != "tao_sutradhara":
            raise ValueError("unexpected target account")
        if self.login_mode not in {"unified", "instagram"}:
            raise ValueError("unsupported Instagram login mode")
        if self.token_expires_at and self.token_expires_at.tzinfo is None:
            raise ValueError("token expiration must contain timezone")
        if self.token_expires_at and self.token_nonexpiring_verified:
            raise ValueError("conflicting token expiration configuration")
        if self.enabled:
            required = (
                {"instagram_basic", "instagram_content_publish"}
                if self.login_mode == "unified"
                else {"instagram_business_basic", "instagram_business_content_publish"}
            )
            if not required <= self.granted_scopes:
                raise ValueError("required publishing scopes not verified")
            if not (self.token_expires_at or self.token_nonexpiring_verified):
                raise ValueError("verify token expiration")
        if not 1 <= self.max_polls <= 5:
            raise ValueError("max_polls must be between one and five")


class HTTP(Protocol):
    # The foundation only exercises explicitly marked fake transports.
    offline_only: Literal[True]

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        params: Mapping[str, Any] | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]: ...


@dataclass(frozen=True)
class Episode:
    episode_id: str
    video: Path
    caption: str


def validate_video(path: Path, *, timeout: float = 30) -> None:
    """Conservative Tao profile: fail closed instead of transcoding on publish."""
    try:
        if not path.is_file() or not 0 < path.stat().st_size <= 300_000_000:
            raise ValueError
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
            check=True,
            capture_output=True,
            timeout=timeout,
        )
        info = json.loads(result.stdout)
        fmt = info["format"]
        streams = info["streams"]
        video = [s for s in streams if s["codec_type"] == "video"]
        audio = [s for s in streams if s["codec_type"] == "audio"]
        if len(video) != 1 or len(audio) != 1:
            raise ValueError
        v, a = video[0], audio[0]
        if not {"mp4", "mov"}.intersection(fmt["format_name"].split(",")):
            raise ValueError
        if not (
            3 <= float(fmt["duration"]) <= 900
            and v["codec_name"] in {"h264", "hevc"}
            and v.get("field_order") == "progressive"
            and v.get("pix_fmt") in {"yuv420p", "yuvj420p"}
            and 23 <= Fraction(v["avg_frame_rate"]) <= 60
            and 0 < int(v["width"]) <= 1920
            and int(v["height"]) > 0
            and abs(int(v["width"]) / int(v["height"]) - 9 / 16) < 0.02
            and int(v["bit_rate"]) <= 25_000_000
            and a["codec_name"] == "aac"
            and 0 < int(a["sample_rate"]) <= 48000
            and int(a["channels"]) in {1, 2}
            and int(a["bit_rate"]) <= 132000
        ):
            raise ValueError
        # MP4 faststart: top-level moov atom before mdat.
        with path.open("rb") as file:
            size = path.stat().st_size
            while file.tell() < size:
                header = file.read(8)
                if len(header) != 8:
                    raise ValueError
                length = int.from_bytes(header[:4], "big")
                kind = header[4:]
                if length == 1:
                    length = int.from_bytes(file.read(8), "big")
                    header_size = 16
                else:
                    header_size = 8
                if length < header_size or file.tell() + length - header_size > size:
                    raise ValueError
                if kind == b"moov":
                    return
                if kind == b"mdat":
                    raise ValueError
                file.seek(length - header_size, 1)
        raise ValueError
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ZeroDivisionError,
        subprocess.SubprocessError,
    ):
        raise PublishError("video failed Instagram preflight") from None


class Ledger:
    """Local durable reference adapter. Deploy with a shared Azure CAS adapter."""

    def __init__(self, file: Path):
        self.file = file
        with sqlite3.connect(file) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS publications (
                account TEXT, episode TEXT, fingerprint TEXT NOT NULL,
                state TEXT NOT NULL, container TEXT, media TEXT, caption_sha TEXT NOT NULL,
                PRIMARY KEY(account, episode), UNIQUE(account, fingerprint))""")

    def insert(self, account: str, episode: str, fingerprint: str, caption_sha: str) -> None:
        try:
            with sqlite3.connect(self.file) as db:
                db.execute(
                    "INSERT OR IGNORE INTO publications "
                    "(account,episode,fingerprint,state,container,media,caption_sha) "
                    "VALUES(?,?,?,'READY',NULL,NULL,?)",
                    (account, episode, fingerprint, caption_sha),
                )
                row = db.execute(
                    "SELECT fingerprint,caption_sha FROM publications "
                    "WHERE account=? AND episode=?",
                    (account, episode),
                ).fetchone()
            if row is None:
                raise PublishError("duplicate content or missing publication")
            if row != (fingerprint, caption_sha):
                raise PublishError("episode already recorded with different content or caption")
        except (sqlite3.Error, TypeError):
            raise PublishError("publication ledger unavailable") from None

    def read(self, account: str, episode: str) -> tuple:
        with sqlite3.connect(self.file) as db:
            row = db.execute(
                "SELECT fingerprint,state,container,media FROM publications "
                "WHERE account=? AND episode=?",
                (account, episode),
            ).fetchone()
        if row is None:
            raise PublishError("duplicate content or missing publication")
        return row

    def transition(
        self,
        account: str,
        episode: str,
        previous: str,
        state: str,
        *,
        container: str | None = None,
        media: str | None = None,
    ) -> bool:
        with sqlite3.connect(self.file) as db:
            updated = db.execute(
                "UPDATE publications SET state=?,container=COALESCE(?,container),"
                "media=COALESCE(?,media) WHERE account=? AND episode=? AND state=?",
                (state, container, media, account, episode, previous),
            )
            return updated.rowcount == 1


@dataclass(frozen=True)
class Outcome:
    state: str
    container_id: str | None = None
    media_id: str | None = None


class Publisher:
    def __init__(
        self,
        config: Config,
        http: HTTP,
        ledger: Ledger,
        token: Callable[[], str],
        signed_url: Callable[[Path], str],
        sleep: Callable[[float], None],
        validator: Callable[[Path], None] = validate_video,
    ):
        self.config, self.http, self.ledger = config, http, ledger
        self.token, self.signed_url, self.sleep, self.validator = (
            token,
            signed_url,
            sleep,
            validator,
        )

    def _require_offline(self) -> None:
        if getattr(self.http, "offline_only", False) is not True:
            raise PublishError("actual Instagram transport is disabled in this foundation")

    def call(self, method: str, path: str, *, params=None, data=None):
        if not self.config.enabled:
            raise PublishError("publisher disabled")
        self._require_offline()
        if self.config.token_expires_at and datetime.now(UTC) >= self.config.token_expires_at:
            raise PublishError("Instagram token expired; reconnect required")
        host = (
            "graph.facebook.com" if self.config.login_mode == "unified" else "graph.instagram.com"
        )
        try:
            result = self.http.request(
                method,
                f"https://{host}/{self.config.version}/{path}",
                headers={"Authorization": f"Bearer {self.token()}"},
                params=params,
                data=data,
            )
            if not isinstance(result, Mapping) or "error" in result:
                raise ValueError
            return result
        except Exception:
            # Do not chain transport failures: they can embed token and SAS.
            raise PublishError("Instagram request failed") from None

    def identity(self):
        if self.config.login_mode == "unified":
            result = self.call(
                "GET", "me/assigned_instagram_accounts", params={"fields": "id,username"}
            )
            accounts = result.get("data")
            if not isinstance(accounts, list):
                raise PublishError("Instagram assigned accounts response invalid")
            matches = [
                a
                for a in accounts
                if isinstance(a, Mapping)
                and str(a.get("id")) == self.config.expected_user_id
                and a.get("username") == self.config.expected_username
            ]
            if len(matches) != 1:
                # Fail closed on pagination: operator must confirm the assigned account
                # is in the first page or supply a separately tested paging adapter.
                raise PublishError("Instagram account identity mismatch")
            return
        result = self.call("GET", "me", params={"fields": "user_id,username,account_type"})
        if (
            str(result.get("user_id")) != self.config.expected_user_id
            or result.get("username") != self.config.expected_username
            or str(result.get("account_type", "")).lower() not in {"media_creator", "business"}
        ):
            raise PublishError("Instagram account identity mismatch")

    def _persisted_outcome(self, account: str, episode: str) -> Outcome:
        _, state, container, media = self.ledger.read(account, episode)
        return Outcome(state, container, media)

    @staticmethod
    def identifier(result: Mapping[str, Any]) -> str:
        value = str(result.get("id", ""))
        if not re.fullmatch(r"\d+", value):
            raise PublishError("Instagram returned invalid ID")
        return value

    def run(self, episode: Episode) -> Outcome:
        if not self.config.enabled:
            return Outcome("DISABLED")
        # Reject before file validation, ledger writes, token/SAS lookup, or HTTP.
        self._require_offline()
        self.validator(episode.video)
        if not episode.episode_id or not episode.caption or len(episode.caption) > 2200:
            raise PublishError("invalid episode or caption")
        with episode.video.open("rb") as f:
            fingerprint = hashlib.file_digest(f, "sha256").hexdigest()
        account, key = self.config.expected_user_id, episode.episode_id
        caption_sha = hashlib.sha256(episode.caption.encode("utf-8")).hexdigest()
        self.ledger.insert(account, key, fingerprint, caption_sha)
        _, state, container, media = self.ledger.read(account, key)
        if state in {"PUBLISHED", "PUBLISHED_UNKNOWN", "ERROR", "EXPIRED", "CREATE_PENDING"}:
            return Outcome(state, container, media)
        self.identity()
        if state == "READY":
            try:
                url = self.signed_url(episode.video)
                parsed = urlsplit(url)
                if not (
                    parsed.scheme == "https"
                    and self.config.staging_host
                    and parsed.netloc == self.config.staging_host
                    and parsed.query
                    and not parsed.fragment
                ):
                    raise ValueError
            except Exception:
                raise PublishError("invalid staging URL") from None
            if not self.ledger.transition(account, key, "READY", "CREATE_PENDING"):
                return Outcome("CLAIMED")
            # No automatic retry on an ambiguous create. A container is not a post.
            response = self.call(
                "POST",
                f"{account}/media",
                data={
                    "media_type": "REELS",
                    "video_url": url,
                    "caption": episode.caption,
                    "is_ai_generated": "true",
                    "share_to_feed": "true",
                },
            )
            container = self.identifier(response)
            if not self.ledger.transition(
                account,
                key,
                "CREATE_PENDING",
                "CONTAINER_CREATED",
                container=container,
            ):
                raise PublishError("container not committed")
            state = "CONTAINER_CREATED"
        if not container:
            raise PublishError("missing persisted container")
        for index in range(self.config.max_polls):
            status = self.call(
                "GET",
                container,
                params={"fields": "status_code"},
            ).get("status_code")
            if status == "PUBLISHED":
                self.ledger.transition(account, key, state, "PUBLISHED_UNKNOWN")
                return self._persisted_outcome(account, key)
            if status in {"ERROR", "EXPIRED"}:
                self.ledger.transition(account, key, state, status)
                return self._persisted_outcome(account, key)
            if status == "FINISHED":
                if state == "PUBLISH_PENDING":
                    # An earlier publish may still complete. Never replay it.
                    return Outcome("PUBLISH_PENDING", container)
                if not self.ledger.transition(
                    account,
                    key,
                    "CONTAINER_CREATED",
                    "PUBLISH_PENDING",
                ):
                    return Outcome("CLAIMED", container)
                try:
                    response = self.call(
                        "POST", f"{account}/media_publish", data={"creation_id": container}
                    )
                    media = self.identifier(response)
                except PublishError:
                    return Outcome("PUBLISH_PENDING", container)
                if not self.ledger.transition(
                    account,
                    key,
                    "PUBLISH_PENDING",
                    "PUBLISHED",
                    media=media,
                ):
                    # May have been reconciled concurrently; never repost or claim uncommitted ID.
                    return self._persisted_outcome(account, key)
                return Outcome("PUBLISHED", container, media)
            if status != "IN_PROGRESS":
                raise PublishError("unrecognized container status")
            if index + 1 < self.config.max_polls:
                self.sleep(60)
        return Outcome(state, container)
