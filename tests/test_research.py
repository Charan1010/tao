"""Planner (catalog-aware, validated) and research agent (bounded tool loop, receipts, evidence)."""

from __future__ import annotations

import copy
import hashlib
import json
import uuid

import httpx2
import pytest

from backend.agents.catalog import build_catalog
from backend.agents.entity_catalogue import EntityCatalogue
from backend.agents.planner import PlanningFailed, plan_episode
from backend.agents.researcher import (
    ReceiptLedger,
    ResearchAgent,
    ResearchFailed,
    ResearchLimits,
    persist_research,
)
from backend.core.models import ResearchPlan
from backend.providers.azure_llm import (
    BudgetedLanguageModel,
    LlmError,
    LlmResponse,
    ScriptedLanguageModel,
    ToolCall,
    scripted_json,
    scripted_tool_call,
)
from backend.providers.visvarupa_mcp import ToolCallResult
from backend.storage.interface import get_json, revision_key
from backend.storage.local import LocalArtifactStore
from tests.mcp_replay import VERSE_KEY, Replay, make_client, recorded_message

EP = str(uuid.uuid4())
PLAN = {
    "topic": "How can we act without attachment to the outcome?",
    "angle": "Action versus attachment to results",
    "audience": "Curious beginners",
    "research_questions": [
        {"id": "rq01", "objective": "What does the text say about action and its fruits?"}
    ],
    "target_seconds": 75,
}
SEARCH = ("search_canon", {"query": "karma", "text": "bhagavad-gita", "limit": 3})
LOOKUP = (
    "lookup_entities",
    {"query": "nishkama karma", "corpus": "bhagavad-gita", "limit": 5},
)
NETWORK = ("get_entity_network", {"entity_id": "gita:concept/nishkama-karma", "limit": 5})
VERSE = ("get_verse", {"locus": "bg:2.47"})
BAD_VERSE = ("get_verse", {"locus": "bg:99.99"})
STOP = LlmResponse(content="Done.", finish_reason="stop")
TEST_ENTITY_INDEX = {
    "ent_cols": ["id", "label", "kind", "rank", "first", "hub", "cited", "aka"],
    "kinds": ["person", "concept", "text"],
    "hubs": [{"id": "canon:concept/karman"}],
    "ents": [
        [
            "gita:concept/nishkama-karma",
            "Niṣkāma Karma",
            1,
            980,
            "bg:2.47",
            0,
            12,
            "nishkama karma",
        ]
    ],
}


def _fixture_catalog():
    return EntityCatalogue.from_snapshot_document(
        {
            "metadata": {
                "source_url": "recorded-fixture",
                "retrieved_at": "fixture",
                "content_sha256": "fixture",
            },
            "index": TEST_ENTITY_INDEX,
        }
    )


def call(n: int, spec: tuple[str, dict]) -> LlmResponse:
    return scripted_tool_call(f"call_{n}", spec[0], spec[1])


def conclude(*receipt_ids: str, sufficient: bool = True) -> LlmResponse:
    return scripted_json(
        {
            "question_id": "rq01",
            "resolved": True,
            "status": "answered" if sufficient else "needs_more_research",
            "supports": [{"receipt_id": r, "rationale": "relevant"} for r in receipt_ids],
            "remaining_gaps": [] if sufficient else ["insufficient support"],
            "next_search_terms": [] if sufficient else ["refine query"],
            "confidence_relevance": 1.0 if sufficient else 0.3,
            "confidence_coverage": 1.0 if sufficient else 0.3,
            "notes": "",
        }
    )


def tool_result(name: str, structured: dict, *, is_error: bool = False) -> ToolCallResult:
    return ToolCallResult(
        tool_name=name,
        arguments={},
        mcp_message_id=1,
        is_error=is_error,
        text="",
        structured=structured,
        raw_response=b"{}",
        content_type="application/json",
        content_sha256="x",
        retrieved_at="2026-01-01T00:00:00Z",
        latency_ms=1,
    )


async def run_research(
    script,
    tmp_path,
    replay=None,
    limits=None,
    entity_catalog=None,
    plan_data=None,
    original_question=None,
):
    if entity_catalog is None:
        entity_catalog = EntityCatalogue.from_snapshot_document(
            {
                "metadata": {"source_url": "x", "retrieved_at": "y", "content_sha256": "z"},
                "index": TEST_ENTITY_INDEX,
            }
        )
    script_items = list(script)
    if script_items:
        first = script_items[0]
        if isinstance(first, LlmResponse) and first.tool_calls:
            if first.tool_calls[0].name != "lookup_entities":
                script_items = [call(0, LOOKUP), *script_items]
    mcp, _ = make_client(replay or Replay())
    await mcp.connect()
    store = LocalArtifactStore(tmp_path)
    ledger = ReceiptLedger(store, EP, 1)
    llm = ScriptedLanguageModel(script_items)
    agent = ResearchAgent(
        llm, mcp, ledger, entity_catalog=entity_catalog, limits=limits or ResearchLimits()
    )
    plan_payload = plan_data or PLAN
    result = await agent.run(
        ResearchPlan(**plan_payload), original_question=original_question or plan_payload["topic"]
    )
    return result, llm, store


# --- planner ----------------------------------------------------------------------------


async def connected_catalog():
    mcp, _ = make_client(Replay())
    await mcp.connect()
    return build_catalog(mcp, previous_topics=["What is dharma?"])


async def test_planner_gets_catalog_and_question_and_owner_keeps_duration():
    catalog = await connected_catalog()
    llm = ScriptedLanguageModel([scripted_json({**PLAN, "target_seconds": 600})])
    plan = await plan_episode(
        llm, question=PLAN["topic"], corpus_overview=catalog, target_seconds=75
    )
    assert plan.target_seconds == 75  # model cannot change the owner's budget
    sent = json.loads(llm.requests[0]["messages"][1]["content"])
    assert sent["question"] == PLAN["topic"]
    assert {c["search_selector"] for c in sent["catalog_overview"]["corpora"]} >= {"bhagavad-gita"}
    assert sent["catalog_overview"]["previous_topics"] == ["What is dharma?"]
    assert sent["user_constraints"] == {"corpora": [], "traditions": []}
    assert "inputSchema" not in json.dumps(sent)  # planner gets the concise catalogue only
    assert llm.requests[0]["response_schema"][0] == "research_plan"


