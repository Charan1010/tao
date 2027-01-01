from __future__ import annotations

import asyncio
from datetime import date
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.core.config import Settings, StudioMode
from backend.core.models import EpisodeStatus
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore, StateConflict
from backend.workflows.contracts import EpisodeInput, OwnerIdentity, Stage
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.daily import DailyTopic
from backend.workflows.daily_orchestration import (
    DailyDemoDriver,
    LocalExecutionStore,
    Phase,
    ScheduledPolicy,
)
from backend.workflows.draft import run_draft
from backend.workflows.produce_audio import begin_production, run_storyboard_and_audio
from backend.workflows.produce_visual import run_visual_stage
from tests.test_daily_approval import Judge
from tests.test_draft_workflow import QUESTIONS, make_runtime
from tests.test_produce_audio_workflow import runtime
from tests.test_produce_visual_workflow import visuals
from tests.test_workflow_state import manifest_for

DAY = date(2027, 1, 1)


class Seed:
    offline_only = True

    def __init__(self):
        self.calls = 0

    async def seed(self, day, history):
        self.calls += 1
        await asyncio.sleep(0)
        return DailyTopic(question=QUESTIONS["yoga"], theme="attention", corpus_hint="yoga")


class Dispatcher:
    """Actual M0–M6, recorded MCP + fake writer/speech/image. M7 synthetic manifest only."""

    offline_only = True

    def __init__(self, c, root, *, unknown=False, reject_once=False):
        self.c, self.root = c, root
        self.drafts = self.produces = 0
        self.unknown, self.reject_once = unknown, reject_once

    @property
    def settings(self):
        return Settings(_env_file=None, studio_data_dir=self.root)

    async def draft(self, state):
        self.drafts += 1
        if self.unknown:
            raise TimeoutError("unknown dispatch")
        if self.reject_once and self.drafts == 1:
            await self.c.mark_launch_failed(state.episode_id, state.revision, state.active_run_id)
            return
        await run_draft(
            self.c,
            episode_id=state.episode_id,
            revision=state.revision,
            run_id=state.active_run_id,
            settings=self.settings,
            runtime=make_runtime("yoga"),
        )

    async def produce(self, state):
        self.produces += 1
        work = await begin_production(
            self.c,
            episode_id=state.episode_id,
            revision=state.revision,
            run_id=state.active_run_id,
            settings=self.settings,
            mode=StudioMode.DEMO,
        )
        result = await run_storyboard_and_audio(work, self.settings, runtime())
        assert result.next_stage == Stage.M6
        result = await run_visual_stage(work, visuals())
        assert result.next_stage == Stage.M7
        # Synthetic fake renderer manifest: never passed off as actual video quality verification.
        await self.c.publish_stage(await manifest_for(self.c, result, Stage.M7), work.claim_id)


def setup(root, *, enabled=True, unknown=False, reject_once=False):
    c = WorkflowCoordinator(
        LocalStateStore(root), LocalArtifactStore(root), autonomous_demo_enabled=True
    )
    policy = ScheduledPolicy(
        policy_id="tao-test",
        owner=OwnerIdentity(tenant_id=uuid4(), object_id=uuid4()),
        instagram_account_id="12345",
        enabled=enabled,
        target_seconds=75,
        max_images=10,
    )
    seed = Seed()
    dispatcher = Dispatcher(c, root, unknown=unknown, reject_once=reject_once)
    judge = Judge()
    store = LocalExecutionStore(root)
    return c, policy, seed, dispatcher, judge, store


async def test_scheduled_seed_draft_machine_approval_produce_and_publication_gate(tmp_path):
    c, policy, seed, dispatcher, judge, store = setup(tmp_path)
    driver = DailyDemoDriver(store, c, seed, dispatcher, judge)
    result = await driver.run(policy, DAY)
    assert result.phase == Phase.PUBLICATION_BLOCKED
    assert result.blocked_reason == "synthetic_demo_never_publish"
    assert result.final_video_sha256
    episode = await c.read_owned(result.episode_id, policy.owner)
    assert episode.status == EpisodeStatus.COMPLETE
    assert episode.approval.source == "machine_offline"
    assert not episode.approval.authorize_paid_calls
    assert episode.approval.review_proof is not None
    assert await c.artifacts.exists(episode.approval.review_proof.key)
    assert (seed.calls, dispatcher.drafts, dispatcher.produces, len(judge.requests)) == (1, 1, 1, 1)
    # Restart with a new store, same durable policy/day, does not dispatch or judge again.
    restarted = DailyDemoDriver(LocalExecutionStore(tmp_path), c, seed, dispatcher, judge)
    assert await restarted.run(policy, DAY) == result
    assert (seed.calls, dispatcher.drafts, dispatcher.produces, len(judge.requests)) == (1, 1, 1, 1)


