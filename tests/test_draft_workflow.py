"""Replay current real MCP receipts through the real M0–M3 job with scripted models.

The only mocked pieces are the network and LLM. The planner, tool registry, research evidence
verification, scriptwriter validation, storage, approval/status logic and job entrypoint are real.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest

from backend import job
from backend.agents.entity_catalogue import EntityCatalogue
from backend.agents.scriptwriter import ScriptContext
from backend.core.config import Settings, StudioMode
from backend.core.models import EpisodeStatus as S
from backend.core.models import JobMode
from backend.providers.azure_llm import (
    LlmResponse,
    ScriptedLanguageModel,
    scripted_json,
    scripted_tool_call,
)
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore, StateConflict
from backend.workflows.contracts import EpisodeInput, OwnerIdentity, Stage
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.draft import DraftRuntime
from scripts.demo_scriptwriter import _scripted_draft
from tests.mcp_replay import Replay, make_client

FIXTURE = Path(__file__).parent / "fixtures" / "mcp" / "new_corpora_2026_12_28.json"
CAPTURE = json.loads(FIXTURE.read_text(encoding="utf-8"))
QUESTIONS = {
    "yoga": "What does restraint of the mind mean in the Yoga Sutras?",
    "vedas": "What is cosmic order in Vedic thought?",
}


def answer_for(corpus: str, context: ScriptContext) -> ScriptedLanguageModel:
    """Render an explicitly scripted, topic-specific fixture; never used in live mode."""
    draft = _scripted_draft(context)
    if corpus == "yoga":
        title = "Mind and its fluctuations"
        insight = "The sutra describes yoga in relation to the restraint of mental modifications."
        expansion = (
            "This definition invites reflection on how the mind's activity shapes experience."
        )
        ending = "Notice the activity of the mind before responding automatically."
    else:
        title = "The Vedic idea of cosmic order"
        insight = "This Rigveda passage identifies a guardian of cosmic order in a ritual context."
        expansion = (
            "The verse connects the idea of order with the imagery of rites and guardianship."
        )
        ending = "Consider how the idea of order shapes the way we see the world."
    draft["title"] = title
    draft["through_line"] = insight
    beats = draft["story_beats"]
    beats[0]["narration"] = "An old question about how we understand experience remains relevant."
    beats[1]["narration"] = insight
    beats[1]["claims"][0]["text"] = insight
    beats[2]["narration"] = expansion
    beats[2]["claims"][0]["text"] = expansion
    # One actual passage, not a second invented or duplicated verse.
    beats[2]["quote_reveal"] = None
    beats[2]["purpose"] = "Reflect on the verified passage."
    beats[3]["narration"] = ending
    return ScriptedLanguageModel([scripted_json(draft)])


def make_runtime(corpus: str, *, insufficient: bool = False) -> DraftRuntime:
    captured = CAPTURE[corpus]
    entity = captured["entity"]

    def response(record):
        def handler(_request, req):
            body = json.loads(record["raw"])
            body["id"] = req["id"]
            return httpx2.Response(200, json=body)

        return handler

    overrides = {
        "tools/call:" + r["name"] + ":" + json.dumps(r["arguments"], sort_keys=True): response(r)
        for r in captured["calls"]
    }

    # Previous recorded initialization may expose resources, but no canon was captured there.
    # Real catalog fallback is exercised honestly, not represented as live counts.
    def unavailable(_request, req):
        return httpx2.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": req["id"],
                "error": {"code": -32601, "message": "Not recorded in this offline fixture"},
            },
        )

    overrides["resources/read"] = unavailable
    replay = Replay(overrides)
    question = QUESTIONS[corpus]
    objective = "Use the retrieved passage to explain the requested concept."
    plan = {
        "topic": question,
        "angle": objective,
        "audience": "curious beginners",
        "research_questions": [{"id": "rq01", "objective": objective}],
        "target_seconds": 75,
    }
    replies = [
        scripted_json(plan),
        scripted_tool_call(
            "lookup",
            "lookup_entities",
            {
                "query": entity["label"],
                "corpus": corpus,
                "limit": 5,
            },
        ),
        scripted_tool_call(
            "network",
            "get_entity_network",
            {
                "entity_id": entity["id"],
                "limit": 5,
            },
        ),
        scripted_tool_call("verse", "get_verse", {"locus": entity["first_locus"]}),
        LlmResponse(content="Evidence retrieved from the recorded verse.", finish_reason="stop"),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "needs_more_research" if insufficient else "answered",
                "supports": []
                if insufficient
                else [{"receipt_id": "R02", "rationale": "Verified passage"}],
                "remaining_gaps": ["insufficient evidence"] if insufficient else [],
                "next_search_terms": [],
                "confidence_relevance": 0.2 if insufficient else 1.0,
                "confidence_coverage": 0.2 if insufficient else 1.0,
                "notes": "Recorded source",
            }
        ),
    ]
    index = {
        "ent_cols": ["id", "label", "kind", "rank", "first", "hub", "cited", "aka"],
        "kinds": ["person", "concept", "text"],
        "hubs": [{"id": entity["hub"]}],
        "ents": [
            [
                entity["id"],
                entity["label"],
                1,
                entity["rank"],
                entity["first_locus"],
                0,
                entity["cited_edges"],
                entity["label"],
            ]
        ],
    }
    return DraftRuntime(
        mode=StudioMode.DEMO,
        mcp=lambda: make_client(replay)[0],
        research_model=lambda: ScriptedLanguageModel(replies),
        script_model=lambda context: answer_for(corpus, context),
        entity_catalog=lambda: EntityCatalogue.from_snapshot_document(
            {
                "metadata": {
                    "source_url": captured["source"],
                    "retrieved_at": "2026-12-28",
                    "content_sha256": "recorded-test-fixture",
                },
                "index": index,
            }
        ),
    )


@pytest.mark.parametrize("corpus", ["yoga", "vedas"])
async def test_real_draft_entrypoint_new_corpus(tmp_path, monkeypatch, corpus):
    settings = Settings(_env_file=None, studio_data_dir=tmp_path)
    monkeypatch.setattr(job, "get_settings", lambda: settings)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    owner = OwnerIdentity(tenant_id=uuid4(), object_id=uuid4())
    res = await c.create_episode(
        owner,
        EpisodeInput(question=QUESTIONS[corpus], target_seconds=75),
        idempotency_key=uuid4().hex,
    )
    state = res.state
    args = job.RunArgs(str(state.episode_id), JobMode.DRAFT, 1, str(state.active_run_id))
    status = await job.job_main(args, runtime=make_runtime(corpus))
    assert status == job.EXIT_OK
    saved = await c.read_owned(state.episode_id, owner)
    assert saved.status == S.AWAITING_APPROVAL
    assert saved.next_stage == Stage.M4
    assert saved.approval is None and saved.candidate_script is not None
    assert set(saved.stage_manifests) == {Stage.M0, Stage.M1, Stage.M2, Stage.M3}
    research = await c.read_manifest(saved, Stage.M2, verify_outputs=True)
    script = await c.read_manifest(saved, Stage.M3, verify_outputs=True)
    evidence = json.loads(await c.artifacts.get_bytes(research.outputs["evidence"].key))
    assert evidence["sufficient"]
    assert evidence["evidence"][0]["locus"] == CAPTURE[corpus]["entity"]["first_locus"]
    hydrated = json.loads(await c.artifacts.get_bytes(script.outputs["script"].key))
    assert hydrated["central_question"] == QUESTIONS[corpus]
    assert script.inputs[Stage.M2] == saved.stage_manifests[Stage.M2]
    assert str(saved.episode_id) in script.key
    with pytest.raises(StateConflict):
        await job.job_main(args, runtime=make_runtime(corpus))  # duplicate execution


async def test_invalid_script_persists_review_diagnostic_without_candidate(tmp_path, monkeypatch):
    from dataclasses import replace

    settings = Settings(_env_file=None, studio_data_dir=tmp_path)
    monkeypatch.setattr(job, "get_settings", lambda: settings)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    user = OwnerIdentity(tenant_id=uuid4(), object_id=uuid4())
    res = await c.create_episode(
        user,
        EpisodeInput(question=QUESTIONS["yoga"], target_seconds=75),
        idempotency_key="invalid-script-review",
    )
    state = res.state
    args = job.RunArgs(str(state.episode_id), JobMode.DRAFT, 1, str(state.active_run_id))
    runtime = replace(
        make_runtime("yoga"),
        script_model=lambda _: ScriptedLanguageModel([scripted_json({}) for _ in range(3)]),
    )
    assert await job.job_main(args, runtime=runtime) == job.EXIT_OK
    saved = await c.read_owned(state.episode_id, user)
    assert saved.status == S.NEEDS_REVIEW
    assert saved.candidate_script is None and saved.approval is None
    assert Stage.M3 not in saved.stage_manifests
    report = await c.read_review_manifest(saved)
    assert report.stage == Stage.M3
    assert report.review_reason == "script_validation_failed"
    diagnostic = json.loads(await c.artifacts.get_bytes(report.outputs["review"].key))
    assert len(diagnostic["attempts"]) == 3


async def test_demo_cannot_construct_live_default_providers(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, studio_data_dir=tmp_path)
    monkeypatch.setattr(job, "get_settings", lambda: settings)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    user = OwnerIdentity(tenant_id=uuid4(), object_id=uuid4())
    res = await c.create_episode(
        user, EpisodeInput(question=QUESTIONS["yoga"]), idempotency_key="demo-no-network"
    )
    state = res.state
    args = job.RunArgs(str(state.episode_id), JobMode.DRAFT, 1, str(state.active_run_id))
    assert await job.job_main(args) == job.EXIT_CONFIG
    assert (await c.read_owned(state.episode_id, user)).status == S.STARTING_DRAFT


async def test_partial_source_assessment_proceeds_to_grounded_script(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, studio_data_dir=tmp_path, max_research_rounds=10)
    monkeypatch.setattr(job, "get_settings", lambda: settings)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    user = OwnerIdentity(tenant_id=uuid4(), object_id=uuid4())
    res = await c.create_episode(
        user,
        EpisodeInput(question=QUESTIONS["yoga"], target_seconds=75),
        idempotency_key="source-review",
    )
    state = res.state
    args = job.RunArgs(str(state.episode_id), JobMode.DRAFT, 1, str(state.active_run_id))
    assert await job.job_main(args, runtime=make_runtime("yoga", insufficient=True)) == job.EXIT_OK
    saved = await c.read_owned(state.episode_id, user)
    assert saved.status == S.AWAITING_APPROVAL
    assert saved.candidate_script is not None and saved.approval is None
    research = await c.read_manifest(saved, Stage.M2, verify_outputs=True)
    script = await c.read_manifest(saved, Stage.M3, verify_outputs=True)
    assert "research_coverage_partial" in research.warnings
    evidence = json.loads(await c.artifacts.get_bytes(research.outputs["evidence"].key))
    assert not evidence["sufficient"]
    context = json.loads(await c.artifacts.get_bytes(script.outputs["context"].key))
    assert (
        context["provenance"]["revalidated_evidence_ids"]
        or context["provenance"]["promoted_supplementary_evidence_ids"]
    )
    assert context["coverage"]["readiness"] != "ready_for_scripting"
    assert context["evidence_candidates"]
    events = await c.state.list_events(state.episode_id, after=0, limit=100)
    kinds = [e.kind for e in events]
    assert kinds.index("planner_ready") < kinds.index("research_question_started")
    assert kinds.index("research_question_started") < kinds.index("research_question_completed")
    assert any(
        e.kind == "source_tool_activity" and e.payload.get("phase") == "started" for e in events
    )
    checks = [e.payload.get("phase") for e in events if e.kind == "validation_activity"]
    assert checks[0] == "started" and checks[-1] == "completed"
    assert any(
        e.kind == "source_receipt" and e.payload.get("question_id") == "rq01" for e in events
    )


async def test_no_successful_exact_verse_stops_before_script_model(tmp_path, monkeypatch):
    from dataclasses import replace

    from backend.agents.researcher import ResearchAgent, ResearchResult

    settings = Settings(_env_file=None, studio_data_dir=tmp_path)
    monkeypatch.setattr(job, "get_settings", lambda: settings)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    user = OwnerIdentity(tenant_id=uuid4(), object_id=uuid4())
    res = await c.create_episode(
        user, EpisodeInput(question=QUESTIONS["yoga"]), idempotency_key="no-verses"
    )

    async def no_verses(*args, **kwargs):
        return ResearchResult(
            evidence=[],
            rejected=[],
            receipts=[],
            sufficient=False,
            notes="no exact verse",
            rounds=1,
            tool_calls=0,
            budget_exhausted=False,
        )

    def no_script(_):
        pytest.fail("No source receipts: must not call Scriptwriter")

    monkeypatch.setattr(ResearchAgent, "run", no_verses)
    state = res.state
    args = job.RunArgs(str(state.episode_id), JobMode.DRAFT, 1, str(state.active_run_id))
    runtime = replace(make_runtime("yoga"), script_model=no_script)
    assert await job.job_main(args, runtime=runtime) == job.EXIT_OK
    saved = await c.read_owned(state.episode_id, user)
    assert saved.status == S.NEEDS_REVIEW
    assert saved.candidate_script is None
    review = await c.read_review_manifest(saved)
    assert review.stage == Stage.M2 and review.review_reason == "insufficient_evidence"