async def test_planner_repairs_invalid_objective_once():
    catalog = await connected_catalog()
    bad = {**PLAN, "research_questions": [{"id": "rq01", "objective": 123}]}
    llm = ScriptedLanguageModel([scripted_json(bad), scripted_json(PLAN)])
    plan = await plan_episode(llm, question=None, corpus_overview=catalog, target_seconds=75)
    assert plan.research_questions[0].id == "rq01"
    assert "rejected" in llm.requests[1]["messages"][-1]["content"]


async def test_planner_gives_up_after_bounded_attempts():
    catalog = await connected_catalog()
    llm = ScriptedLanguageModel([LlmResponse(content="not json"), scripted_json({"topic": 1})])
    with pytest.raises(PlanningFailed):
        await plan_episode(llm, question=None, corpus_overview=catalog, target_seconds=75)
    assert len(llm.requests) == 2


# --- research agent ---------------------------------------------------------------------


async def test_happy_path_produces_receipts_and_verified_evidence(tmp_path):
    result, llm, store = await run_research(
        [call(1, SEARCH), call(2, NETWORK), call(3, VERSE), STOP, conclude("R02")], tmp_path
    )
    assert [r.tool_name for r in result.receipts] == [
        "get_entity_network",
        "get_verse",
    ]
    assert result.sufficient and result.tool_calls == 2 and not result.budget_exhausted
    [ev] = result.evidence
    assert (ev.evidence_id, ev.receipt_id, ev.locus) == ("E01", "R02", "bg:2.47")
    assert ev.verification_status == "verified_quote"

    # Receipts are stored byte-for-byte and hash-checked.
    r2 = result.receipts[1]
    raw = await store.get_bytes(r2.result_blob)
    assert hashlib.sha256(raw).hexdigest() == r2.content_sha256
    assert r2.llm_call_id == "call_3"

    # The model saw a bounded, receipt-tagged, explicitly untrusted excerpt.
    tool_msgs = [
        m
        for req in llm.requests
        for m in req["messages"]
        if m["role"] == "tool" and m["content"].startswith("[R")
    ]
    assert any(
        msg["content"].startswith("[R02 · get_verse · untrusted source data") for msg in tool_msgs
    )
    assert [m["tool_call_id"] for m in tool_msgs[-2:]] == ["call_2", "call_3"]
    assert llm.requests[0]["tools"] and llm.requests[-1]["tools"] is None

    keys = await persist_research(store, EP, 1, 1, result)
    doc = await get_json(store, keys["evidence"])
    assert doc["evidence"][0]["locus"] == "bg:2.47" and doc["sufficient"] is True
    assert doc["scriptwriter_handoff"]["readiness"] == "ready_for_scripting"
    assert doc["research_archive"]["topic"] == PLAN["topic"]
    index = await get_json(store, keys["receipts_index"])
    assert [r["receipt_id"] for r in index["receipts"]] == ["R01", "R02"]
    assert keys["evidence"] == revision_key(EP, 1, "attempts", "research-01", "evidence.json")


async def test_selected_non_verse_unknown_and_error_receipts_are_rejected(tmp_path):
    result, _, _ = await run_research(
        [call(1, NETWORK), call(2, BAD_VERSE), STOP, conclude("R01", "R99")], tmp_path
    )
    assert result.evidence == []
    assert not result.sufficient
    reasons = {r["receipt_id"]: r["reason"] for r in result.rejected}
    assert "non-evidence receipt" in reasons["R01"]
    assert "non-evidence receipt" in reasons["R99"]
    assert len(result.receipts) == 1


async def test_model_claiming_sufficiency_without_verified_quote_is_insufficient(tmp_path):
    result, _, _ = await run_research(
        [
            call(1, SEARCH),
            STOP,
            scripted_json(
                {
                    "question_id": "rq01",
                    "resolved": True,
                    "status": "answered",
                    "supports": [{"receipt_id": "R01", "rationale": "relevant"}],
                    "remaining_gaps": [],
                    "next_search_terms": [],
                    "confidence_relevance": 1.0,
                    "confidence_coverage": 1.0,
                    "notes": "",
                }
            ),
        ],
        tmp_path,
    )
    assert not result.sufficient
    assert "No verified quotation" in result.notes


async def test_tool_call_budget_is_hard_limit(tmp_path):
    replay = Replay()
    script = [
        call(1, SEARCH),
        call(2, NETWORK),
        call(3, VERSE),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "answered",
                "supports": [{"receipt_id": "R02", "rationale": "relevant"}],
                "remaining_gaps": [],
                "next_search_terms": [],
                "confidence_relevance": 1.0,
                "confidence_coverage": 1.0,
                "notes": "",
            }
        ),
    ]
    result, llm, _ = await run_research(script, tmp_path, replay, ResearchLimits(max_tool_calls=2))
    assert result.tool_calls == 2 and result.budget_exhausted
    tool_calls_sent = [b for b in replay.bodies() if b.get("method") == "tools/call"]
    assert len(tool_calls_sent) == 2
    all_tool_msgs = [
        m["content"] for req in llm.requests for m in req["messages"] if m["role"] == "tool"
    ]
    assert result.budget_exhausted and len(all_tool_msgs) >= 1
    assert [e.locus for e in result.evidence] == ["bg:2.47"]


async def test_round_limit_stops_a_model_that_never_finishes(tmp_path):
    script = [
        call(1, SEARCH),
        call(2, NETWORK),
        call(3, VERSE),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": False,
                "status": "needs_more_research",
                "supports": [
                    {"receipt_id": "R01", "rationale": "relevant"},
                    {"receipt_id": "R02", "rationale": "relevant"},
                ],
                "remaining_gaps": ["more context"],
                "next_search_terms": ["duty"],
                "confidence_relevance": 0.4,
                "confidence_coverage": 0.3,
                "notes": "",
            }
        ),
    ]
    result, _, _ = await run_research(script, tmp_path, limits=ResearchLimits(max_rounds=4))
    assert result.rounds == 4 and result.budget_exhausted
    assert [e.locus for e in result.evidence] == ["bg:2.47"]


