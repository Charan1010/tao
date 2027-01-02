"""Private, disabled-by-default one-shot live generation or exact-permit publication.

No public route. Deployment is manual until the owner explicitly activates an approved schedule.
Generation never publishes; publication requires an exact one-shot permit or a distinct
owner-authorized standing grant.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from uuid import UUID

from azure.data.tables.aio import TableClient
from azure.storage.blob.aio import BlobServiceClient
from pydantic import AwareDatetime, Field

from backend.core.config import Settings, StorageKind, StudioMode, get_settings
from backend.providers.instagram import Config, PublishError
from backend.providers.instagram_live import AzureBlobStager, LivePublisher, MetaGraphHTTP
from backend.storage.azure_runtime import azure_storage_runtime
from backend.storage.daily_budget_owner_azure import AzureOwnerDailyBudget
from backend.storage.daily_execution_azure import AzureExecutionStore
from backend.storage.daily_live_authority import AzureLivePolicyAuthority
from backend.storage.instagram_publications import AzurePermitReader, AzurePublicationLedger
from backend.storage.interface import revision_key
from backend.storage.workflow_state import StateConflict, StateNotFound
from backend.workflows.contracts import BlobPointer
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.daily import FrozenModel, local_day
from backend.workflows.daily_approval import _json
from backend.workflows.daily_live_metadata import PreparedM8, prepare_live_m8, verify_prepared_m8
from backend.workflows.daily_live_policy import LiveExecutionAuthority, LivePolicy
from backend.workflows.daily_live_runtime import LiveDailyRuntime
from backend.workflows.daily_orchestration import DailyLiveDriver, Phase
from backend.workflows.daily_provider_guard import LiveProviderPolicy
from backend.workflows.instagram_publish_contracts import PublishPhase


class DailyJobConfig(FrozenModel):
    policy: LivePolicy
    providers: LiveProviderPolicy
    daily_table: str = Field(default="TaoDailyState", pattern=r"^[A-Za-z][A-Za-z0-9]{2,62}$")
    grant_table: str = Field(default="TaoGenerationGrants", pattern=r"^[A-Za-z][A-Za-z0-9]{2,62}$")
    publication_permits_table: str = Field(
        default="TaoPublicationPermits", pattern=r"^[A-Za-z][A-Za-z0-9]{2,62}$"
    )
    publication_ledger_table: str = Field(
        default="TaoPublicationLedger", pattern=r"^[A-Za-z][A-Za-z0-9]{2,62}$"
    )
    staging_container: str = Field(
        default="tao-instagram-staging", pattern=r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$"
    )
    instagram_scope_verified: tuple[str, ...] = ()
    instagram_token_expires_at: AwareDatetime | None = None
    instagram_token_nonexpiring_verified: bool = False
    standing_publication_grant_id: UUID | None = None


def parse_args(argv=None):
    p = argparse.ArgumentParser()
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--generate", action="store_true")
    group.add_argument("--publish", action="store_true")
    group.add_argument("--publish-standing", action="store_true")
    p.add_argument("--permit-id", type=UUID)
    args = p.parse_args(argv)
    if args.publish != (args.permit_id is not None):
        p.error("Exact permit ID is required only for --publish")
    return args


def _standing(args) -> bool:
    return bool(getattr(args, "publish_standing", False))


def _posting(args) -> bool:
    return bool(args.publish or _standing(args))


def preflight(args, settings: Settings, config: DailyJobConfig, environ):
    if environ.get("TAO_DAILY_LIVE_ENABLED") != "true":
        raise StateConflict("Scheduled live runtime disabled")
    if _posting(args) and environ.get("TAO_DAILY_PUBLICATION_ENABLED") != "true":
        raise StateConflict("Instagram publication disabled")
    if _standing(args) and (
        environ.get("TAO_DAILY_STANDING_PUBLICATION_ENABLED") != "true"
        or config.standing_publication_grant_id is None
    ):
        raise StateConflict("Standing publication disabled or owner grant ID absent")
    if (
        settings.studio_storage != StorageKind.AZURE
        or settings.studio_mode != StudioMode.LIVE
        or settings.studio_public_demo_only
        or settings.studio_auth != "entra"
        or not settings.azure_storage_account
        or not settings.azure_managed_identity_client_id
        or settings.studio_owner_tenant_id != config.policy.owner.tenant_id
        or settings.studio_owner_object_id != config.policy.owner.object_id
        or not config.policy.enabled
        or not config.policy.allow_generation
        or config.policy.provider_policy_sha256 != config.providers.sha256
    ):
        raise StateConflict("Owner, managed identity, storage or live policy configuration invalid")
    if (
        (
            config.daily_table,
            config.grant_table,
            config.publication_permits_table,
            config.publication_ledger_table,
            config.staging_container,
        )
        != (
            "TaoDailyState",
            "TaoGenerationGrants",
            "TaoPublicationPermits",
            "TaoPublicationLedger",
            "tao-instagram-staging",
        )
        or settings.azure_table_name != "Episodes"
        or settings.azure_blob_container != "episodes"
    ):
        raise StateConflict("Authorization, state, and private staging resources must be separated")
    if _posting(args) and not environ.get("TAO_INSTAGRAM_ACCESS_TOKEN"):
        raise StateConflict("Verified Instagram token unavailable")


async def execute(args, settings: Settings, config: DailyJobConfig, environ):
    preflight(args, settings, config, environ)
    day = local_day(datetime.now(UTC))
    account = settings.azure_storage_account
    assert account
    async with AsyncExitStack() as stack:
        azure = await stack.enter_async_context(azure_storage_runtime(settings))

        async def table(name):
            return await stack.enter_async_context(
                TableClient(
                    f"https://{account}.table.core.windows.net",
                    name,
                    credential=azure.credential,
                    retry_total=0,
                    connection_timeout=10,
                    read_timeout=30,
                )
            )

        authority = LiveExecutionAuthority(
            config.policy, AzureLivePolicyAuthority(await table(config.grant_table))
        )
        c = WorkflowCoordinator(azure.coordinator.state, azure.artifacts, live_authority=authority)
        if args.generate:
            state_table = await table(config.daily_table)
            store = AzureExecutionStore(state_table, live=True, owner=config.policy.owner)
            budget = AzureOwnerDailyBudget(
                state_table,
                owner=config.policy.owner,
                policy=config.policy.budget,
                live_authority=authority,
            )
            runtime = LiveDailyRuntime(
                settings=settings,
                authority=authority,
                provider_policy=config.providers,
                budget=budget,
                store=store,
                coordinator=c,
                day=day,
            )
            result = await DailyLiveDriver(store, c, runtime, runtime, runtime).run(
                config.policy, day
            )
            output = {
                "day": day.isoformat(),
                "phase": result.phase.value,
                "attempt": result.attempt,
                "episode_ids": [str(e) for e in result.episode_ids],
                "published": False,
            }
            if result.phase == Phase.PUBLICATION_BLOCKED:
                state = await c.read_owned(result.episode_id, config.policy.owner)
                prepared, pointer = await prepare_live_m8(runtime, state)
                # Log only immutable IDs and scores, never full captions/script or secrets.
                output.update(
                    prepared_sha256=pointer.sha256,
                    prepared_key=pointer.key,
                    caption_sha256=prepared.intent.caption_sha256,
                    video_sha256=prepared.intent.video.sha256,
                    owner_publication_permit_required=config.standing_publication_grant_id is None,
                    publication_authorization_required=True,
                )
            return output
        permit_table = await table(config.publication_permits_table)
        if _standing(args):
            # Polling is read-only until today's owner-bound, complete, exact M8
            # artifact exists. Never start generation or backfill a previous day.
            store = AzureExecutionStore(
                await table(config.daily_table), live=True, owner=config.policy.owner
            )
            try:
                row = (await store.read(config.policy.budget.policy_id, day)).state
            except StateNotFound:
                return {"state": "WAITING_FOR_DAILY_GENERATION", "published": False}
            if row.phase != Phase.PUBLICATION_BLOCKED:
                return {
                    "state": "DAILY_CANDIDATE_NOT_READY",
                    "published": False,
                    "phase": row.phase.value,
                }
            state = await c.read_owned(row.episode_id, config.policy.owner)
        else:
            permits = AzurePermitReader(permit_table)
            permit = await permits.read(args.permit_id)
            permit.assert_current(permit.intent, datetime.now(UTC))
            if (
                permit.intent.owner != config.policy.owner
                or permit.intent.account_id != config.policy.instagram_account_id
            ):
                raise StateConflict("Publication permit is for another owner or account")
            state = await c.read_owned(permit.intent.episode_id, config.policy.owner)
        index = revision_key(str(state.episode_id), state.revision, "m8", "prepared-index.json")
        if _standing(args) and not await c.artifacts.exists(index):
            return {"state": "WAITING_FOR_M8", "published": False}
        pointer = BlobPointer.model_validate_json(await c.artifacts.get_bytes(index))
        prepared = PreparedM8.model_validate(await _json(c, pointer))
        if _standing(args):
            if (
                row.policy.live_policy_sha256 != config.policy.sha256
                or row.policy.instagram_account_id != config.policy.instagram_account_id
                or row.final_video_sha256 != prepared.intent.source_video.sha256
                or row.episode_id != prepared.intent.episode_id
            ):
                raise StateConflict("Standing candidate differs from durable daily selection")
            from backend.storage.instagram_publications import AzureStandingPermitReader

            permits = AzureStandingPermitReader(
                permit_table,
                intent=prepared.intent,
                policy_sha256=config.policy.sha256,
                grant_id=config.standing_publication_grant_id,
            )
            permit = await permits.read(permits.permit_id)
        if prepared.intent != permit.intent:
            raise StateConflict("Owner permit does not match selected M8 artifact")
        publication_ledger = AzurePublicationLedger(await table(config.publication_ledger_table))
        if _standing(args):
            # Polling must not re-probe a large video or contact Meta after an
            # already confirmed (or uncertain irreversible) publication attempt.
            try:
                prior = (await publication_ledger.read(permit)).record
            except PublishError:
                prior = None
            if prior is not None and (
                prior.phase == PublishPhase.CONTAINER_CREATED and prior.polls >= 5
            ):
                return {
                    "state": "POLL_LIMIT_EXHAUSTED",
                    "container_id": prior.container_id,
                    "media_id": None,
                    "permalink": None,
                    "published": False,
                }
            if prior is not None and prior.phase not in {
                PublishPhase.READY,
                PublishPhase.CONTAINER_CREATED,
            }:
                return {
                    "state": prior.phase.value.upper(),
                    "container_id": prior.container_id,
                    "media_id": prior.media_id,
                    "permalink": None,
                    "published": True
                    if prior.phase == PublishPhase.PUBLISHED
                    else (
                        None
                        if prior.phase
                        in {
                            PublishPhase.CREATE_PENDING,
                            PublishPhase.PUBLISH_PENDING,
                            PublishPhase.PUBLISHED_UNKNOWN,
                        }
                        else False
                    ),
                }
        video = await verify_prepared_m8(c, state, prepared)

        async def revalidate(intent):
            current = await c.read_owned(state.episode_id, config.policy.owner)
            # Pointer and prepared record are immutable; reconstruct every upstream hash.
            await verify_prepared_m8(c, current, prepared)
            return prepared.intent

        pub_config = Config(
            expected_user_id=config.policy.instagram_account_id,
            enabled=True,
            staging_host=f"{account}.blob.core.windows.net",
            granted_scopes=frozenset(config.instagram_scope_verified),
            token_expires_at=config.instagram_token_expires_at,
            token_nonexpiring_verified=config.instagram_token_nonexpiring_verified,
        )
        staging_client = await stack.enter_async_context(
            BlobServiceClient(
                f"https://{account}.blob.core.windows.net",
                credential=azure.credential,
                retry_total=0,
                connection_timeout=10,
                read_timeout=30,
            )
        )
        publisher = LivePublisher(
            pub_config,
            graph=MetaGraphHTTP(version=pub_config.version, account_id=pub_config.expected_user_id),
            ledger=publication_ledger,
            permits=permits,
            stager=AzureBlobStager(
                staging_client, account=account, container=config.staging_container
            ),
            staging_container=config.staging_container,
            token=lambda: environ["TAO_INSTAGRAM_ACCESS_TOKEN"],
            owner_key=config.policy.owner.key,
            revalidate=revalidate,
        )
        outcome = await publisher.run(
            permit_id=permit.permit_id,
            intent=prepared.intent,
            video=video,
            caption=prepared.caption,
        )
        return {
            "state": outcome.state,
            "container_id": outcome.container_id,
            "media_id": outcome.media_id,
            "permalink": outcome.permalink,
            "published": True
            if outcome.state == "PUBLISHED"
            else (
                None
                if outcome.state in {"CREATE_PENDING", "PUBLISH_PENDING", "PUBLISHED_UNKNOWN"}
                else False
            ),
        }


def main():
    args = parse_args()
    try:
        config = DailyJobConfig.model_validate_json(
            os.environ.get("TAO_DAILY_CONFIGURATION_JSON", "{}")
        )
        result = asyncio.run(execute(args, get_settings(), config, os.environ))
    except Exception:
        # Diagnostics must not include raw source, model/Meta payload, token or SAS.
        print(
            json.dumps(
                {
                    "status": "daily_live_job_blocked_or_failed",
                    "published": None if _posting(args) else False,
                    "publication_not_verified": _posting(args),
                }
            )
        )
        raise SystemExit(1) from None
    print(json.dumps(result))
    if _posting(args) and not result.get("published"):
        if not _standing(args) or result.get("state") not in {
            "WAITING_FOR_DAILY_GENERATION",
            "DAILY_CANDIDATE_NOT_READY",
            "WAITING_FOR_M8",
            "READY",
            "CONTAINER_CREATED",
        }:
            raise SystemExit(1)
    if args.generate and result.get("phase") not in (
        Phase.PUBLICATION_BLOCKED.value,
        Phase.SKIPPED.value,
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
