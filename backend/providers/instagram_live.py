"""Fail-closed one-shot live Graph transport and media staging adapter.

No actual invocation occurs on import/construction. Runtime assembly must inject
an owner-authorized permit store and a separate publication ledger.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qs, quote, unquote, urlsplit
from uuid import UUID

import httpx2
from azure.core import MatchConditions
from azure.core.exceptions import ResourceExistsError
from azure.storage.blob import BlobSasPermissions, ContentSettings, generate_blob_sas
from azure.storage.blob.aio import BlobServiceClient

from backend.providers.instagram import Config, Outcome, PublishError, validate_video
from backend.storage.instagram_publications import PermitSource, PublicationLedger
from backend.workflows.instagram_publish_contracts import (
    PublicationRecord,
    PublishIntent,
    PublishPermit,
    PublishPhase,
)

GRAPH_HOST = "graph.facebook.com"
MAX_RESPONSE = 1_000_000


class Graph(Protocol):
    async def request(
        self,
        method: str,
        path: str,
        *,
        token: str,
        params: Mapping[str, Any] | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]: ...


class MetaGraphHTTP:
    """Trusted HTTPS transport: fixed host, known endpoints, no proxies/redirects/retries."""

    def __init__(self, *, version: str, account_id: str) -> None:
        if not re.fullmatch(r"v\d+\.\d+", version) or not re.fullmatch(r"\d{1,40}", account_id):
            raise ValueError("Invalid Graph transport configuration")
        self._version, self._account_id = version, account_id

    async def request(
        self,
        method: str,
        path: str,
        *,
        token: str,
        params: Mapping[str, Any] | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        if not token or any(c.isspace() for c in token):
            raise PublishError("Graph credential missing")
        if method == "GET":
            if path == "me/assigned_instagram_accounts":
                allowed = params == {"fields": "id,username"}
            else:
                allowed = bool(re.fullmatch(r"\d{1,40}", path)) and params in (
                    {"fields": "status_code"},
                    {"fields": "id,permalink"},
                )
            allowed = allowed and data is None
        elif method == "POST":
            keys = {
                f"{self._account_id}/media": {
                    "media_type",
                    "video_url",
                    "caption",
                    "is_ai_generated",
                    "share_to_feed",
                },
                f"{self._account_id}/media_publish": {"creation_id"},
            }
            allowed = (
                path in keys and data is not None and set(data) == keys[path] and params is None
            )
        else:
            allowed = False
        if not allowed:
            raise PublishError("Unexpected Graph operation")
        # The bearer is never in a query string. No environment proxy or developer
        # credential fallback, automatic redirect, or ambiguous POST retry.
        try:
            async with httpx2.AsyncClient(
                transport=httpx2.AsyncHTTPTransport(verify=True, trust_env=False, retries=0),
                timeout=httpx2.Timeout(30.0, connect=10.0),
                trust_env=False,
                follow_redirects=False,
            ) as client:
                async with client.stream(
                    method,
                    f"https://{GRAPH_HOST}/{self._version}/{path}",
                    headers={"Authorization": f"Bearer {token}"},
                    params=params,
                    data=data,
                ) as response:
                    if not 200 <= response.status_code < 300:
                        raise ValueError
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        content.extend(chunk)
                        if len(content) > MAX_RESPONSE:
                            raise ValueError
                    result = json.loads(content)
                    if not isinstance(result, Mapping) or "error" in result:
                        raise ValueError
                    return result
        except Exception:
            # Never chain network exceptions: they may contain secrets or SAS URLs.
            raise PublishError("Instagram request failed") from None


@dataclass(frozen=True)
class StagedVideo:
    video_sha256: str
    size: int
    blob_name: str
    version_id: str
    url: str = field(repr=False)
    expires_at: datetime

    def verify(self, intent: PublishIntent, host: str, container: str, now: datetime) -> None:
        expected = staging_blob_name(intent)
        try:
            parsed = urlsplit(self.url)
            query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
            if (
                self.video_sha256 != intent.video.sha256
                or self.size != intent.video.size
                or self.blob_name != expected
                or self.expires_at.tzinfo is None
                or not now + timedelta(minutes=5) <= self.expires_at <= now + timedelta(hours=1)
                or parsed.scheme != "https"
                or parsed.netloc != host
                or parsed.fragment
                or unquote(parsed.path) != f"/{container}/{expected}"
                or query.get("sp") != ["r"]
                or query.get("sr") != ["bv"]
                or not self.version_id
                or query.get("versionid") != [self.version_id]
                or query.get("spr") != ["https"]
                or not query.get("sig")
                or len(query["sig"]) != 1
                or not query["sig"][0]
                or any(len(v) != 1 for v in query.values())
                or not {"skoid", "sktid", "skt", "ske", "sks", "skv"} <= set(query)
                or not set(query)
                <= {
                    "sp",
                    "sr",
                    "spr",
                    "sig",
                    "se",
                    "st",
                    "sv",
                    "skoid",
                    "sktid",
                    "skt",
                    "ske",
                    "sks",
                    "skv",
                    "versionid",
                }
                or datetime.fromisoformat(query["se"][0].replace("Z", "+00:00")) != self.expires_at
            ):
                raise ValueError
        except Exception:
            raise PublishError("Invalid read-only staged video receipt") from None


def staging_blob_name(intent: PublishIntent) -> str:
    return f"m8/{intent.account_id}/{intent.episode_id}/{intent.video.sha256}.mp4"


class Stager(Protocol):
    async def stage(self, intent: PublishIntent, data: bytes) -> StagedVideo: ...


class AzureBlobStager:
    """Private version-pinned Azure blob, exact bytes, 30-minute user-delegation SAS.

    No account-key access. Grant only the required blob role, short-lived delegation
    permission; enable blob versioning and configure lifecycle expiration on the private
    staging container. A missing version ID fails closed.
    """

    def __init__(self, client: BlobServiceClient, *, account: str, container: str) -> None:
        if (
            not re.fullmatch(r"[a-z0-9]{3,24}", account)
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", container)
            or client.account_name != account
            or urlsplit(client.url).netloc != f"{account}.blob.core.windows.net"
        ):
            raise ValueError("Invalid staging configuration")
        self._client, self._account, self._container = client, account, container

    async def stage(self, intent: PublishIntent, data: bytes) -> StagedVideo:
        if (
            len(data) != intent.video.size
            or hashlib.sha256(data).hexdigest() != intent.video.sha256
        ):
            raise PublishError("Staging content digest mismatch")
        name = staging_blob_name(intent)
        try:
            blob = self._client.get_blob_client(self._container, name)
            version = None
            try:
                uploaded = await blob.upload_blob(
                    data,
                    overwrite=False,
                    content_settings=ContentSettings(content_type="video/mp4"),
                    logging_enable=False,
                )
                version = uploaded.get("version_id")
            except ResourceExistsError:
                pass  # Verify the existing immutable version, not the mutable base blob.
            if version is None:
                version = (await blob.get_blob_properties(logging_enable=False)).version_id
            if not isinstance(version, str) or not version:
                raise ValueError
            version_blob = self._client.get_blob_client(self._container, name, version_id=version)
            properties = await version_blob.get_blob_properties(logging_enable=False)
            if (
                properties.size != len(data)
                or properties.version_id != version
                or not properties.etag
            ):
                raise ValueError
            downloaded = await version_blob.download_blob(
                logging_enable=False,
                etag=properties.etag,
                match_condition=MatchConditions.IfNotModified,
            )
            digest = hashlib.sha256()
            size = 0
            async for chunk in downloaded.chunks():
                size += len(chunk)
                if size > len(data):
                    raise ValueError
                digest.update(chunk)
            if size != len(data) or digest.hexdigest() != intent.video.sha256:
                raise ValueError
            now = datetime.now(UTC).replace(microsecond=0)
            expiry = now + timedelta(minutes=30)
            key = await self._client.get_user_delegation_key(
                now - timedelta(minutes=5), expiry, logging_enable=False
            )
            sas = generate_blob_sas(
                account_name=self._account,
                container_name=self._container,
                blob_name=name,
                user_delegation_key=key,
                permission=BlobSasPermissions(read=True),
                version_id=version,
                expiry=expiry,
                protocol="https",
            )
            host = f"{self._account}.blob.core.windows.net"
            result = StagedVideo(
                intent.video.sha256,
                len(data),
                name,
                version,
                f"https://{host}/{self._container}/{quote(name, safe='/')}?{sas}"
                f"&versionid={quote(version, safe='')}",
                expiry,
            )
            result.verify(intent, host, self._container, now)
            return result
        except Exception:
            raise PublishError("Verified video staging failed") from None


@dataclass(frozen=True)
class LiveOutcome(Outcome):
    permalink: str | None = None


class LivePublisher:
    """One-shot publisher. An exact owner permit must be found in the trusted source.

    An intent is not approval: an upstream integration must reconstruct/verify its
    script, final-video, metadata, independent review and owner policy. This class
    cannot issue permits. It rechecks the pre-existing permit and actual bytes.
    """

    def __init__(
        self,
        config: Config,
        *,
        graph: Graph,
        ledger: PublicationLedger,
        permits: PermitSource,
        stager: Stager,
        staging_container: str,
        token: Callable[[], str],
        owner_key: str,
        revalidate: Callable[[PublishIntent], Awaitable[PublishIntent]] | None = None,
        validator: Callable[[Path], None] = validate_video,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if config.enabled and (
            not re.fullmatch(r"[a-z0-9]{3,24}\.blob\.core\.windows\.net", config.staging_host)
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", staging_container)
        ):
            raise ValueError("Invalid private Azure staging configuration")
        self.config, self.graph, self.ledger, self.permits, self.stager = (
            config,
            graph,
            ledger,
            permits,
            stager,
        )
        self.staging_container, self.token, self.owner_key = staging_container, token, owner_key
        self.validator, self.clock = validator, clock
        if config.enabled and revalidate is None:
            raise ValueError("Trusted upstream M2–M8 revalidation is required")
        self.revalidate = revalidate

    async def _call(self, method: str, path: str, **kwargs) -> Mapping[str, Any]:
        if not self.config.enabled or self.config.login_mode != "unified":
            raise PublishError("Unified Login publisher disabled")
        if self.config.token_expires_at and self.clock() >= self.config.token_expires_at:
            raise PublishError("Instagram token expired")
        try:
            value = await self.graph.request(method, path, token=self.token(), **kwargs)
            if not isinstance(value, Mapping) or "error" in value:
                raise ValueError
            return value
        except Exception:
            raise PublishError("Instagram request failed") from None

    async def _upstream(self, intent: PublishIntent) -> None:
        try:
            if self.revalidate is None:
                raise ValueError
            verified = await self.revalidate(intent)
            if PublishIntent.model_validate(verified.model_dump()) != intent:
                raise ValueError
        except Exception:
            raise PublishError("Current immutable M2–M8 proof verification failed") from None

    async def _current_permit(self, permit: PublishPermit, intent: PublishIntent) -> None:
        await self._upstream(intent)
        fresh = await self.permits.read(permit.permit_id)
        if fresh != permit:
            raise PublishError("Exact owner publication permit changed")
        try:
            fresh.assert_current(intent, self.clock())
        except ValueError:
            raise PublishError("No current exact publication permit") from None

    async def _identity(self) -> None:
        accounts = (
            await self._call(
                "GET", "me/assigned_instagram_accounts", params={"fields": "id,username"}
            )
        ).get("data")
        if not isinstance(accounts, list):
            raise PublishError("Expected account unavailable")
        matches = [
            x
            for x in accounts
            if isinstance(x, Mapping)
            and str(x.get("id")) == self.config.expected_user_id
            and x.get("username") == self.config.expected_username
        ]
        if len(matches) != 1:
            raise PublishError("Expected account unavailable")

    @staticmethod
    def _identifier(result: Mapping[str, Any]) -> str:
        value = str(result.get("id", ""))
        if not re.fullmatch(r"\d{1,40}", value):
            raise PublishError("Instagram returned invalid ID")
        return value

    @staticmethod
    def _outcome(record: PublicationRecord) -> LiveOutcome:
        return LiveOutcome(record.phase.value.upper(), record.container_id, record.media_id)

    async def _with_permalink(self, record: PublicationRecord) -> LiveOutcome:
        # A committed media ID remains a confirmed publication if the optional
        # read-only lookup fails or returns an untrusted URL. Never retry POST.
        outcome = self._outcome(record)
        if record.phase != PublishPhase.PUBLISHED or not record.media_id:
            return outcome
        try:
            value = await self._call("GET", record.media_id, params={"fields": "id,permalink"})
            if str(value.get("id", "")) != record.media_id:
                raise ValueError
            link = value.get("permalink")
            if not isinstance(link, str) or len(link) > 200:
                raise ValueError
            parsed = urlsplit(link)
            if (
                parsed.scheme != "https"
                or parsed.netloc not in ("instagram.com", "www.instagram.com")
                or parsed.query
                or parsed.fragment
                or not re.fullmatch(r"/(?:reel|p)/[A-Za-z0-9_-]{1,64}/?", parsed.path)
            ):
                raise ValueError
        except Exception:
            return outcome
        return LiveOutcome(outcome.state, outcome.container_id, outcome.media_id, link)

    async def run(
        self,
        *,
        permit_id: UUID,
        intent: PublishIntent,
        video: bytes,
        caption: str,
    ) -> LiveOutcome:
        # No credential, ledger, staging, or network access on disabled default.
        if not self.config.enabled:
            return LiveOutcome("DISABLED")
        intent = PublishIntent.model_validate(intent.model_dump())
        if (
            self.config.login_mode != "unified"
            or self.config.expected_user_id != intent.account_id
            or self.config.expected_username != intent.account_username
            or self.owner_key != intent.owner.key
            or type(video) is not bytes
            or type(caption) is not str
            or len(video) != intent.video.size
            or hashlib.sha256(video).hexdigest() != intent.video.sha256
            or not caption
            or len(caption) > 2200
            or hashlib.sha256(caption.encode()).hexdigest() != intent.caption_sha256
        ):
            raise PublishError("Publication intent does not match exact owner/account/output")
        permit = await self.permits.read(permit_id)
        permit = PublishPermit.model_validate(permit.model_dump())
        if permit.intent != intent or permit.permit_id != permit_id:
            raise PublishError("Publication permit identity mismatch")

        try:
            permit.assert_current(intent, self.clock())
        except ValueError:
            raise PublishError("No current exact publication permit") from None

        await self._upstream(intent)

        # Immutable bytes snapshot for preflight, never a mutable caller path.
        def local_preflight() -> None:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "approved.mp4"
                path.write_bytes(video)
                self.validator(path)

        snapshot = await self.ledger.reserve(permit)
        if snapshot.record.phase in {
            PublishPhase.PUBLISHED,
            PublishPhase.PUBLISHED_UNKNOWN,
            PublishPhase.CREATE_PENDING,
            PublishPhase.ERROR,
            PublishPhase.EXPIRED,
        }:
            return await self._with_permalink(snapshot.record)
        if snapshot.record.phase != PublishPhase.PUBLISH_PENDING:
            try:
                permit.assert_current(intent, self.clock())
            except ValueError:
                raise PublishError("No current exact publication permit") from None
            await asyncio.to_thread(local_preflight)
        await self._identity()

        if snapshot.record.phase == PublishPhase.READY:
            receipt = await self.stager.stage(intent, video)
            receipt.verify(intent, self.config.staging_host, self.staging_container, self.clock())
            try:
                # Revalidate just before the irreversible remote call.
                permit.assert_current(intent, self.clock())
            except ValueError:
                raise PublishError("No current exact publication permit") from None
            pending = PublicationRecord(permit=permit, phase=PublishPhase.CREATE_PENDING)
            if not await self.ledger.compare_exchange(snapshot, pending):
                return self._outcome((await self.ledger.read(permit)).record)
            # If the ACK is lost, CREATE_PENDING remains and is NOT automatically retried.
            try:
                await self._current_permit(permit, intent)
                receipt.verify(
                    intent, self.config.staging_host, self.staging_container, self.clock()
                )
            except ValueError:
                raise PublishError("No current exact publication permit") from None
            response = await self._call(
                "POST",
                f"{intent.account_id}/media",
                data={
                    "media_type": "REELS",
                    "video_url": receipt.url,
                    "caption": caption,
                    "is_ai_generated": "true",
                    "share_to_feed": "true",
                },
            )
            container = self._identifier(response)
            current = await self.ledger.read(permit)
            created = PublicationRecord(
                permit=permit, phase=PublishPhase.CONTAINER_CREATED, container_id=container
            )
            if not await self.ledger.compare_exchange(current, created):
                raise PublishError("Container receipt not committed")
        # A durable, bounded read-only poll claim per invocation.
        snapshot = await self.ledger.read(permit)
        record = snapshot.record
        if record.phase not in {PublishPhase.CONTAINER_CREATED, PublishPhase.PUBLISH_PENDING}:
            return self._outcome(record)
        assert record.container_id
        if record.polls >= self.config.max_polls:
            return self._outcome(record)  # Exhausted: operator must reconcile, never retry blindly.
        poll = record.model_copy(update={"polls": record.polls + 1})
        if not await self.ledger.compare_exchange(snapshot, poll):
            return self._outcome((await self.ledger.read(permit)).record)
        snapshot = await self.ledger.read(permit)
        if snapshot.record != poll:
            return self._outcome(snapshot.record)
        record = snapshot.record
        status = (
            await self._call("GET", record.container_id, params={"fields": "status_code"})
        ).get("status_code")
        if status == "PUBLISHED":
            updated = PublicationRecord(
                permit=permit,
                phase=PublishPhase.PUBLISHED_UNKNOWN,
                polls=record.polls,
                container_id=record.container_id,
            )
            await self.ledger.compare_exchange(snapshot, updated)
            return self._outcome((await self.ledger.read(permit)).record)
        if record.phase == PublishPhase.PUBLISH_PENDING:
            # A prior POST may still complete. Never replay it, even on FINISHED.
            return self._outcome(record)
        if status in {"ERROR", "EXPIRED"}:
            updated = PublicationRecord(
                permit=permit,
                phase=PublishPhase(status.lower()),
                polls=record.polls,
                container_id=record.container_id,
            )
            await self.ledger.compare_exchange(snapshot, updated)
            return self._outcome((await self.ledger.read(permit)).record)
        if status == "IN_PROGRESS":
            return self._outcome(record)
        if status != "FINISHED":
            raise PublishError("Unrecognized Instagram container status")
        try:
            permit.assert_current(intent, self.clock())
        except ValueError:
            raise PublishError("No current exact publication permit") from None
        pending = PublicationRecord(
            permit=permit,
            phase=PublishPhase.PUBLISH_PENDING,
            polls=record.polls,
            container_id=record.container_id,
        )
        if not await self.ledger.compare_exchange(snapshot, pending):
            return self._outcome((await self.ledger.read(permit)).record)
        try:
            await self._current_permit(permit, intent)
        except ValueError:
            raise PublishError("No current exact publication permit") from None
        try:
            response = await self._call(
                "POST",
                f"{intent.account_id}/media_publish",
                data={"creation_id": record.container_id},
            )
            media = self._identifier(response)
        except PublishError:
            return LiveOutcome("PUBLISH_PENDING", record.container_id)
        current = await self.ledger.read(permit)
        if current.record.phase != PublishPhase.PUBLISH_PENDING:
            return await self._with_permalink(current.record)
        published = PublicationRecord(
            permit=permit,
            phase=PublishPhase.PUBLISHED,
            polls=current.record.polls,
            container_id=record.container_id,
            media_id=media,
        )
        await self.ledger.compare_exchange(current, published)
        return await self._with_permalink((await self.ledger.read(permit)).record)