async def test_injected_or_invalid_tool_calls_are_refused_without_network(tmp_path):
    replay = Replay()
    malformed = LlmResponse(
        content=None, tool_calls=(ToolCall("call_m", "get_verse", "{not json"),)
    )
    script = [
        call(1, ("delete_everything", {})),
        call(2, ("get_verse", {"locus": "bg:2.47", "url": "https://evil.example"})),
        malformed,
        call(3, VERSE),
        STOP,
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "answered",
                "supports": [{"receipt_id": "R01", "rationale": "relevant"}],
                "remaining_gaps": [],
                "next_search_terms": [],
                "confidence_relevance": 1.0,
                "confidence_coverage": 1.0,
                "notes": "",
            }
        ),
    ]
    result, llm, _ = await run_research(script, tmp_path, replay)
    assert result.tool_calls == 0 and result.evidence == []
    refusals = [
        m["content"]
        for req in llm.requests
        for m in req["messages"]
        if m["role"] == "tool" and m["content"].startswith("Refused:")
    ]
    assert any("not an available tool" in msg for msg in refusals)
    assert len(refusals) >= 3
    assert sum(b.get("method") == "tools/call" for b in replay.bodies()) == 0


async def test_transcript_with_refusals_and_conclusion_retries_is_saved_and_reported(tmp_path):
    from scripts.show_run import render

    script = [
        call(1, ("delete_everything", {})),
        call(2, VERSE),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "answered",
                "supports": [{"receipt_id": "R01", "rationale": "relevant"}],
                "remaining_gaps": [],
                "next_search_terms": [],
                "confidence_relevance": 1.0,
                "confidence_coverage": 1.0,
                "notes": "",
            }
        ),
    ]
    result, _, store = await run_research(script, tmp_path)
    keys = await persist_research(store, EP, 1, 1, result)
    saved = await get_json(store, keys["transcript"])
    tool_replies = [m["content"] for m in saved["messages"] if m["role"] == "tool"]
    assert any("not an available tool" in msg for msg in tool_replies)
    assert any(msg.startswith("[R01") for msg in tool_replies)
    assert saved["assessments"][0]["supports"][0]["receipt_id"] == "R01"

    report = render(tmp_path / "artifacts" / EP / "revisions" / "0001")
    assert "`delete_everything({})` → _Refused:" in report  # refused calls are visible
    assert "**R01** `get_verse(" in report and "Per-question assessments" in report
    assert "E01 `bg:2.47`** [verified_quote]" in report


async def test_long_tool_results_are_truncated_for_the_model(tmp_path):
    result, llm, store = await run_research(
        [call(1, VERSE), scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "answered",
                "supports": [{"receipt_id": "R01", "rationale": "relevant"}],
                "remaining_gaps": [],
                "next_search_terms": [],
                "confidence_relevance": 1.0,
                "confidence_coverage": 1.0,
                "notes": "",
            }
        )], tmp_path, limits=ResearchLimits(
            max_tool_result_chars=200
        )
    )  # fmt: skip
    tool_msg = [
        m["content"]
        for req in llm.requests
        for m in req["messages"]
        if m["role"] == "tool" and "R01" in m["content"]
    ][0]
    assert "truncated" in tool_msg and len(tool_msg) < 700
    assert result.evidence[0].english_translation  # evidence comes from the full receipt


async def test_mcp_outage_fails_research_instead_of_improvising(tmp_path):
    index = {
        "ent_cols": ["id", "label", "kind", "rank", "first", "hub", "cited", "aka"],
        "kinds": ["person", "concept", "text"],
        "hubs": [{"id": "canon:concept/karma"}],
        "ents": [["gita:concept/karma", "Karma", 1, 900, "bg:2.47", 0, 80, "karma"]],
    }
    catalog = EntityCatalogue.from_snapshot_document(
        {
            "metadata": {"source_url": "x", "retrieved_at": "y", "content_sha256": "z"},
            "index": index,
        }
    )
    replay = Replay({VERSE_KEY: lambda r, b: httpx2.Response(503)})
    mcp, _ = make_client(replay, max_retries=1)
    await mcp.connect()
    agent = ResearchAgent(
        ScriptedLanguageModel([call(0, LOOKUP), call(1, VERSE)]),
        mcp,
        ReceiptLedger(LocalArtifactStore(tmp_path), EP, 1),
        entity_catalog=catalog,
    )
    with pytest.raises(ResearchFailed):
        await agent.run(ResearchPlan(**PLAN))


async def test_receipt_numbering_continues_across_research_passes(tmp_path):
    first, _, store = await run_research([call(1, VERSE), STOP, conclude("R01")], tmp_path)
    mcp, _ = make_client(Replay())
    await mcp.connect()
    ledger = ReceiptLedger(store, EP, 1, existing=copy.deepcopy(first.receipts))
    llm = ScriptedLanguageModel(
        [
            call(0, LOOKUP),
            call(1, NETWORK),
            scripted_json(
                {
                    "question_id": "rq01",
                    "resolved": True,
                    "status": "answered",
                    "supports": [{"receipt_id": "R02", "rationale": "relevant"}],
                    "remaining_gaps": [],
                    "next_search_terms": [],
                    "confidence_relevance": 1.0,
                    "confidence_coverage": 1.0,
                    "notes": "",
                }
            ),
        ]
    )
    second = await ResearchAgent(llm, mcp, ledger, entity_catalog=_fixture_catalog()).run(
        ResearchPlan(**PLAN)
    )
    assert [r.receipt_id for r in second.receipts] == ["R01", "R02"]


async def test_budget_exhaustion_is_insufficient_even_with_a_verified_quote(tmp_path):
    script = [
        call(1, VERSE),
        call(2, SEARCH),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": False,
                "status": "needs_more_research",
                "supports": [{"receipt_id": "R01", "rationale": "relevant"}],
                "remaining_gaps": ["more evidence"],
                "next_search_terms": ["karma"],
                "confidence_relevance": 0.5,
                "confidence_coverage": 0.2,
                "notes": "",
            }
        ),
    ]
    result, _, _ = await run_research(script, tmp_path, limits=ResearchLimits(max_tool_calls=1))
    assert result.budget_exhausted
    assert [e.verification_status for e in result.evidence] == ["verified_quote"]  # kept
    assert not result.sufficient
    assert "budget exhausted" in result.notes