async def test_unknown_draft_does_not_retry_on_restart(tmp_path):
    c, policy, seed, dispatcher, judge, store = setup(tmp_path, unknown=True)
    driver = DailyDemoDriver(store, c, seed, dispatcher, judge)
    result = await driver.run(policy, DAY)
    assert result.phase == Phase.DRAFT_PENDING
    assert await driver.run(policy, DAY) == result
    assert dispatcher.drafts == 1 and dispatcher.produces == 0
    assert not judge.requests


async def test_confirmed_rejected_launch_retries_only_once(tmp_path):
    c, policy, seed, dispatcher, judge, store = setup(tmp_path, reject_once=True)
    result = await DailyDemoDriver(store, c, seed, dispatcher, judge).run(policy, DAY)
    assert result.phase == Phase.PUBLICATION_BLOCKED
    assert result.attempt == 2
    assert len(result.episode_ids) == 2
    failed = await c.read_owned(result.episode_ids[0], policy.owner)
    assert failed.status == EpisodeStatus.FAILED
    assert seed.calls == 1 and dispatcher.drafts == 2 and dispatcher.produces == 1


async def test_concurrent_same_day_does_not_dispatch_twice(tmp_path):
    c, policy, seed, dispatcher, judge, store = setup(tmp_path)
    driver = DailyDemoDriver(store, c, seed, dispatcher, judge)
    await asyncio.gather(driver.run(policy, DAY), driver.run(policy, DAY))
    assert (await driver.run(policy, DAY)).phase == Phase.PUBLICATION_BLOCKED
    assert seed.calls == 1 and dispatcher.drafts == 1 and dispatcher.produces == 1


async def test_disabled_and_live_authorization_rejected_before_seed(tmp_path):
    c, policy, seed, dispatcher, judge, store = setup(tmp_path, enabled=False)
    with pytest.raises(StateConflict, match="disabled"):
        await DailyDemoDriver(store, c, seed, dispatcher, judge).run(policy, DAY)
    with pytest.raises(ValidationError):
        ScheduledPolicy.model_validate({**policy.model_dump(), "authorize_live": True})
    with pytest.raises(ValidationError):
        ScheduledPolicy.model_validate({**policy.model_dump(), "authorize_publication": True})
    assert seed.calls == dispatcher.drafts == dispatcher.produces == 0


async def test_manual_episode_cannot_use_machine_approval(tmp_path):
    c, policy, seed, dispatcher, judge, store = setup(tmp_path)
    episode = await c.create_episode(
        policy.owner, EpisodeInput(question=QUESTIONS["yoga"]), idempotency_key="manual"
    )
    with pytest.raises(StateConflict, match="not implemented"):
        await c.approve_autonomous_demo(episode.state.episode_id, policy.owner, judge)


async def test_same_question_next_day_is_blocked_before_dispatch(tmp_path):
    c, policy, seed, dispatcher, judge, store = setup(tmp_path)
    driver = DailyDemoDriver(store, c, seed, dispatcher, judge)
    assert (await driver.run(policy, DAY)).phase == Phase.PUBLICATION_BLOCKED
    assert (await driver.run(policy, date(2027, 1, 2))).phase == Phase.SKIPPED
    assert dispatcher.drafts == dispatcher.produces == 1


async def test_machine_judge_rejection_never_produces(tmp_path):
    c, policy, seed, dispatcher, _, store = setup(tmp_path)
    result = await DailyDemoDriver(
        store, c, seed, dispatcher, Judge(mutate={"hook_and_payoff": 2})
    ).run(policy, DAY)
    assert result.phase == Phase.FAILED
    assert result.blocked_reason == "machine_review_not_confirmed"
    assert dispatcher.drafts == 1 and dispatcher.produces == 0
    episode = await c.read_owned(result.episode_id, policy.owner)
    assert episode.approval is None


async def test_driver_accepts_bounded_llm_seed_adapter(tmp_path):
    from backend.workflows.daily_llm import DailyTopicGenerator, LlmSeedSource
    from tests.test_daily_llm import FakeModel, adapter

    c, policy, _, dispatcher, judge, store = setup(tmp_path)
    # Same normalized question from the scripted model is deduplicated before selection.
    question = QUESTIONS["yoga"]
    fake = FakeModel(
        {
            "candidates": [
                {"question": q, "theme": "attention", "corpus_hint": "yoga"}
                for q in (question, question.upper(), question.replace("?", " ?"))
            ]
        }
    )
    source = LlmSeedSource(DailyTopicGenerator(adapter(tmp_path, fake)))
    result = await DailyDemoDriver(store, c, source, dispatcher, judge).run(policy, DAY)
    assert result.phase == Phase.PUBLICATION_BLOCKED
    assert len(fake.calls) == 1 and dispatcher.drafts == dispatcher.produces == 1


async def test_non_offline_executor_rejected_before_seed(tmp_path):
    c, policy, seed, dispatcher, judge, store = setup(tmp_path)
    dispatcher.offline_only = False
    with pytest.raises(StateConflict, match="Non-offline"):
        await DailyDemoDriver(store, c, seed, dispatcher, judge).run(policy, DAY)
    assert seed.calls == dispatcher.drafts == dispatcher.produces == 0


