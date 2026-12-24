"""Planner context index: corpus selection, bounded context, unknown coverage, provenance."""

from __future__ import annotations

import json
import uuid

import httpx2
import pytest

from backend.agents.catalog import (
    CORPUS_REGISTRY,
    CatalogBuilder,
    CatalogTooLarge,
    ContextLimits,
    build_context_index,
    keyword_corpus_hints,
    parse_canon,
    parse_text_resource,
    persist_context_index,
)
from backend.providers.azure_llm import LlmResponse, ScriptedLanguageModel, scripted_json
from backend.storage.interface import get_json, revision_key
from backend.storage.local import LocalArtifactStore
from tests.mcp_replay import Replay, make_client

CANON_MD = """# Viśvarūpa

9 Sacred Texts · 138,214 verses · 5,544 entities · 171,627 cited connections · 361 multi-text hubs

- **Bhagavad Gītā** (`gita`, corpora `bg`): 701 verses, 157 entities — https://visvarupa.pages.dev/explore/bhagavad-gita
- **The Principal Upaniṣads** (`upan`, corpora `up`): 1,706 verses, 163 entities — https://visvarupa.pages.dev/explore/upanishads
- **Vālmīki Rāmāyaṇa** (`ram`, corpora `vr`, `vr-ce`): 42,222 verses, 464 entities — https://x
- **Tao Te Ching** (`tao`, corpora `ttc`): 81 verses, 10 entities — https://x
"""

GITA_MD = """# Bhagavad Gītā

Seven hundred verses on acting rightly when every option costs something.

- id `gita` · itihasa-embedded-text
- corpora: `bg` Bhagavad Gītā (adhyaya › shloka)
- 701 verses, 701 cited, 157 entities, 3,907 connections

## Sources

- The Gita Initiative: gita/gita — Unlicense — https://github.com/gita/gita
- Srimad-Bhagavad-Gita, tr. Swami Swarupananda (1909) — Public domain (published 1909) — https://x
"""


def resources(overrides: dict[str, str | None]):
    """Serve resources/read with given Markdown (None = server error) on top of the replay."""

    def respond(request, body):
        uri = body["params"]["uri"]
        text = overrides.get(uri)
        if text is None:
            return httpx2.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "error": {"code": -32002, "message": "x"},
                },
            )
        result = {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": text}]}
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    return {"resources/read": respond}


async def builder_with(overrides, limits=None) -> tuple[CatalogBuilder, Replay]:
    replay = Replay(resources(overrides))
    client, _ = make_client(replay)
    await client.connect()
    return CatalogBuilder(client, limits), replay


def selection(*selectors: str) -> LlmResponse:
    return scripted_json({"search_selectors": list(selectors), "reason": "relevant"})


# --- parsing ----------------------------------------------------------------------------


def test_parse_canon_extracts_live_counts_and_prefixes():
    entries, totals = parse_canon(CANON_MD)
    assert entries["gita"] == {"verses": 701, "entities": 157, "locus_prefixes": ["bg"]}
    assert entries["ram"]["locus_prefixes"] == ["vr", "vr-ce"]
    assert totals["verses"] == 138214


def test_parse_text_resource_extracts_theme_sections_and_editions():
    parsed = parse_text_resource(GITA_MD)
    assert parsed["theme"].startswith("Seven hundred verses")
    assert parsed["category"] == "itihasa-embedded-text"
    assert parsed["sections"] == [
        {"locus_prefix": "bg", "name": "Bhagavad Gītā", "hierarchy": "adhyaya › shloka"}
    ]
    assert parsed["counts"]["cited"] == 701
    assert parsed["text_editions"][1]["licence"] == "Public domain (published 1909)"


# --- step 1: overview -------------------------------------------------------------------


async def test_overview_is_compact_verified_and_never_offers_unreviewed_texts():
    builder, _ = await builder_with({"visvarupa://canon": CANON_MD})
    overview = await builder.overview(previous_topics=["What is dharma?"])
    by_sel = {c["search_selector"]: c for c in overview["corpora"]}
    assert set(by_sel) == set(CORPUS_REGISTRY)
    assert by_sel["bhagavad-gita"]["coverage"] == "verified"
    assert by_sel["bhagavad-gita"]["verses"] == 701
    assert by_sel["yoga"]["coverage"] == "unknown"  # not in this canon listing: not invented
    assert "verses" not in by_sel["yoga"]
    assert "tao" not in json.dumps(overview["corpora"]).lower()
    assert any("unreviewed text 'tao'" in w for w in builder.warnings)
    assert "inputSchema" not in json.dumps(overview)
    assert len(json.dumps(overview, ensure_ascii=False)) <= 6000


async def test_overview_falls_back_to_registry_with_unknown_coverage():
    builder, _ = await builder_with({"visvarupa://canon": None})
    overview = await builder.overview(previous_topics=[])
    assert {c["coverage"] for c in overview["corpora"]} == {"unknown"}
    assert overview["knowledge_graph"]["totals"] == "unknown"
    assert builder.provenance()["overview_source"] == "static-registry"
    assert any("visvarupa://canon: unavailable" in w for w in builder.warnings)


async def test_overview_respects_limit_by_dropping_oldest_topics():
    builder, _ = await builder_with(
        {"visvarupa://canon": CANON_MD}, ContextLimits(max_overview_chars=4200)
    )
    topics = [f"Topic number {i} " + "x" * 150 for i in range(30)]
    overview = await builder.overview(previous_topics=topics)
    assert len(json.dumps(overview, ensure_ascii=False)) <= 4200
    assert overview["previous_topics"] and overview["previous_topics"][-1].startswith(
        "Topic number 29"
    )
    assert len(overview["previous_topics"]) < 30


async def test_overview_too_large_even_without_topics_is_an_error():
    builder, _ = await builder_with(
        {"visvarupa://canon": CANON_MD}, ContextLimits(max_overview_chars=500)
    )
    with pytest.raises(CatalogTooLarge):
        await builder.overview(previous_topics=[])


# --- step 2: relevant corpus selection ---------------------------------------------------


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("What does Krishna tell Arjuna about duty?", "bhagavad-gita"),
        ("Naciketas and the Katha Upanishad", "upan"),
        ("Patañjali on citta-vṛtti", "yoga"),
        ("Why did Rāma go into exile with Sītā?", "ramayana"),
        ("Abhinavagupta and recognition in Kashmir Shaivism", "trika"),
        # Live Ollama run 2026-12-24: missed before stemming, so a 3B model picked the wrong texts.
        ("Can we act without being attached to the results of our actions?", "bhagavad-gita"),
        ("How do I stop worrying about the outcomes of my work?", "bhagavad-gita"),
    ],
)
def test_keyword_hints_find_the_relevant_text(question, expected):
    assert keyword_corpus_hints(question)[0] == expected