async def test_protected_finalization_reserve_preserves_retrieved_verse_on_partial(tmp_path):
    script = [
        call(1, LOOKUP),
        call(2, VERSE),
        call(3, SEARCH),  # should not execute once reserve boundary is reached
        conclude("R01", sufficient=False),
    ]
    result, _, _ = await run_research(
        script,
        tmp_path,
        limits=ResearchLimits(
            max_rounds=20,
            max_tool_calls=20,
            max_llm_calls=4,
            protected_finalization_calls=2,
            max_llm_total_tokens=150_000,
            protected_finalization_tokens=25_000,
        ),
    )
    assert result.budget_exhausted
    assert [e.locus for e in result.evidence] == ["bg:2.47"]
    assert result.assessments[0]["status"] == "budget_limited"


async def test_identical_repeat_calls_are_refused_without_spending_budget(tmp_path):
    replay = Replay()
    script = [
        call(1, VERSE),
        call(2, VERSE),
        call(3, VERSE),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "answered",
                "supports": [{"receipt_id": "R01", "rationale": "relevant"}],
                "remaining_gaps": [],
                "next_search_terms": [],
                "confidence_relevance": 1.0,
                "confidence_coverage": 1.0,
                "notes": "",
            }
        ),
    ]
    result, llm, _ = await run_research(script, tmp_path, replay)
    assert result.tool_calls == 1 and len(result.receipts) == 1
    assert sum(b.get("method") == "tools/call" for b in replay.bodies()) == 1
    refusals = [
        m["content"]
        for req in llm.requests
        for m in req["messages"]
        if m["role"] == "tool"
        and "Reused cached successful result; see receipt R01" in m["content"]
    ]
    assert len(refusals) >= 1
    assert result.sufficient


async def test_corpus_context_reaches_research_agent_as_reference_data(tmp_path):
    mcp, _ = make_client(Replay())
    await mcp.connect()
    llm = ScriptedLanguageModel(
        [
            STOP,
            scripted_json(
                {
                    "question_id": "rq01",
                    "resolved": True,
                    "status": "unsupported",
                    "supports": [],
                    "remaining_gaps": ["not enough corpus support in this run"],
                    "next_search_terms": [],
                    "confidence_relevance": 0.0,
                    "confidence_coverage": 0.0,
                    "notes": "",
                }
            ),
        ]
    )
    agent = ResearchAgent(
        llm,
        mcp,
        ReceiptLedger(LocalArtifactStore(tmp_path), EP, 1),
        entity_catalog=_fixture_catalog(),
    )
    await agent.run(
        ResearchPlan(**PLAN),
        original_question=PLAN["topic"],
        corpus_constraints=["bhagavad-gita"],
    )
    prompt = llm.requests[0]["messages"][1]["content"]
    assert "Corpus constraints: ['bhagavad-gita']" in prompt
    assert "Validated MCP tool guidance" in prompt


async def test_empty_search_limit_variation_is_refused_as_low_value_repeat(tmp_path):
    empty_key = 'tools/call:search_canon:{"limit": 5, "query": "not-in-corpus", "text": "upan"}'
    replay = Replay(
        {
            empty_key: lambda _r, body: httpx2.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "content": [{"type": "text", "text": "No matches."}],
                        "structuredContent": {"query": "not-in-corpus", "results": [], "count": 0},
                        "isError": False,
                    },
                },
            )
        }
    )
    script = [
        call(1, ("search_canon", {"query": "not-in-corpus", "text": "upan", "limit": 5})),
        call(2, ("search_canon", {"query": "not-in-corpus", "text": "upan", "limit": 10})),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "unsupported",
                "supports": [],
                "remaining_gaps": ["no corpus evidence"],
                "next_search_terms": [],
                "confidence_relevance": 0.1,
                "confidence_coverage": 0.1,
                "notes": "",
            }
        ),
    ]
    result, llm, _ = await run_research(script, tmp_path, replay)
    assert result.tool_calls == 0
    tool_messages = [
        m["content"] for req in llm.requests for m in req["messages"] if m["role"] == "tool"
    ]
    assert any(
        "deferred tool while eligible core loop actions remain" in msg for msg in tool_messages
    )


async def test_per_question_budget_prevents_objective_starvation(tmp_path):
    plan = {
        **PLAN,
        "research_questions": [
            {"id": "rq01", "objective": "First objective"},
            {"id": "rq02", "objective": "Second objective"},
        ],
    }
    script = [
        call(0, LOOKUP),
        call(1, NETWORK),
        call(2, LOOKUP),
        call(3, VERSE),
        scripted_json(
            {
                "question_id": "rq02",
                "resolved": True,
                "status": "unsupported",
                "supports": [],
                "remaining_gaps": ["no support found"],
                "next_search_terms": [],
                "confidence_relevance": 0.1,
                "confidence_coverage": 0.1,
                "notes": "",
            }
        ),
    ]
    mcp, _ = make_client(Replay())
    await mcp.connect()
    agent = ResearchAgent(
        ScriptedLanguageModel(script),
        mcp,
        ReceiptLedger(LocalArtifactStore(tmp_path), EP, 1),
        limits=ResearchLimits(max_rounds=20, max_tool_calls=20, per_question_max_tool_calls=1),
        entity_catalog=_fixture_catalog(),
    )
    result = await agent.run(ResearchPlan(**plan), original_question=PLAN["topic"])
    by_question = {q["question_id"]: q for q in result.question_reports}
    assert len(by_question["rq01"]["tool_calls"]) >= 1
    assert len(by_question["rq02"]["tool_calls"]) >= 1


