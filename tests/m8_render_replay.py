"""Explicit offline-only end-to-end M8 render for CI / developer smoke.

Run: python -m tests.m8_render_replay --out-dir runs/m8-offline
This script is not a production provider: real recorded Yoga MCP responses + scripted
LLM, synthetic marked image/silent audio. It verifies plumbing, not editorial quality.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from backend import job
from backend.agents.scriptwriter import ScriptContext
from backend.core.config import Settings, StudioMode
from backend.core.models import EpisodeStatus, JobMode
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore
from backend.workflows.contracts import EpisodeInput, OwnerIdentity, Stage
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.produce import ProductionRuntime
from backend.workflows.produce_video import VideoRuntime
from tests.test_draft_workflow import QUESTIONS, make_runtime
from tests.test_produce_audio_workflow import runtime
from tests.test_produce_visual_workflow import visuals


def short_script(context: ScriptContext) -> ScriptedLanguageModel:
    # Keep actual real source and exact quote, shorter in test only to control render cost.
    # Test helper only; use the original scripted fixture shape and real validators.
    from scripts.demo_scriptwriter import _scripted_draft

    draft = _scripted_draft(context)
    draft["title"] = "Yoga and mental fluctuations"
    draft["through_line"] = "Yoga's sutra connects practice with restraint of mental fluctuations."
    first, second = draft["story_beats"][:2]
    first["narration"] = "Notice the movement of the mind."
    first["estimated_seconds"] = 4
    second["narration"] = "Patañjali defines yoga through restraint of mental fluctuations."
    second["claims"][0]["text"] = second["narration"]
    second["estimated_seconds"] = 8
    second["quote_reveal"]["desired_hold_seconds"] = 4
    draft["story_beats"] = [first, second]
    return ScriptedLanguageModel([scripted_json(draft)])


async def run(out_dir: Path) -> tuple[Path, dict]:
    await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
    settings = Settings(_env_file=None, studio_data_dir=out_dir)
    # Actual job entrypoint, supplying explicitly offline test adapters and config.
    job.get_settings = lambda: settings
    c = WorkflowCoordinator(LocalStateStore(out_dir), LocalArtifactStore(out_dir))
    owner = OwnerIdentity(tenant_id=uuid4(), object_id=uuid4())
    reservation = await c.create_episode(
        owner,
        EpisodeInput(question=QUESTIONS["yoga"], target_seconds=15, preview_scale=0.25),
        idempotency_key=uuid4().hex,
    )
    draft_run = reservation.state
    draft_args = job.RunArgs(
        str(draft_run.episode_id), JobMode.DRAFT, 1, str(draft_run.active_run_id)
    )
    replay = replace(make_runtime("yoga"), script_model=short_script)
    assert await job.job_main(draft_args, runtime=replay) == job.EXIT_OK
    draft = await c.read_owned(draft_run.episode_id, owner)
    assert draft.status == EpisodeStatus.AWAITING_APPROVAL and draft.candidate_script
    # This is a test-only offline approval, never a production/live authorization.
    approved = await c.approve(
        draft.episode_id,
        owner,
        1,
        draft.candidate_script.sha256,
        authorize_paid_calls=False,
    )
    produce_args = job.RunArgs(
        str(draft.episode_id), JobMode.PRODUCE, 1, str(approved.active_run_id)
    )
    production = ProductionRuntime(
        StudioMode.DEMO,
        runtime(),
        visuals(),
        VideoRuntime(StudioMode.DEMO, None),
    )
    code = await job.job_main(produce_args, produce_runtime=production)
    state = await c.read_owned(draft.episode_id, owner)
    if code != job.EXIT_OK or state.status != EpisodeStatus.COMPLETE:
        if state.failure_manifest:
            failure = await c.read_failure_manifest(state)
            raise RuntimeError(f"{state.safe_error}: {failure.model_dump_json()}")
        raise RuntimeError(f"Offline production did not complete: {state.safe_error}")
    assert len(state.stage_manifests) == 8 and len(state.runs) == 2
    m7 = await c.read_manifest(state, Stage.M7, verify_outputs=True)
    report = json.loads(await c.artifacts.get_bytes(m7.outputs["render_report"].key))
    plan = json.loads(await c.artifacts.get_bytes(m7.outputs["plan"].key))
    assert report["demo"] and report["publication_blocked"]
    assert report["audio_sync"]["silent_source"]
    assert plan["episode_id"] == str(state.episode_id) and plan["revision"] == 1
    assert plan["source_id_kind"] == "application"
    assert plan["pinned_runs"]["m2"] == str(draft.active_run_id)
    assert all(plan["pinned_runs"][f"m{i}"] == str(approved.active_run_id) for i in (4, 5, 6))
    assert plan["verse_groups"][0]["locus"] == "ys:1.2"
    path = out_dir / "artifacts" / m7.outputs["video"].key
    return path, report


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out-dir", type=Path, required=True)
    args = p.parse_args()
    path, report = asyncio.run(run(args.out_dir))
    print("M8 OFFLINE DEMO VERIFIED", path, json.dumps(report))


if __name__ == "__main__":
    main()
