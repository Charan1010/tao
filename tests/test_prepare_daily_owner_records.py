"""Offline owner record preparation; never connects to Azure."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.storage.daily_live_authority import GenerationGrant
from backend.storage.interface import json_bytes, revision_key, sha256_hex
from backend.workflows.contracts import BlobPointer
from backend.workflows.daily import IST
from backend.workflows.daily_live_metadata import PreparedM8
from backend.workflows.instagram_publish_contracts import PublishPermit
from scripts.prepare_daily_owner_records import (
    GEN_CONFIRM,
    PUBLISH_CONFIRM,
    generation_record,
    normalize_configuration,
    publication_record,
)
from tests.test_daily_live_job import configured
from tests.test_instagram_live import CAPTION, intent

NOW = datetime(2027, 1, 1, 12, tzinfo=UTC)


def test_normalize_config_exact_provider_digest(tmp_path):
    config, _ = configured(tmp_path)
    raw = config.model_dump(mode="json")
    raw["policy"]["provider_policy_sha256"] = None
    result = normalize_configuration(raw)
    assert result.policy.provider_policy_sha256 == result.providers.sha256
    assert result.policy.sha256 == config.policy.sha256
    raw["policy"]["provider_policy_sha256"] = "a" * 64
    with pytest.raises(ValueError):
        normalize_configuration(raw)


def test_grant_requires_explicit_confirmation_and_single_day(tmp_path):
    config, _ = configured(tmp_path)
    start, expiry = NOW, NOW + timedelta(hours=1)
    row = generation_record(
        config,
        start=start,
        expiry=expiry,
        confirmation=GEN_CONFIRM,
        now=NOW,
    )
    grant = GenerationGrant.model_validate_json(row["Payload"])
    assert row["PartitionKey"] == "owner-generation-grants"
    assert row["RowKey"] == config.policy.budget.policy_id
    assert grant.enabled and grant.policy_sha256 == config.policy.sha256
    with pytest.raises(ValueError):
        generation_record(config, start=start, expiry=expiry, confirmation="yes", now=NOW)
    with pytest.raises(ValueError):
        generation_record(
            config,
            start=start,
            expiry=NOW + timedelta(hours=12),
            confirmation=GEN_CONFIRM,
            now=NOW,
        )


def test_exact_publication_record_requires_digest_owner_and_confirmation(tmp_path):
    config, _ = configured(tmp_path)
    i = intent().model_copy(
        update={
            "owner": config.policy.owner,
            "policy_id": config.policy.budget.policy_id,
            "account_id": config.policy.instagram_account_id,
            "local_day": NOW.astimezone(IST).date(),
        }
    )

    def pointer(role, sha):
        return BlobPointer(
            key=revision_key(str(i.episode_id), i.revision, "m8", role + ".json"),
            sha256=sha,
            size=100,
            content_type="application/json",
        )

    prepared = PreparedM8(
        intent=i,
        caption=CAPTION,
        metadata=pointer("metadata", i.metadata_sha256),
        semantic_review=pointer("review", i.semantic_review_sha256),
        derivative_proof=pointer("derivative", i.derivative_proof_sha256),
    )
    raw = json_bytes(prepared.model_dump(mode="json"))
    row = publication_record(
        config,
        raw,
        prepared_sha256=sha256_hex(raw),
        expiry=NOW + timedelta(minutes=30),
        confirmation=PUBLISH_CONFIRM,
        now=NOW,
    )
    p = PublishPermit.model_validate_json(row["Payload"])
    assert row["PartitionKey"] == "owner-publication-permits"
    assert row["RowKey"] == str(p.permit_id)
    assert p.intent == i and p.approved_by == config.policy.owner
    with pytest.raises(ValueError):
        publication_record(
            config,
            raw,
            prepared_sha256="1" * 64,
            expiry=NOW + timedelta(minutes=30),
            confirmation=PUBLISH_CONFIRM,
            now=NOW,
        )
    with pytest.raises(ValueError):
        publication_record(
            config,
            raw,
            prepared_sha256=sha256_hex(raw),
            expiry=NOW + timedelta(minutes=30),
            confirmation=GEN_CONFIRM,
            now=NOW,
        )
    tampered = prepared.model_copy(update={"caption": "wrong"})
    bad_raw = json_bytes(tampered.model_dump(mode="json"))
    with pytest.raises(ValueError):
        publication_record(
            config,
            bad_raw,
            prepared_sha256=sha256_hex(bad_raw),
            expiry=NOW + timedelta(minutes=30),
            confirmation=PUBLISH_CONFIRM,
            now=NOW,
        )


def test_standing_owner_records_explicit_prospective_and_token_coverage(tmp_path):
    from backend.workflows.instagram_publish_contracts import StandingPublicationGrant
    from scripts.prepare_daily_owner_records import (
        STANDING_GEN_CONFIRM,
        STANDING_PUBLISH_CONFIRM,
        standing_generation_record,
        standing_publication_record,
    )

    config, _ = configured(tmp_path)
    start, expiry = NOW + timedelta(minutes=5), NOW + timedelta(days=7)
    row = standing_generation_record(
        config,
        start=start,
        expiry=expiry,
        confirmation=STANDING_GEN_CONFIRM,
        now=NOW,
    )
    grant = GenerationGrant.model_validate_json(row["Payload"])
    assert grant.policy_sha256 == config.policy.sha256
    assert grant.enabled
    with pytest.raises(ValueError):
        standing_generation_record(
            config,
            start=start,
            expiry=NOW + timedelta(days=32),
            confirmation=STANDING_GEN_CONFIRM,
            now=NOW,
        )
    with pytest.raises(ValueError):
        standing_publication_record(
            config,
            start=start,
            expiry=expiry,
            confirmation=STANDING_PUBLISH_CONFIRM,
            now=NOW,
        )
    config = config.model_copy(
        update={
            "instagram_scope_verified": ("instagram_basic", "instagram_content_publish"),
            "instagram_token_expires_at": expiry + timedelta(minutes=1),
        }
    )
    row = standing_publication_record(
        config,
        start=start,
        expiry=expiry,
        confirmation=STANDING_PUBLISH_CONFIRM,
        now=NOW,
    )
    grant = StandingPublicationGrant.model_validate_json(row["Payload"])
    assert row["PartitionKey"] == "owner-standing-publication-grants"
    assert row["RowKey"] == str(grant.grant_id)
    assert grant.generation_policy_sha256 == config.policy.sha256
    assert grant.max_daily_posts == 1 and grant.enabled
    assert grant.approved_by == config.policy.owner
    with pytest.raises(ValueError):
        standing_publication_record(
            config,
            start=start,
            expiry=expiry,
            confirmation=PUBLISH_CONFIRM,
            now=NOW,
        )