async def test_local_lookup_entities_discovery_is_logged_and_non_evidence(tmp_path):
    index = {
        "ent_cols": ["id", "label", "kind", "rank", "first", "hub", "cited", "aka"],
        "kinds": ["person", "concept", "text"],
        "hubs": [{"id": "canon:concept/shreyas"}],
        "ents": [
            [
                "upan:concept/shreyas",
                "Śreyas",
                1,
                980,
                "up:katha.1.2.1",
                0,
                12,
                "shreyas",
            ]
        ],
    }
    catalog = EntityCatalogue.from_snapshot_document(
        {
            "metadata": {"source_url": "x", "retrieved_at": "y", "content_sha256": "z"},
            "index": index,
        }
    )
    script = [
        call(1, ("lookup_entities", {"query": "shreyas", "corpus": "upan", "limit": 5})),
        call(2, VERSE),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "answered",
                "supports": [{"receipt_id": "R01", "rationale": "relevant"}],
                "remaining_gaps": [],
                "next_search_terms": [],
                "confidence_relevance": 1.0,
                "confidence_coverage": 1.0,
                "notes": "",
            }
        ),
    ]
    result, _, _ = await run_research(script, tmp_path, entity_catalog=catalog)
    [report] = result.question_reports
    assert report["lookup_queries"] == ["shreyas"]
    assert report["tool_calls"][0]["tool"] == "lookup_entities"
    assert report["tool_calls"][0]["receipt_id"] is None
    assert any(c["type"] == "concept_or_hub" for c in report["candidates"])


async def test_research_agent_constructor_keeps_positional_limits_compatibility(tmp_path):
    mcp, _ = make_client(Replay())
    await mcp.connect()
    llm = ScriptedLanguageModel([call(0, LOOKUP), call(1, NETWORK), STOP, conclude("R01")])
    agent = ResearchAgent(
        llm,
        mcp,
        ReceiptLedger(LocalArtifactStore(tmp_path), EP, 1),
        ResearchLimits(max_tool_calls=1),
        entity_catalog=_fixture_catalog(),
    )
    result = await agent.run(ResearchPlan(**PLAN), original_question=PLAN["topic"])
    assert result.tool_calls == 1


async def test_llm_budget_exhaustion_marks_budget_limited_instead_of_crashing(tmp_path):
    mcp, _ = make_client(Replay())
    await mcp.connect()
    scripted = ScriptedLanguageModel(
        [
            call(0, LOOKUP),
            call(1, SEARCH),  # second model call should be blocked by budget wrapper
        ]
    )
    budgeted = BudgetedLanguageModel(scripted, max_calls=1, max_total_tokens=1_000_000)
    agent = ResearchAgent(
        budgeted,
        mcp,
        ReceiptLedger(LocalArtifactStore(tmp_path), EP, 1),
        ResearchLimits(max_rounds=20, max_tool_calls=20),
        entity_catalog=_fixture_catalog(),
    )
    result = await agent.run(ResearchPlan(**PLAN), original_question=PLAN["topic"])
    assert result.budget_exhausted
    assert not result.sufficient
    assert result.assessments[0]["status"] == "budget_limited"


async def test_llm_runtime_error_marks_question_unanswerable(tmp_path):
    class FlakyModel:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(
            self, messages, *, tools=None, response_schema=None, max_output_tokens=None
        ):
            del messages, tools, response_schema, max_output_tokens
            self.calls += 1
            if self.calls == 1:
                return call(0, LOOKUP)
            raise LlmError("Model request failed with HTTP 400")

    mcp, _ = make_client(Replay())
    await mcp.connect()
    agent = ResearchAgent(
        FlakyModel(),
        mcp,
        ReceiptLedger(LocalArtifactStore(tmp_path), EP, 1),
        ResearchLimits(max_rounds=20, max_tool_calls=20),
        entity_catalog=_fixture_catalog(),
    )
    result = await agent.run(ResearchPlan(**PLAN), original_question=PLAN["topic"])
    assert not result.sufficient
    assert result.assessments[0]["status"] == "unanswerable"
    assert "LLM call failed" in result.assessments[0]["remaining_gaps"][0]


async def test_first_discovery_turn_allows_only_lookup_entities(tmp_path):
    script = [
        call(1, SEARCH),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "unsupported",
                "supports": [],
                "remaining_gaps": ["discovery policy check"],
                "next_search_terms": [],
                "confidence_relevance": 0.1,
                "confidence_coverage": 0.1,
                "notes": "",
            }
        ),
    ]
    mcp, _ = make_client(Replay())
    await mcp.connect()
    llm = ScriptedLanguageModel(script)
    agent = ResearchAgent(
        llm,
        mcp,
        ReceiptLedger(LocalArtifactStore(tmp_path), EP, 1),
        entity_catalog=_fixture_catalog(),
    )
    await agent.run(ResearchPlan(**PLAN), original_question=PLAN["topic"])
    tool_msgs = [
        m["content"] for req in llm.requests for m in req["messages"] if m["role"] == "tool"
    ]
    assert any("first discovery turn only allows lookup_entities" in msg for msg in tool_msgs)


async def test_search_canon_fallback_rejects_long_phrase_query(tmp_path):
    script = [
        call(0, LOOKUP),
        call(1, ("search_canon", {"query": "shreyas preyas katha upanishad", "text": "upan"})),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "unsupported",
                "supports": [],
                "remaining_gaps": ["search fallback query invalid"],
                "next_search_terms": [],
                "confidence_relevance": 0.1,
                "confidence_coverage": 0.1,
                "notes": "",
            }
        ),
    ]
    result, llm, _ = await run_research(script, tmp_path)
    assert result.tool_calls == 0
    tool_msgs = [
        m["content"] for req in llm.requests for m in req["messages"] if m["role"] == "tool"
    ]
    assert any("deferred tool while eligible core loop actions remain" in msg for msg in tool_msgs)