async def prepared_machine_episode(tmp_path):
    from backend.workflows.contracts import AutonomousDemoBinding

    c, policy, _, dispatcher, judge, _ = setup(tmp_path)
    reservation = await c.reserve_autonomous_demo(
        policy.owner,
        EpisodeInput(question=QUESTIONS["yoga"], target_seconds=75),
        AutonomousDemoBinding(policy_id=policy.policy_id, local_day=DAY, attempt=1),
    )
    await dispatcher.draft(reservation.state)
    approved = await c.approve_autonomous_demo(reservation.state.episode_id, policy.owner, judge)
    return c, policy, approved


async def test_disabled_coordinator_cannot_claim_machine_approved_production(tmp_path):
    from backend.core.models import JobMode

    c, policy, approved = await prepared_machine_episode(tmp_path)
    disabled = WorkflowCoordinator(c.state, c.artifacts)
    with pytest.raises(StateConflict, match="claim disabled"):
        await disabled.claim(
            approved.episode_id, approved.revision, approved.active_run_id, JobMode.PRODUCE, uuid4()
        )


@pytest.mark.parametrize("mutation", ["threshold", "blocker", "m2", "context", "evidence"])
async def test_machine_claim_revalidates_forged_proof(tmp_path, mutation):
    import json

    from backend.core.models import JobMode
    from backend.storage.interface import json_bytes, revision_key, sha256_hex
    from backend.workflows.contracts import BlobPointer

    c, policy, approved = await prepared_machine_episode(tmp_path)
    data = json.loads(await c.artifacts.get_bytes(approved.approval.review_proof.key))
    if mutation == "threshold":
        data["assessment"]["source_alignment"] = 1
    elif mutation == "blocker":
        data["assessment"]["blocking_issues"] = ["unsupported quote"]
    elif mutation == "m2":
        data["m2_sha256"] = "a" * 64
    elif mutation == "context":
        data["context_sha256"] = data["assessment"]["context_sha256"] = "a" * 64
    elif mutation == "evidence":
        data["verified_evidence_ids"] = data["assessment"]["evidence_ids"] = ["E99"]
    payload = json_bytes(data)
    key = revision_key(
        str(approved.episode_id), approved.revision, "daily-review", f"{sha256_hex(payload)}.json"
    )
    artifact = await c.artifacts.put_bytes(key, payload, content_type="application/json")
    # Simulate corrupted state pointing to a forged but internally hash-valid proof.
    snapshot = await c.state.read(approved.episode_id)
    modified = snapshot.state.model_copy(deep=True)
    modified.approval.review_proof = BlobPointer(
        key=artifact.key,
        sha256=artifact.sha256,
        size=artifact.size,
        content_type=artifact.content_type,
    )
    await c.state.compare_exchange(snapshot, modified)
    with pytest.raises(StateConflict):
        await c.claim(
            approved.episode_id, approved.revision, approved.active_run_id, JobMode.PRODUCE, uuid4()
        )


async def test_azure_execution_and_bound_m8_metadata(tmp_path):
    import json
    from types import SimpleNamespace

    from backend.storage.daily_execution_azure import AzureExecutionStore
    from backend.workflows.daily_metadata import package_daily_demo
    from tests.test_daily_azure import FakeTable

    c, policy, seed, dispatcher, judge, _ = setup(tmp_path)
    table = FakeTable()
    store = AzureExecutionStore(table)
    result = await DailyDemoDriver(store, c, seed, dispatcher, judge).run(policy, DAY)
    episode = await c.read_owned(result.episode_id, policy.owner)

    class MetadataModel:
        offline_only = True

        async def complete(self, messages, **kwargs):
            payload = json.loads(messages[-1]["content"])
            first = payload["segments"][0]
            second = payload["segments"][-1]
            return SimpleNamespace(
                content=json.dumps(
                    {
                        "title": "Find a calmer way to focus",
                        "caption": "An everyday reflection on attention.",
                        "hashtags": ["#Yoga", "#Attention", "#Reflection"],
                        "grounding": [
                            {
                                "field": field,
                                "segment_id": beat["id"],
                                "source_excerpt": beat["narration"],
                                "evidence_ids": beat["evidence_ids"],
                            }
                            for field, beat in (("title", first), ("caption", second))
                        ],
                    }
                )
            )

    metadata = await package_daily_demo(c, episode, MetadataModel())
    assert metadata.video_sha256 == result.final_video_sha256
    assert metadata.script_sha256 == episode.approval.script.sha256
    assert metadata.needs_semantic_review
    assert (
        await DailyDemoDriver(AzureExecutionStore(table), c, seed, dispatcher, judge).run(
            policy, DAY
        )
        == result
    )
    assert (seed.calls, dispatcher.drafts, dispatcher.produces) == (1, 1, 1)

    model = MetadataModel()
    model.offline_only = False
    with pytest.raises(StateConflict):
        await package_daily_demo(c, episode, model)
