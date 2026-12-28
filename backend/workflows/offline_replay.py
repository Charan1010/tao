"""Explicit offline-only studio sample replays; never a fallback for live requests.

Recorded read-only Visvarupa MCP responses (attributed in each receipt), scripted model
responses and synthetic bitmap/silent media. The actual pipeline/validators still run.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2

from backend.agents.entity_catalogue import EntityCatalogue
from backend.agents.scriptwriter import ScriptContext
from backend.agents.visual_context import VisualContext
from backend.agents.visual_director import baseline_direction
from backend.agents.visual_style import style_prompt_errors
from backend.core.config import StudioMode
from backend.providers.azure_image import FixtureImageProvider
from backend.providers.azure_llm import (
    LlmResponse,
    ScriptedLanguageModel,
    scripted_json,
    scripted_tool_call,
)
from backend.providers.azure_speech import FakeSpeechSynthesizer
from backend.providers.visvarupa_mcp import VisvarupaClient
from backend.workflows.draft import DraftRuntime
from backend.workflows.produce import ProductionRuntime
from backend.workflows.produce_audio import ProduceAudioRuntime
from backend.workflows.produce_video import VideoRuntime
from backend.workflows.produce_visual import VisualRuntime
from scripts.demo_audio import _scripted_voice_direction_model
from scripts.demo_scriptwriter import _scripted_draft
from scripts.demo_storyboard import _scripted_model_for

_DATA = Path(__file__).with_name("replay_data")
CAPTURE = json.loads((_DATA / "corpora.json").read_text(encoding="utf-8"))
_PROTOCOL = {
    entry["request"]["method"]: entry
    for entry in json.loads((_DATA / "protocol.json").read_text(encoding="utf-8"))
}


@asynccontextmanager
async def replay_mcp(overrides):
    def handler(request):
        body = json.loads(request.content)
        method = body["method"]
        key = method
        if method == "tools/call":
            p = body["params"]
            key += ":" + p["name"] + ":" + json.dumps(p["arguments"], sort_keys=True)
        if key in overrides:
            return overrides[key](request, body)
        recorded = _PROTOCOL.get(method)
        if recorded is None:
            return httpx2.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "error": {"code": -32601, "message": "Not captured in explicit replay"},
                },
            )
        if "id" not in body:
            return httpx2.Response(recorded["status"])
        message = json.loads(recorded["body"])
        message["id"] = body["id"]
        return httpx2.Response(recorded["status"], json=message)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        # MockTransport is the only transport in this explicit replay runtime.
        async with VisvarupaClient("https://visvarupa.pages.dev/api/mcp", http_client=http) as mcp:
            yield mcp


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
    if context.episode.target_seconds <= 30:
        # Quick, explicitly synthetic UI demo. Keep the actual source quote and topic;
        # shorten only the scripted editorial bridge, not verified text.
        beats[0]["narration"] = "Consider the question carefully."
        beats[0]["estimated_seconds"] = 4
        beats[1]["estimated_seconds"] = 8
        beats[1]["quote_reveal"]["desired_hold_seconds"] = 4
        draft["story_beats"] = beats[:2]
    return ScriptedLanguageModel([scripted_json(draft)])


def draft_replay(corpus: str, *, insufficient: bool = False) -> DraftRuntime:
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
        mcp=lambda: replay_mcp(overrides),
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


def corpus_for_question(question: str) -> str:
    match = next((key for key, exact in QUESTIONS.items() if exact == question.strip()), None)
    if match is None:
        raise ValueError("Demo accepts only the explicitly recorded sample questions")
    return match


def _fixture_director(context: VisualContext) -> ScriptedLanguageModel:
    plan = baseline_direction(context)
    for row in plan["asset_directions"]:
        if style_prompt_errors(context, row["image_prompt"]):
            row["image_prompt"] = "Synthetic replay for approved asset " + row["asset_id"]
    return ScriptedLanguageModel([scripted_json(plan)])


def production_replay() -> ProductionRuntime:
    return ProductionRuntime(
        mode=StudioMode.DEMO,
        audio=ProduceAudioRuntime(
            StudioMode.DEMO,
            _scripted_model_for,
            lambda: _scripted_voice_direction_model("dragon_omni"),
            lambda voice: FakeSpeechSynthesizer(voice=voice),
        ),
        visual=VisualRuntime(
            StudioMode.DEMO,
            _fixture_director,
            None,
            FixtureImageProvider,
        ),
        video=VideoRuntime(StudioMode.DEMO, None),
    )