async def test_cached_no_progress_turns_trigger_assessment(tmp_path):
    script = [
        call(1, VERSE),
        call(2, VERSE),
        call(3, VERSE),
        call(4, VERSE),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "answered",
                "supports": [{"receipt_id": "R01", "rationale": "practical guidance"}],
                "remaining_gaps": [],
                "next_search_terms": [],
                "confidence_relevance": 1.0,
                "confidence_coverage": 0.9,
                "notes": "",
            }
        ),
        scripted_json(
            {
                "question_id": "rq02",
                "resolved": True,
                "status": "needs_more_research",
                "supports": [],
                "remaining_gaps": ["budget cutoff"],
                "next_search_terms": [],
                "confidence_relevance": 0.3,
                "confidence_coverage": 0.2,
                "notes": "",
            }
        ),
        scripted_json(
            {
                "question_id": "rq02",
                "resolved": True,
                "status": "needs_more_research",
                "supports": [],
                "remaining_gaps": ["budget cutoff"],
                "next_search_terms": [],
                "confidence_relevance": 0.3,
                "confidence_coverage": 0.2,
                "notes": "",
            }
        ),
        scripted_json(
            {
                "question_id": "rq02",
                "resolved": True,
                "status": "needs_more_research",
                "supports": [],
                "remaining_gaps": ["budget cutoff"],
                "next_search_terms": [],
                "confidence_relevance": 0.3,
                "confidence_coverage": 0.2,
                "notes": "",
            }
        ),
        scripted_json(
            {
                "readiness": "ready_for_scripting",
                "central_question_supported": True,
                "essential_claims_supported": True,
                "essential_missing_claims": [],
                "nonessential_gaps": [],
                "claims": [
                    {
                        "claim": "Act without attachment to outcomes.",
                        "receipt_ids": ["R01"],
                        "rationale": "Directly stated in BG 2.47.",
                    }
                ],
                "confidence": 0.9,
                "notes": "Coverage is sufficient.",
            }
        ),
    ]
    result, _, _ = await run_research(script, tmp_path)
    [report] = result.question_reports
    reasons = [m.get("reason", "") for m in report.get("model_turns", [])]
    assert any("bounded no-progress turns reached" in r for r in reasons)
    assert result.cache_hits >= 2
    assert result.sufficient


async def test_redundant_nonessential_objective_does_not_auto_fail(tmp_path):
    plan_data = {
        **PLAN,
        "research_questions": [
            {"id": "rq01", "objective": "What does the text say about action and its fruits?"},
            {"id": "rq02", "objective": "What is the text's teaching on fruits of action?"},
        ],
    }
    script = [
        call(1, VERSE),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "answered",
                "supports": [{"receipt_id": "R01", "rationale": "direct statement"}],
                "remaining_gaps": [],
                "next_search_terms": [],
                "confidence_relevance": 1.0,
                "confidence_coverage": 0.9,
                "notes": "",
            }
        ),
        scripted_json(
            {
                "question_id": "rq02",
                "resolved": True,
                "status": "answered",
                "supports": [{"receipt_id": "R01", "rationale": "already covered evidence"}],
                "remaining_gaps": [],
                "next_search_terms": [],
                "confidence_relevance": 0.9,
                "confidence_coverage": 0.9,
                "notes": "",
            }
        ),
        scripted_json(
            {
                "readiness": "ready_for_scripting",
                "central_question_supported": True,
                "essential_claims_supported": True,
                "essential_missing_claims": [],
                "nonessential_gaps": [],
                "claims": [
                    {
                        "claim": "Core practical advice is covered.",
                        "receipt_ids": ["R01"],
                        "rationale": "Same evidence covers both objectives.",
                    }
                ],
                "confidence": 0.88,
                "notes": "",
            }
        ),
    ]
    result, _, _ = await run_research(script, tmp_path, plan_data=plan_data)
    assert result.sufficient
    assert result.package_assessment["readiness"] == "ready_for_scripting"


async def test_budget_cutoff_still_runs_package_finalization(tmp_path):
    plan_data = {
        **PLAN,
        "research_questions": [
            {"id": "rq01", "objective": "Locate practical advice on action."},
            {"id": "rq02", "objective": "Explain practical application from the same guidance."},
        ],
    }
    script = [
        call(1, VERSE),
        scripted_json(
            {
                "readiness": "ready_for_scripting",
                "central_question_supported": True,
                "essential_claims_supported": True,
                "essential_missing_claims": [],
                "nonessential_gaps": ["Second objective not separately executed"],
                "claims": [
                    {
                        "claim": "Practical advice is sufficiently supported.",
                        "receipt_ids": ["R01"],
                        "rationale": "Evidence directly supports core question.",
                    }
                ],
                "confidence": 0.82,
                "notes": "Budget constrained later objectives.",
            }
        ),
    ]
    result, _, _ = await run_research(
        script,
        tmp_path,
        plan_data=plan_data,
        limits=ResearchLimits(max_tool_calls=1, max_rounds=20),
    )
    assert result.budget_exhausted
    assert [e.locus for e in result.evidence] == ["bg:2.47"]
    assert result.package_assessment["readiness"] == "ready_for_scripting"
    assert result.sufficient


async def test_invented_ids_are_refused_and_llm_calls_are_counted(tmp_path):
    script = [
        call(1, ("get_entity_network", {"entity_id": "gita:concept/invented-id", "limit": 3})),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "unsupported",
                "supports": [],
                "remaining_gaps": ["invented id refused"],
                "next_search_terms": [],
                "confidence_relevance": 0.1,
                "confidence_coverage": 0.1,
                "notes": "",
            }
        ),
        scripted_json(
            {
                "readiness": "partial_needs_review",
                "central_question_supported": False,
                "essential_claims_supported": False,
                "essential_missing_claims": ["No supported claim."],
                "nonessential_gaps": [],
                "claims": [],
                "confidence": 0.1,
                "notes": "",
            }
        ),
    ]
    result, llm, _ = await run_research(script, tmp_path)
    assert result.live_tool_calls == 0
    assert result.refused_tool_calls >= 1
    assert result.usage.calls == len(llm.requests)


async def test_get_entity_network_accepts_discovered_concept_and_caps_limit_to_five(tmp_path):
    base_key = (
        'tools/call:get_entity_network:{"entity_id": "gita:concept/nishkama-karma", "limit": 3}'
    )
    capped_key = (
        'tools/call:get_entity_network:{"entity_id": "gita:concept/nishkama-karma", "limit": 5}'
    )

    def net5(_, body):
        msg = recorded_message(base_key)
        msg["id"] = body["id"]
        return httpx2.Response(200, json=msg)

    mcp, _ = make_client(Replay({capped_key: net5}))
    await mcp.connect()
    agent = ResearchAgent(
        ScriptedLanguageModel([]),
        mcp,
        ReceiptLedger(LocalArtifactStore(tmp_path), EP, 1),
        entity_catalog=_fixture_catalog(),
    )
    registry = agent._candidate_registry()
    registry["entity_id"].add("gita:concept/nishkama-karma")
    call_obj = ToolCall(
        "call_1", "get_entity_network", '{"entity_id":"gita:concept/nishkama-karma","limit":40}'
    )
    _, executed, _, candidates, _, call_args, call_error = await agent._execute(call_obj, registry)
    assert executed and not call_error
    assert call_args["limit"] == 5
    assert any(c["type"] == "verse_locus" and c["value"] == "bg:2.47" for c in candidates)


