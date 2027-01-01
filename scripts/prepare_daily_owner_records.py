"""Offline preparation of exact owner-reviewable daily records; NEVER writes Azure."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from backend.daily_live_job import DailyJobConfig
from backend.storage.daily_live_authority import GenerationGrant
from backend.storage.interface import sha256_hex
from backend.workflows.daily import IST
from backend.workflows.daily_live_metadata import PreparedM8
from backend.workflows.instagram_publish_contracts import PublishPermit, StandingPublicationGrant

GEN_CONFIRM = "AUTHORIZE ONE TAO GENERATION PILOT"
PUBLISH_CONFIRM = "AUTHORIZE EXACT TAO INSTAGRAM POST"
STANDING_GEN_CONFIRM = "AUTHORIZE BOUNDED DAILY TAO GENERATION"
STANDING_PUBLISH_CONFIRM = "AUTHORIZE BOUNDED DAILY TAO PUBLICATION"


def normalize_configuration(raw: dict) -> DailyJobConfig:
    candidate = DailyJobConfig.model_validate(raw)
    policy = candidate.policy
    providers = candidate.providers
    if (
        candidate.daily_table != "TaoDailyState"
        or candidate.grant_table != "TaoGenerationGrants"
        or candidate.publication_permits_table != "TaoPublicationPermits"
        or candidate.publication_ledger_table != "TaoPublicationLedger"
        or candidate.staging_container != "tao-instagram-staging"
    ):
        raise ValueError(
            "Owner configuration must match the deployed least-privileged resource names"
        )
    if (
        policy.enabled
        and policy.allow_generation
        and (
            providers.limits.version != policy.budget.version
            or providers.text_price.version != policy.budget.version
            or providers.judge_text_price is None
            or providers.judge_text_price.version != policy.budget.version
            or not providers.judge_openai_deployment
        )
    ):
        raise ValueError(
            "Owner pilot requires pinned independent judge and one reviewed price version"
        )
    provider_sha = providers.sha256
    if policy.provider_policy_sha256 not in (None, provider_sha):
        raise ValueError(
            "Supplied owner policy provider digest does not match reviewed provider envelope"
        )
    # This only supplies a digest. It never enables provider access or writes a grant.
    return candidate.model_copy(
        update={"policy": policy.model_copy(update={"provider_policy_sha256": provider_sha})}
    )


def _bounded_window(start: datetime, expiry: datetime, now: datetime) -> None:
    if (
        start.tzinfo is None
        or expiry.tzinfo is None
        or now.tzinfo is None
        or not start < expiry <= start + timedelta(hours=24)
        or expiry <= now
        or start.astimezone(IST).date()
        != (expiry - timedelta(microseconds=1)).astimezone(IST).date()
    ):
        raise ValueError("One-shot approval requires a current or future bounded single IST day")


def generation_record(
    config: DailyJobConfig,
    *,
    start: datetime,
    expiry: datetime,
    confirmation: str,
    now: datetime,
) -> dict:
    if (
        confirmation != GEN_CONFIRM
        or not config.policy.enabled
        or not config.policy.allow_generation
        or config.policy.provider_policy_sha256 != config.providers.sha256
    ):
        raise ValueError("Exact owner generation confirmation and enabled reviewed policy required")
    _bounded_window(start, expiry, now)
    grant = GenerationGrant(
        owner=config.policy.owner,
        policy_sha256=config.policy.sha256,
        starts_at=start,
        expires_at=expiry,
        enabled=True,
    )
    return {
        "PartitionKey": "owner-generation-grants",
        "RowKey": config.policy.budget.policy_id,
        "Payload": grant.model_dump_json(),
    }


def publication_record(
    config: DailyJobConfig,
    prepared_bytes: bytes,
    *,
    prepared_sha256: str,
    expiry: datetime,
    confirmation: str,
    now: datetime,
) -> dict:
    if confirmation != PUBLISH_CONFIRM or sha256_hex(prepared_bytes) != prepared_sha256:
        raise ValueError(
            "Exact reviewed prepared artifact digest and publication confirmation required"
        )
    prepared = PreparedM8.model_validate_json(prepared_bytes)
    intent = prepared.intent
    if (
        not config.policy.enabled
        or not config.policy.allow_generation
        or config.policy.provider_policy_sha256 != config.providers.sha256
        or intent.owner != config.policy.owner
        or intent.policy_id != config.policy.budget.policy_id
        or intent.account_id != config.policy.instagram_account_id
        or prepared.metadata.sha256 != intent.metadata_sha256
        or prepared.semantic_review.sha256 != intent.semantic_review_sha256
        or prepared.derivative_proof.sha256 != intent.derivative_proof_sha256
        or sha256_hex(prepared.caption.encode()) != intent.caption_sha256
        or now.astimezone(IST).date() != intent.local_day
    ):
        raise ValueError("Publication artifact does not match reviewed owner/account/metadata")
    _bounded_window(now, expiry, now)
    permit = PublishPermit(
        permit_id=uuid4(),
        intent=intent,
        approved_by=config.policy.owner,
        approved_at=now,
        expires_at=expiry,
    )
    # Offline helper does not independently review media. Owner must inspect the
    # actual video, title and caption; trusted runtime reconstructs source proofs.
    return {
        "PartitionKey": "owner-publication-permits",
        "RowKey": str(permit.permit_id),
        "Payload": permit.model_dump_json(),
    }


def _standing_window(start: datetime, expiry: datetime, now: datetime) -> None:
    if (
        start.tzinfo is None
        or expiry.tzinfo is None
        or now.tzinfo is None
        or not now <= start < expiry <= start + timedelta(days=31)
        or expiry > now + timedelta(days=31)
    ):
        raise ValueError("Standing approval is prospective and capped at 31 days")


def standing_generation_record(
    config: DailyJobConfig,
    *,
    start: datetime,
    expiry: datetime,
    confirmation: str,
    now: datetime,
) -> dict:
    if (
        confirmation != STANDING_GEN_CONFIRM
        or not config.policy.enabled
        or not config.policy.allow_generation
        or config.policy.provider_policy_sha256 != config.providers.sha256
    ):
        raise ValueError("Verified owner standing generation confirmation required")
    _standing_window(start, expiry, now)
    grant = GenerationGrant(
        owner=config.policy.owner,
        policy_sha256=config.policy.sha256,
        starts_at=start,
        expires_at=expiry,
        enabled=True,
    )
    return {
        "PartitionKey": "owner-generation-grants",
        "RowKey": config.policy.budget.policy_id,
        "Payload": grant.model_dump_json(),
    }


def standing_publication_record(
    config: DailyJobConfig,
    *,
    start: datetime,
    expiry: datetime,
    confirmation: str,
    now: datetime,
) -> dict:
    if (
        confirmation != STANDING_PUBLISH_CONFIRM
        or not config.policy.enabled
        or not config.policy.allow_generation
        or config.policy.provider_policy_sha256 != config.providers.sha256
        or not {"instagram_basic", "instagram_content_publish"}
        <= set(config.instagram_scope_verified)
        or (
            config.instagram_token_nonexpiring_verified
            and config.instagram_token_expires_at is not None
        )
        or (
            not config.instagram_token_nonexpiring_verified
            and (
                config.instagram_token_expires_at is None
                or config.instagram_token_expires_at < expiry
            )
        )
    ):
        raise ValueError("Verified bounded owner standing publication confirmation required")
    _standing_window(start, expiry, now)
    grant = StandingPublicationGrant(
        grant_id=uuid4(),
        owner=config.policy.owner,
        approved_by=config.policy.owner,
        policy_id=config.policy.budget.policy_id,
        generation_policy_sha256=config.policy.sha256,
        account_id=config.policy.instagram_account_id,
        approved_at=now,
        starts_at=start,
        expires_at=expiry,
        enabled=True,
    )
    return {
        "PartitionKey": "owner-standing-publication-grants",
        "RowKey": str(grant.grant_id),
        "Payload": grant.model_dump_json(),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in (
        "config",
        "generation-grant",
        "publication-permit",
        "standing-generation-grant",
        "standing-publication-grant",
    ):
        command = sub.add_parser(action)
        command.add_argument("--config", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
        if action != "config":
            command.add_argument("--expires-at", required=True, type=datetime.fromisoformat)
            command.add_argument("--confirm", required=True)
        if action in (
            "generation-grant",
            "standing-generation-grant",
            "standing-publication-grant",
        ):
            command.add_argument("--starts-at", required=True, type=datetime.fromisoformat)
        if action == "publication-permit":
            command.add_argument("--prepared", type=Path, required=True)
            command.add_argument("--prepared-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        cfg = normalize_configuration(json.loads(args.config.read_bytes()))
        now = datetime.now(UTC)
        if args.action == "config":
            output = cfg.model_dump(mode="json")
        elif args.action == "generation-grant":
            output = generation_record(
                cfg,
                start=args.starts_at,
                expiry=args.expires_at,
                confirmation=args.confirm,
                now=now,
            )
        elif args.action == "standing-generation-grant":
            output = standing_generation_record(
                cfg,
                start=args.starts_at,
                expiry=args.expires_at,
                confirmation=args.confirm,
                now=now,
            )
        elif args.action == "standing-publication-grant":
            output = standing_publication_record(
                cfg,
                start=args.starts_at,
                expiry=args.expires_at,
                confirmation=args.confirm,
                now=now,
            )
        else:
            output = publication_record(
                cfg,
                args.prepared.read_bytes(),
                prepared_sha256=args.prepared_sha256,
                expiry=args.expires_at,
                confirmation=args.confirm,
                now=now,
            )
        # Refuse accidental overwrite of a previously reviewed local artifact.
        with args.output.open("x", encoding="utf-8") as file:
            json.dump(output, file, indent=2, ensure_ascii=False)
            file.write("\n")
    except Exception:
        parser.exit(
            1, "Daily owner record preparation failed; no Azure access or write performed.\n"
        )
    print(
        json.dumps(
            {
                "status": "local_record_prepared_only",
                "owner_action_required": True,
                "policy_sha256": cfg.policy.sha256,
                "provider_policy_sha256": cfg.providers.sha256,
                "standing_publication_grant_id": (
                    output["RowKey"] if args.action == "standing-publication-grant" else None
                ),
            }
        )
    )


if __name__ == "__main__":
    main()
