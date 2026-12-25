from __future__ import annotations

import pytest

from backend.agents.entity_catalogue import EntityCatalogue


def _snapshot_doc(index: dict) -> dict:
    return {
        "metadata": {
            "source_url": "https://visvarupa.pages.dev/data/api-index.json",
            "retrieved_at": "2026-12-25T00:00:00+00:00",
            "content_sha256": "abc",
            "attribution": "Visvarupa API index (CC BY 4.0)",
            "entities": len(index["ents"]),
        },
        "index": index,
    }


@pytest.mark.asyncio
async def test_lookup_entities_matches_case_diacritics_and_aliases():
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
                "shreyas sreyas",
            ],
            ["upan:concept/preyas", "Preyas", 1, 950, "up:katha.1.2.2", 0, 9, "preya preyas"],
        ],
    }
    catalog = EntityCatalogue.from_snapshot_document(_snapshot_doc(index))
    shreyas = await catalog.lookup(query="shreyas")
    assert shreyas["results"][0]["id"] == "upan:concept/shreyas"
    with_diacritic = await catalog.lookup(query="śreyas")
    assert with_diacritic["results"][0]["id"] == "upan:concept/shreyas"
    alias_hit = await catalog.lookup(query="sreyas")
    assert alias_hit["results"][0]["match_reason"] in {
        "exact_label",
        "exact_alias",
        "alias_contains_query",
    }


@pytest.mark.asyncio
async def test_lookup_entities_preserves_multiword_names_and_filters():
    index = {
        "ent_cols": ["id", "label", "kind", "rank", "first", "hub", "cited", "aka"],
        "kinds": ["person", "concept", "text"],
        "hubs": [{"id": "canon:text/katha-upanishad"}],
        "ents": [
            ["upan:text/katha", "Katha Upanishad", 2, 1000, "up:katha.1.1.1", 0, 100, "katha"],
            ["gita:concept/karma", "Karma", 1, 900, "bg:2.47", 0, 80, "karmam"],
        ],
    }
    catalog = EntityCatalogue.from_snapshot_document(_snapshot_doc(index))
    multiword = await catalog.lookup(query="katha upanishad", kind="text", corpus="upan")
    assert multiword["count"] == 1
    assert multiword["results"][0]["id"] == "upan:text/katha"
    gita_alias = await catalog.lookup(query="karma", corpus="bhagavad-gita")
    assert gita_alias["count"] == 1
    assert gita_alias["results"][0]["id"] == "gita:concept/karma"

    limited = await catalog.lookup(query="a", limit=1)
    assert len(limited["results"]) <= 1

    none = await catalog.lookup(query="nonexistent term", corpus="upan", kind="concept")
    assert none["count"] == 0


@pytest.mark.asyncio
async def test_lookup_entities_parses_dynamic_column_order():
    index = {
        "ent_cols": ["label", "aka", "id", "first", "hub", "kind", "rank", "cited"],
        "kinds": ["person", "concept"],
        "hubs": [{"id": "canon:concept/atman"}],
        "ents": [
            ["Ātman", "atma", "upan:concept/atman", "up:katha.1.2.20", 0, 1, 1000, 21],
        ],
    }
    catalog = EntityCatalogue.from_snapshot_document(_snapshot_doc(index))
    result = await catalog.lookup(query="atma")
    assert result["count"] == 1
    row = result["results"][0]
    assert row["id"] == "upan:concept/atman"
    assert row["kind"] == "concept"
    assert row["hub"] == "canon:concept/atman"
