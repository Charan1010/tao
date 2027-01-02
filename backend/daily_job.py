"""Owner-operated daily rehearsal; deliberately no live/publication mode yet.

Run from the local project or a private job configured with a managed identity:
python -m backend.daily_job --dry-run --policy-id daily-pilot --instagram-account-id 123
No HTTP route, schedule or external provider invocation is exposed by this entrypoint.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from contextlib import AsyncExitStack
from datetime import UTC, datetime

from azure.data.tables.aio import TableClient

from backend.core.config import StorageKind, StudioMode, get_settings
from backend.storage.daily_execution_azure import AzureExecutionStore
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore, StateConflict
from backend.workflows.contracts import OwnerIdentity
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.daily import DailyTopic, local_day
from backend.workflows.daily_approval import JudgeAssessment
from backend.workflows.daily_orchestration import (
    DailyDemoDriver,
    LocalExecutionStore,
    ScheduledPolicy,
)
from backend.workflows.draft import run_draft
from backend.workflows.offline_replay import QUESTIONS, draft_replay, production_replay
from backend.workflows.produce import run_produce


class FixtureSeed:
    offline_only = True

    async def seed(self, day, history):
        corpus = "yoga" if day.day % 2 else "vedas"
        return DailyTopic(question=QUESTIONS[corpus], theme=corpus, corpus_hint=corpus)


class FixtureJudge:
    offline_only = True
    version = "explicit-rehearsal-only-v1"

    async def assess(self, request):
        return JudgeAssessment(
            script_sha256=request.script_sha256,
            context_sha256=request.context_sha256,
            source_alignment=4,
            hook_and_payoff=4,
            accessible_narrative=4,
            relevance=4,
            evidence_ids=tuple(
                e["evidence_id"]
                for e in request.context["evidence_candidates"]
                if e["verification_status"] == "verified_quote"
            ),
            blocking_issues=(),
            rationale=(
                "Synthetic rehearsal verdict only; no real evaluation or permission to publish."
            ),
        )


class ReplayDispatcher:
    offline_only = True

    def __init__(self, coordinator, settings):
        self.c, self.settings = coordinator, settings

    async def draft(self, state):
        corpus = next(k for k, q in QUESTIONS.items() if q == state.input.question)
        await run_draft(
            self.c,
            episode_id=state.episode_id,
            revision=state.revision,
            run_id=state.active_run_id,
            settings=self.settings,
            runtime=draft_replay(corpus),
        )

    async def produce(self, state):
        await run_produce(
            self.c,
            episode_id=state.episode_id,
            revision=state.revision,
            run_id=state.active_run_id,
            settings=self.settings,
            runtime=production_replay(),
        )


async def execute(args, settings):
    if not args.dry_run or settings.studio_public_demo_only:
        raise StateConflict("Private explicit dry-run only; live scheduled execution disabled")
    if not settings.studio_owner_tenant_id or not settings.studio_owner_object_id:
        raise StateConflict("Explicit owner tenant and object identity are required")
    owner = OwnerIdentity(
        tenant_id=settings.studio_owner_tenant_id, object_id=settings.studio_owner_object_id
    )
    policy = ScheduledPolicy(
        policy_id=args.policy_id,
        owner=owner,
        instagram_account_id=args.instagram_account_id,
        enabled=True,
        target_seconds=args.target_seconds,
        max_images=8,
    )
    # Rehearsal uses explicitly synthetic replay providers, even when the private
    # studio itself is configured for paid manual live generation.
    settings = settings.model_copy(update={"studio_mode": StudioMode.DEMO})
    async with AsyncExitStack() as stack:
        if settings.studio_storage == StorageKind.AZURE:
            from backend.storage.azure_runtime import azure_storage_runtime

            azure = await stack.enter_async_context(azure_storage_runtime(settings))
            coordinator = WorkflowCoordinator(
                azure.coordinator.state, azure.artifacts, autonomous_demo_enabled=True
            )
            table = await stack.enter_async_context(
                TableClient(
                    f"https://{settings.azure_storage_account}.table.core.windows.net",
                    settings.azure_table_name,
                    credential=azure.credential,
                    retry_total=0,
                )
            )
            store = AzureExecutionStore(table)
        else:
            coordinator = WorkflowCoordinator(
                LocalStateStore(settings.studio_data_dir),
                LocalArtifactStore(settings.studio_data_dir),
                autonomous_demo_enabled=True,
            )
            store = LocalExecutionStore(settings.studio_data_dir)
        driver = DailyDemoDriver(
            store,
            coordinator,
            FixtureSeed(),
            ReplayDispatcher(coordinator, settings),
            FixtureJudge(),
        )
        result = await driver.run(policy, local_day(datetime.now(UTC)))
        return {
            "phase": result.phase.value,
            "day": result.local_day.isoformat(),
            "episode_ids": [str(e) for e in result.episode_ids],
            "attempt": result.attempt,
            "blocked_reason": result.blocked_reason,
            "publication_authorized": False,
            "rehearsal_only": True,
        }


def parse_args(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", required=True)
    parser.add_argument("--policy-id", required=True)
    parser.add_argument("--instagram-account-id", required=True)
    parser.add_argument("--target-seconds", type=int, default=45)
    return parser.parse_args(argv)


def main():
    args = parse_args()
    try:
        result = asyncio.run(execute(args, get_settings()))
    except Exception:
        # Never leak provider data, credentials or source content into job logs.
        print(json.dumps({"status": "daily_rehearsal_failed", "publication_authorized": False}))
        raise SystemExit(1) from None
    print(json.dumps(result))
    if result["phase"] not in ("publication_blocked", "skipped"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