async def test_get_verse_rejects_undiscovered_and_section_loci_but_accepts_discovered_exact_locus(
    tmp_path,
):
    mcp, _ = make_client(Replay())
    await mcp.connect()
    agent = ResearchAgent(
        ScriptedLanguageModel([]),
        mcp,
        ReceiptLedger(LocalArtifactStore(tmp_path), EP, 1),
        entity_catalog=_fixture_catalog(),
    )
    registry = agent._candidate_registry()
    registry["verse_locus"].update({"bg:2.47", "up:katha.1.2.1", "up:katha.1.2"})

    ok = ToolCall("call_ok", "get_verse", '{"locus":"bg:2.47"}')
    _, executed, _, _, _, _, call_error = await agent._execute(ok, registry)
    assert executed and not call_error

    section = ToolCall("call_section", "get_verse", '{"locus":"up:katha.1.2"}')
    text, executed, _, _, _, _, call_error = await agent._execute(section, registry)
    assert not executed and call_error
    assert "previously discovered exact verse locus" in text

    invented = ToolCall("call_bad", "get_verse", '{"locus":"bg:2.50"}')
    text, executed, _, _, _, _, call_error = await agent._execute(invented, registry)
    assert not executed and call_error
    assert "discover it first via lookup_entities/search_canon" in text


def test_lookup_candidate_classification_keeps_text_anchors_out_of_verse_queue():
    structured = {
        "results": [
            {"id": "upan:text/katha", "kind": "text", "first_locus": "up:katha.0"},
            {"id": "gita:concept/karma", "kind": "concept", "first_locus": "bg:2.47"},
        ]
    }
    candidates = ResearchAgent._extract_lookup_candidates(structured)
    typed = {(c["type"], c["value"]) for c in candidates}
    assert ("text_anchor", "up:katha.0") in typed
    assert ("verse_locus", "up:katha.0") not in typed
    assert ("verse_locus", "bg:2.47") in typed


def test_core_loop_priority_excludes_attempted_failed_candidates():
    registry = {
        "entity_id": {"gita:concept/nishkama-karma"},
        "hub_id": set(),
        "concept_or_hub": set(),
        "karma_chain": set(),
        "verse_locus": {"bg:2.47", "up:katha.0"},
        "text_anchor": set(),
        "endpoint_pair": set(),
    }
    priority = ResearchAgent._core_loop_priority(
        registry,
        expanded_entities=set(),
        fetched_loci=set(),
        attempted_entity_ids={"gita:concept/nishkama-karma"},
        attempted_verse_loci={"bg:2.47"},
    )
    assert priority["pending_get_entity_network_ids"] == []
    assert priority["pending_get_verse_loci"] == []


async def test_registry_extraction_uses_structured_shapes_for_all_tools_and_skips_error_payloads(
    tmp_path,
):
    mcp, _ = make_client(Replay())
    await mcp.connect()
    agent = ResearchAgent(
        ScriptedLanguageModel([]),
        mcp,
        ReceiptLedger(LocalArtifactStore(tmp_path), EP, 1),
        entity_catalog=_fixture_catalog(),
    )
    cases = [
        (
            "search_canon",
            {
                "results": [
                    {
                        "id": "gita:concept/nishkama-karma",
                        "kind": "concept",
                        "hub": "canon:concept/karman",
                        "first_locus": "bg:2.47",
                    },
                    {"id": "mbh:chain-001", "kind": "chain"},
                ]
            },
            {"entity_id", "hub_id", "verse_locus", "karma_chain"},
        ),
        (
            "get_entity_network",
            {
                "id": "gita:concept/nishkama-karma",
                "kind": "concept",
                "hub": "canon:concept/karman",
                "first_locus": "bg:2.47",
                "connections": [
                    {"id": "gita:concept/karman", "kind": "concept", "locus": "bg:2.43"}
                ],
            },
            {"entity_id", "hub_id", "verse_locus"},
        ),
        (
            "get_verse",
            {
                "linked_entities": [{"id": "gita:concept/karman", "kind": "concept"}],
                "parallels": [{"locus": "bg:3.9"}],
            },
            {"entity_id", "verse_locus"},
        ),
        (
            "compare_concept",
            {
                "hub": "canon:concept/dharma",
                "appearances": [
                    {"entity_id": "gita:concept/dharma", "kind": "concept", "locus": "bg:2.47"}
                ],
            },
            {"hub_id", "entity_id", "verse_locus"},
        ),
        (
            "find_sutra_path",
            {"from": "gita:concept/karman", "to": "bg:2.47", "hops": [{"locus": "bg:2.43"}]},
            {"entity_id", "text_anchor", "verse_locus", "endpoint_pair"},
        ),
        (
            "trace_karma_chain",
            {
                "chain": "mbh:chain-001",
                "steps": [
                    {"entity_id": "mbh:person/karna", "kind": "person", "locus": "mbh:6.24.47"}
                ],
            },
            {"karma_chain", "entity_id", "verse_locus"},
        ),
    ]
    for tool_name, structured, required_types in cases:
        extracted = agent._extract_candidates(tool_result(tool_name, structured), "R99")
        got = {row["type"] for row in extracted}
        assert required_types <= got
    assert (
        agent._extract_candidates(tool_result("get_verse", {"error": "x"}, is_error=True), "R98")
        == []
    )


async def test_compare_concept_keeps_all_valid_loci_without_registry_cap(tmp_path):
    mcp, _ = make_client(Replay())
    await mcp.connect()
    agent = ResearchAgent(
        ScriptedLanguageModel([]),
        mcp,
        ReceiptLedger(LocalArtifactStore(tmp_path), EP, 1),
        entity_catalog=_fixture_catalog(),
    )
    appearances = [
        {
            "entity_id": f"gita:concept/dharma-{idx}",
            "kind": "concept",
            "locus": f"bg:2.{idx:02d}",
        }
        for idx in range(1, 47)
    ]
    extracted = agent._extract_candidates(
        tool_result("compare_concept", {"hub": "canon:concept/dharma", "appearances": appearances}),
        "R77",
    )
    loci = {c["value"] for c in extracted if c["type"] == "verse_locus"}
    assert len(loci) == 46
    assert "canon:concept/dharma" in {c["value"] for c in extracted if c["type"] == "hub_id"}


