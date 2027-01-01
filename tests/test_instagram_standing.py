"""Standing authorization is bounded, exact, read-only and independently revocable."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from backend.providers.instagram import PublishError
from backend.storage.instagram_publications import AzurePermitReader, AzureStandingPermitReader
from backend.workflows.instagram_publish_contracts import (
    StandingPublicationGrant,
    derive_standing_permit,
)
from tests.test_instagram_live import (
    CAPTION,
    DATA,
    NOW,
    AtomicTable,
    intent,
    make,
    posts,
    run,
)

POLICY_SHA = "1" * 64


def standing(i, *, enabled=True, days=5):
    start = NOW - timedelta(days=1)
    return StandingPublicationGrant(
        grant_id=uuid4(),
        owner=i.owner,
        approved_by=i.owner,
        policy_id=i.policy_id,
        generation_policy_sha256=POLICY_SHA,
        account_id=i.account_id,
        approved_at=start - timedelta(minutes=1),
        starts_at=start,
        expires_at=start + timedelta(days=days),
        enabled=enabled,
    )


def row(grant):
    return {
        "PartitionKey": "owner-standing-publication-grants",
        "RowKey": str(grant.grant_id),
        "Payload": grant.model_dump_json(),
    }


def test_standing_deterministic_daily_window_and_distinct_provenance():
    i = intent()
    grant = standing(i)
    a = derive_standing_permit(grant, i, policy_sha256=POLICY_SHA, now=NOW)
    b = derive_standing_permit(grant, i, policy_sha256=POLICY_SHA, now=NOW + timedelta(hours=1))
    assert a == b
    assert a.source == "owner_standing"
    assert a.standing_grant_id == grant.grant_id and a.standing_grant_sha256 == grant.sha256
    assert a.approved_at == datetime(2026, 12, 31, 18, 30, tzinfo=UTC)
    assert a.expires_at == datetime(2027, 1, 1, 18, 30, tzinfo=UTC)
    with pytest.raises(ValueError):
        a.assert_current(i, a.expires_at)
    with pytest.raises(ValueError):
        derive_standing_permit(grant, i, policy_sha256="2" * 64, now=NOW)
    with pytest.raises(ValueError):
        derive_standing_permit(grant, i, policy_sha256=POLICY_SHA, now=NOW + timedelta(days=1))
    with pytest.raises(ValueError):
        standing(i, days=32)


async def test_standing_reader_rechecks_revocation_and_cannot_be_one_shot():
    i = intent()
    grant = standing(i)
    table = AtomicTable()
    table.put(row(grant))
    reader = AzureStandingPermitReader(table, i, POLICY_SHA, grant.grant_id, clock=lambda: NOW)
    candidate = await reader.read(reader.permit_id)
    assert candidate == await AzureStandingPermitReader(
        table, i, POLICY_SHA, grant.grant_id, clock=lambda: NOW
    ).read(reader.permit_id)
    with pytest.raises(PublishError):
        await reader.read(uuid4())
    # One-shot reading cannot confuse derived standing authority with direct approval.
    table.put(
        {
            "PartitionKey": "owner-publication-permits",
            "RowKey": str(candidate.permit_id),
            "Payload": candidate.model_dump_json(),
        }
    )
    with pytest.raises(PublishError):
        await AzurePermitReader(table).read(candidate.permit_id)
    table.put(row(grant.model_copy(update={"enabled": False})))
    with pytest.raises(PublishError):
        await reader.read(reader.permit_id)


async def test_standing_one_per_day_and_exact_candidate():
    i, _, publisher, table, graph, _ = make()
    grant = standing(i)
    auth = AtomicTable()
    auth.put(row(grant))
    reader = AzureStandingPermitReader(auth, i, POLICY_SHA, grant.grant_id, clock=lambda: NOW)
    publisher.permits = reader
    p = await reader.read(reader.permit_id)
    assert (await run(publisher, i, p)).state == "PUBLISHED"
    assert len(posts(graph)) == 2
    assert (await run(publisher, i, p)).state == "PUBLISHED"
    assert len(posts(graph)) == 2
    other = intent(data=b"new video", caption="different").model_copy(update={"owner": i.owner})
    other_reader = AzureStandingPermitReader(
        auth, other, POLICY_SHA, grant.grant_id, clock=lambda: NOW
    )
    other_p = await other_reader.read(other_reader.permit_id)
    assert other_p.permit_id != p.permit_id
    with pytest.raises(PublishError):
        await publisher.ledger.reserve(other_p)
    assert len(table.rows) == 4


async def test_edited_standing_grant_mid_run_prevents_post():
    i, _, publisher, _, graph, stager = make()
    grant = standing(i)
    auth = AtomicTable()
    auth.put(row(grant))
    reader = AzureStandingPermitReader(auth, i, POLICY_SHA, grant.grant_id, clock=lambda: NOW)
    publisher.permits = reader
    p = await reader.read(reader.permit_id)
    original = stager.stage

    async def change(i, data):
        receipt = await original(i, data)
        auth.put(row(grant.model_copy(update={"expires_at": grant.expires_at - timedelta(days=1)})))
        return receipt

    stager.stage = change
    with pytest.raises(PublishError):
        await publisher.run(permit_id=p.permit_id, intent=i, video=DATA, caption=CAPTION)
    assert not posts(graph)
