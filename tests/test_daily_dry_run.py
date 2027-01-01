from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import ValidationError

from backend.storage.daily import LocalDailyStore
from backend.storage.workflow_state import StateConflict, VersionConflict
from backend.workflows.daily import (
    DailyDryRun,
    DailyPhase,
    DailyState,
    DailyTopic,
    RotatingTopicSelector,
    local_day,
)

NOW = datetime(2027, 1, 1, 11, 30, tzinfo=UTC)
TOPIC = DailyTopic(
    question="How can we make a good choice?",
    theme="choice",
    corpus_hint="gita",
)


def test_ist_date_and_naive_rejection():
    assert local_day(datetime(2027, 1, 1, 18, 30, tzinfo=UTC)) == date(2027, 1, 2)
    assert local_day(NOW) == date(2027, 1, 1)
    with pytest.raises(ValueError):
        local_day(datetime(2027, 1, 1))


def test_exact_duplicate_is_normalized():
    same = TOPIC.model_copy(update={"question": "HOW  CAN WE MAKE A GOOD CHOICE ?"})
    assert TOPIC.fingerprint == same.fingerprint


async def test_same_day_persists_and_restart_does_not_change_topic(tmp_path):
    first = await DailyDryRun(LocalDailyStore(tmp_path), RotatingTopicSelector()).run(
        "tao-test", now=NOW
    )
    again = await DailyDryRun(LocalDailyStore(tmp_path), RotatingTopicSelector((TOPIC,))).run(
        "tao-test", now=NOW + timedelta(minutes=30)
    )
    assert first.created
    assert not again.created
    assert first.snapshot == again.snapshot
    assert again.snapshot.state.phase == DailyPhase.SIMULATED
    assert again.snapshot.state.dry_run
    assert again.snapshot.version == "2"


async def test_concurrent_planners_only_reserve_one_topic(tmp_path):
    store_a, store_b = LocalDailyStore(tmp_path), LocalDailyStore(tmp_path)
    alternative = DailyTopic(
        question="How does attention shape action?", theme="attention", corpus_hint="yoga"
    )
    result = await asyncio.gather(
        DailyDryRun(store_a, RotatingTopicSelector((TOPIC,))).run("tao-test", now=NOW),
        DailyDryRun(store_b, RotatingTopicSelector((alternative,))).run("tao-test", now=NOW),
    )
    assert sum(r.created for r in result) == 1
    assert result[0].snapshot == result[1].snapshot
    assert result[0].snapshot.version == "2"


async def test_resume_reserved_topic_and_reject_stale_or_changed_state(tmp_path):
    store = LocalDailyStore(tmp_path)
    planned = DailyState(
        policy_id="tao-test",
        local_day=local_day(NOW),
        topic=TOPIC,
        phase=DailyPhase.PLANNED,
        created_at=NOW,
    )
    reservation = await store.create(planned)
    change = planned.model_copy(
        update={
            "phase": DailyPhase.SIMULATED,
            "completed_at": NOW,
            "topic": TOPIC.model_copy(update={"question": "What does a different choice mean?"}),
        }
    )
    with pytest.raises(StateConflict):
        await store.compare_exchange(reservation.snapshot, change)
    result = await DailyDryRun(store, RotatingTopicSelector()).run("tao-test", now=NOW)
    assert result.snapshot.state.topic == TOPIC
    assert not result.created
    with pytest.raises(VersionConflict):
        await store.compare_exchange(reservation.snapshot, result.snapshot.state)
    with pytest.raises(StateConflict):
        await store.compare_exchange(result.snapshot, result.snapshot.state)


async def test_dedupes_across_days_and_abstains_on_exhaustion(tmp_path):
    store = LocalDailyStore(tmp_path)
    driver = DailyDryRun(store, RotatingTopicSelector((TOPIC,)))
    a = await driver.run("tao-test", now=NOW)
    b = await driver.run("tao-test", now=NOW + timedelta(days=1))
    assert a.snapshot.state.topic == TOPIC
    assert b.snapshot.state.phase == DailyPhase.SKIPPED
    assert b.snapshot.state.reason == "no_distinct_topic"
    assert b.snapshot.state.topic is None
    # Different policies have independent dry-run histories.
    c = await driver.run("different-policy", now=NOW + timedelta(days=1))
    assert c.snapshot.state.topic == TOPIC


async def test_coordinator_enforces_dedupe_even_if_selector_bad(tmp_path):
    class BadSelector:
        def select(self, day, recent):
            return TOPIC

    store = LocalDailyStore(tmp_path)
    driver = DailyDryRun(store, BadSelector())
    await driver.run("tao-test", now=NOW)
    next_day = await driver.run("tao-test", now=NOW + timedelta(days=1))
    assert next_day.snapshot.state.phase == DailyPhase.SKIPPED


def test_state_cannot_enable_live_or_invalid_transitions():
    with pytest.raises(ValidationError, match="cannot authorize"):
        DailyState(
            policy_id="tao-test",
            local_day=local_day(NOW),
            topic=TOPIC,
            phase=DailyPhase.PLANNED,
            created_at=NOW,
            dry_run=False,
        )
    with pytest.raises(ValidationError):
        DailyState(
            policy_id="tao-test",
            local_day=local_day(NOW),
            topic=TOPIC,
            phase=DailyPhase.SIMULATED,
            created_at=NOW,
        )


async def test_history_is_windowed_and_theme_rotates(tmp_path):
    store = LocalDailyStore(tmp_path)
    driver = DailyDryRun(store, RotatingTopicSelector())
    first = await driver.run("tao-test", now=NOW)
    second = await driver.run("tao-test", now=NOW + timedelta(days=1))
    assert first.snapshot.state.topic.theme != second.snapshot.state.topic.theme
    assert first.snapshot.state.topic.corpus_hint != second.snapshot.state.topic.corpus_hint
    assert len(await store.recent("tao-test", date(2027, 1, 3), days=2)) == 2
    assert len(await store.recent("tao-test", date(2027, 1, 3), days=1)) == 1


async def test_cannot_create_completed_state_without_reservation(tmp_path):
    with pytest.raises(StateConflict, match="before reservation"):
        await LocalDailyStore(tmp_path).create(
            DailyState(
                policy_id="tao-test",
                local_day=local_day(NOW),
                topic=TOPIC,
                phase=DailyPhase.SIMULATED,
                created_at=NOW,
                completed_at=NOW,
            )
        )