async def test_repeated_empty_lookup_does_not_reset_no_progress_guard(tmp_path):
    catalog = EntityCatalogue.from_snapshot_document(
        {
            "metadata": {"source_url": "x", "retrieved_at": "y", "content_sha256": "z"},
            "index": {"ent_cols": ["id"], "ents": []},
        }
    )
    script = [
        call(1, ("lookup_entities", {"query": "abc", "corpus": "upan", "limit": 5})),
        call(2, ("lookup_entities", {"query": "abc", "corpus": "upan", "limit": 5})),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "unsupported",
                "supports": [],
                "remaining_gaps": ["no discovered entities"],
                "next_search_terms": [],
                "confidence_relevance": 0.1,
                "confidence_coverage": 0.1,
                "notes": "",
            }
        ),
    ]
    result, _, _ = await run_research(script, tmp_path, entity_catalog=catalog)
    [report] = result.question_reports
    reasons = [m.get("reason", "") for m in report.get("model_turns", [])]
    assert any("bounded no-progress turns reached" in reason for reason in reasons)
    assert result.local_lookup_calls == 1
    assert result.live_tool_calls == 0


async def test_core_loop_refuses_extra_lookup_until_discovered_candidates_are_used(tmp_path):
    script = [
        call(1, LOOKUP),
        call(2, LOOKUP),
        call(3, NETWORK),
        call(4, VERSE),
        conclude("R02"),
    ]
    result, _, _ = await run_research(script, tmp_path)
    [report] = result.question_reports
    refusals = [r for r in report["rejected_references"] if r["tool"] == "lookup_entities"]
    assert any("Expand/retrieve with get_entity_network/get_verse" in r["reason"] for r in refusals)
    assert [r.tool_name for r in result.receipts] == ["get_entity_network", "get_verse"]
    assert [e.locus for e in result.evidence] == ["bg:2.47"]


async def test_katha_text_anchor_lookup_does_not_block_fresh_lookup(tmp_path):
    index = {
        "ent_cols": ["id", "label", "kind", "rank", "first", "hub", "cited", "aka"],
        "kinds": ["text", "concept"],
        "hubs": [],
        "ents": [
            ["upan:text/katha", "Katha Upanishad", 0, 1000, "up:katha.0", None, 1, "katha"],
            [
                "upan:concept/shreyas",
                "Śreyas",
                1,
                950,
                "up:katha.1.2.1",
                None,
                3,
                "shreyas",
            ],
        ],
    }
    catalog = EntityCatalogue.from_snapshot_document(
        {
            "metadata": {"source_url": "x", "retrieved_at": "y", "content_sha256": "z"},
            "index": index,
        }
    )
    script = [
        call(1, ("lookup_entities", {"query": "katha", "corpus": "upan", "limit": 5})),
        call(2, ("lookup_entities", {"query": "shreyas", "corpus": "upan", "limit": 5})),
        conclude(sufficient=False),
    ]
    result, _, _ = await run_research(script, tmp_path, entity_catalog=catalog)
    [report] = result.question_reports
    assert result.local_lookup_calls == 2
    assert report["lookup_queries"] == ["katha", "shreyas"]
    refusals = [r for r in report["rejected_references"] if r["tool"] == "lookup_entities"]
    assert not refusals


async def test_failed_registered_verse_is_not_left_pending_and_lookup_can_continue(tmp_path):
    fail_key = 'tools/call:get_verse:{"locus": "bg:2.47"}'

    def fail_verse(_, body):
        return httpx2.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "content": [{"type": "text", "text": "Verse not available"}],
                    "structuredContent": {"error": "verse unavailable"},
                    "isError": True,
                },
            },
        )

    catalog = EntityCatalogue.from_snapshot_document(
        {
            "metadata": {"source_url": "x", "retrieved_at": "y", "content_sha256": "z"},
            "index": {
                "ent_cols": ["id", "label", "kind", "rank", "first", "hub", "cited", "aka"],
                "kinds": ["text"],
                "hubs": [],
                "ents": [["gita:text/bg", "Bhagavad Gita", 0, 1000, "bg:2.47", None, 1, "gita"]],
            },
        }
    )
    script = [
        call(1, ("lookup_entities", {"query": "gita", "corpus": "bhagavad-gita", "limit": 5})),
        call(2, ("get_verse", {"locus": "bg:2.47"})),
        call(3, ("lookup_entities", {"query": "karma", "corpus": "bhagavad-gita", "limit": 5})),
        conclude("R02", sufficient=False),
    ]
    result, _, _ = await run_research(
        script,
        tmp_path,
        replay=Replay({fail_key: fail_verse}),
        entity_catalog=catalog,
    )
    [report] = result.question_reports
    assert result.local_lookup_calls == 2
    assert report["lookup_queries"] == ["gita", "karma"]
    assert any(r.tool_name == "get_verse" and r.is_tool_error for r in result.receipts)


async def test_core_loop_blocks_early_finalization_when_eligible_actions_remain(tmp_path):
    script = [
        call(1, LOOKUP),
        scripted_json(
            {
                "question_id": "rq01",
                "resolved": True,
                "status": "answered",
                "supports": [],
                "remaining_gaps": [],
                "next_search_terms": [],
                "confidence_relevance": 1.0,
                "confidence_coverage": 1.0,
                "notes": "",
            }
        ),
        call(2, NETWORK),
        call(3, VERSE),
        conclude("R02"),
    ]
    result, _, _ = await run_research(script, tmp_path)
    assert result.sufficient
    assert [r.tool_name for r in result.receipts] == ["get_entity_network", "get_verse"]
    assert result.rounds >= 3


def test_research_budget_defaults_match_30_calls_150k_tokens():
    limits = ResearchLimits()
    assert limits.max_llm_calls == 30
    assert limits.max_llm_total_tokens == 150_000
    assert limits.protected_finalization_calls == 3
    assert limits.protected_finalization_tokens == 25_000