def test_keyword_hints_ignore_substrings_and_empty_input():
    assert keyword_corpus_hints("What is dharma?") == []  # 'rama' inside 'dharma' must not match
    assert keyword_corpus_hints(None) == []


async def test_selection_merges_hints_and_validated_model_choice_with_cap():
    builder, _ = await builder_with({"visvarupa://canon": CANON_MD})
    overview = await builder.overview([])
    llm = ScriptedLanguageModel([selection("tao-te-ching", "upan", "bhagavad-gita", "mbh")])
    chosen = await builder.select_corpora(llm, "Krishna on action", overview)
    assert chosen.keyword_hints == ["bhagavad-gita"]
    assert chosen.rejected == ["tao-te-ching"]
    assert chosen.selected == ["bhagavad-gita", "upan", "mbh"]  # hints first, capped at 3
    schema = llm.requests[0]["response_schema"][1]
    assert "enum" in schema["properties"]["search_selectors"]["items"]


async def test_selection_survives_bad_model_output_using_hints_only():
    builder, _ = await builder_with({"visvarupa://canon": CANON_MD})
    overview = await builder.overview([])
    llm = ScriptedLanguageModel([LlmResponse(content="not json")])
    chosen = await builder.select_corpora(llm, "Yoga sutras on samadhi", overview)
    assert chosen.selected == ["yoga"]
    assert any("corpus selection by model failed" in w for w in builder.warnings)


# --- step 3 input: on-demand details -----------------------------------------------------


async def test_details_fetched_only_for_selected_corpora_and_bounded():
    builder, replay = await builder_with(
        {"visvarupa://canon": CANON_MD, "visvarupa://text/bhagavad-gita": GITA_MD},
        ContextLimits(max_detail_chars=700),
    )
    details = await builder.corpus_details(["bhagavad-gita"])
    uris = [b["params"]["uri"] for b in replay.bodies() if b.get("method") == "resources/read"]
    assert uris == ["visvarupa://text/bhagavad-gita"]
    [gita] = details
    assert gita["coverage"] == "verified"
    assert gita["chapter_listing"].startswith("unknown")
    assert len(json.dumps(gita, ensure_ascii=False)) <= 700


async def test_details_unavailable_or_unparsable_is_unknown_not_invented():
    builder, _ = await builder_with(
        {"visvarupa://text/upanishads": None, "visvarupa://text/yoga-sutras": "# Yoga\n\nhello"}
    )
    upan, yoga = await builder.corpus_details(["upan", "yoga", "not-a-corpus"])
    assert upan["coverage"] == "unknown" and "sections" not in upan
    assert yoga["coverage"] == "unknown" and "counts" not in yoga
    assert any("not-a-corpus" in w for w in builder.warnings)


async def test_resource_reads_are_allowlisted():
    from backend.providers.visvarupa_mcp import ResourceNotAllowed

    builder, _ = await builder_with({})
    with pytest.raises(ResourceNotAllowed):
        await builder._client.read_resource("visvarupa://hubs")
    with pytest.raises(ResourceNotAllowed):
        await builder._client.read_resource("https://evil.example/x")


# --- versioned artifact -------------------------------------------------------------------


async def test_context_index_is_versioned_with_provenance_and_persisted(tmp_path):
    builder, _ = await builder_with(
        {"visvarupa://canon": CANON_MD, "visvarupa://text/bhagavad-gita": GITA_MD}
    )
    llm = ScriptedLanguageModel([selection("bhagavad-gita")])
    index = await build_context_index(
        builder, llm, question="Krishna on action", previous_topics=[]
    )
    doc = index.document
    assert doc["schema_version"] == 1 and len(index.version) == 16
    assert doc["selection"]["selected"] == ["bhagavad-gita"]
    assert [d["search_selector"] for d in doc["details"]] == ["bhagavad-gita"]
    assert doc["context_limits"]["max_selected_corpora"] == 3
    assert doc["refresh_strategy"] and doc["fallback"]
    prov = doc["provenance"]
    assert prov["overview_source"] == "visvarupa://canon"
    assert [r["uri"] for r in prov["resources"]] == [
        "visvarupa://canon",
        "visvarupa://text/bhagavad-gita",
    ]

    store = LocalArtifactStore(tmp_path)
    ep = str(uuid.uuid4())
    keys = await persist_context_index(store, ep, 1, builder, index)
    assert (await get_json(store, keys["catalog_snapshot"]))["index_version"] == index.version
    assert await store.exists(revision_key(ep, 1, "catalog", "canon.json"))
    assert await store.exists(revision_key(ep, 1, "catalog", "text-bhagavad-gita.json"))
