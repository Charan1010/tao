"""Live-mode control-flow rehearsal with only recorded/fake transports."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from backend.core.config import Settings, StudioMode
from backend.core.models import JobMode
from backend.storage.daily_execution_azure import AzureExecutionStore
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import PRODUCE_STAGES
from backend.workflows.daily import DailyTopic, local_day
from backend.workflows.daily_orchestration import DailyLiveDriver, Phase
from backend.workflows.draft import run_draft
from tests.test_daily_budget_azure import AtomicTable
from tests.test_daily_live_policy import LiveJudgeFixture, setup
from tests.test_draft_workflow import QUESTIONS, make_runtime
from tests.test_workflow_state import manifest_for


class ExecutionTable(AtomicTable):
    async def query_entities(self, query, *, parameters):
        for (pk, day), row in self.rows.items():
            if pk == parameters["pk"] and parameters["start"] <= day < parameters["end"]:
                yield row

    async def update_entity(self, row, *, mode, etag, match_condition):
        key = row["PartitionKey"], row["RowKey"]
        if etag != self.rows[key].metadata["etag"]:
            raise self.conflict(412)
        entity = self.entity(row)
        self.rows[key] = entity
        return {"etag": entity.metadata["etag"]}


class RuntimeFixture(LiveJudgeFixture):
    def __init__(self, c, tmp_path, *, fail_once=False, safe=True, unknown=False):
        super().__init__()
        self.c = c
        self.settings = Settings(
            _env_file=None, studio_data_dir=tmp_path, studio_mode=StudioMode.LIVE
        )
        self.drafts = self.produces = self.seeds = 0
        self.fail_once, self.safe, self.unknown = fail_once, safe, unknown

    async def seed(self, day, history):
        self.seeds += 1
        return DailyTopic(question=QUESTIONS["yoga"], theme="attention", corpus_hint="yoga")

    async def retry_safe(self):
        return self.safe

    async def draft(self, state):
        self.drafts += 1
        if self.unknown:
            raise TimeoutError("test uncertainty")
        if self.fail_once and self.drafts == 1:
            claim = uuid4()
            await self.c.claim(
                state.episode_id, state.revision, state.active_run_id, JobMode.DRAFT, claim
            )
            await self.c.fail(
                state.episode_id,
                state.revision,
                state.active_run_id,
                claim,
                safe_error="draft_stage_failed",
            )
            raise RuntimeError("test confirmed failure")
        await run_draft(
            self.c,
            episode_id=state.episode_id,
            revision=state.revision,
            run_id=state.active_run_id,
            settings=self.settings,
            runtime=replace(make_runtime("yoga"), mode=StudioMode.LIVE),
        )

    async def produce(self, state):
        # Synthetic M4-M7 stage receipts verify orchestration only; never real media QC.
        self.produces += 1
        claim = uuid4()
        state = await self.c.claim(
            state.episode_id, state.revision, state.active_run_id, JobMode.PRODUCE, claim
        )
        for stage in PRODUCE_STAGES:
            state = await self.c.publish_stage(await manifest_for(self.c, state, stage), claim)


@pytest.mark.parametrize(
    "fail_once,safe,unknown,phase,attempt,drafts",
    [
        (False, True, False, Phase.PUBLICATION_BLOCKED, 1, 1),
        (True, True, False, Phase.PUBLICATION_BLOCKED, 2, 2),
        (True, False, False, Phase.FAILED, 1, 1),
        (False, True, True, Phase.DRAFT_PENDING, 1, 1),
    ],
)
async def test_one_shot_daily_live_control_flow(
    tmp_path, fail_once, safe, unknown, phase, attempt, drafts
):
    c, _, policy, _, _ = setup(tmp_path)
    table = ExecutionTable()
    runtime = RuntimeFixture(c, tmp_path, fail_once=fail_once, safe=safe, unknown=unknown)
    day = local_day(datetime.now(UTC))
    driver = DailyLiveDriver(
        AzureExecutionStore(table, live=True, owner=policy.owner), c, runtime, runtime, runtime
    )
    result = await driver.run(policy, day)
    assert result.phase == phase and result.attempt == attempt
    assert runtime.drafts == drafts and runtime.seeds == 1
    assert await driver.run(policy, day) == result
    assert runtime.drafts == drafts
    if phase == Phase.PUBLICATION_BLOCKED:
        state = await c.read_owned(result.episode_id, policy.owner)
        assert state.approval.source == "machine_live"
        assert result.final_video_sha256
        assert runtime.produces == 1
    else:
        assert runtime.produces == 0


async def test_live_driver_requires_live_store(tmp_path):
    c, _, policy, _, _ = setup(tmp_path)
    runtime = RuntimeFixture(c, tmp_path)
    with pytest.raises(StateConflict, match="not explicitly authorized"):
        await DailyLiveDriver(
            AzureExecutionStore(ExecutionTable()), c, runtime, runtime, runtime
        ).run(policy, local_day(datetime.now(UTC)))
