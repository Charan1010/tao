"""Planner context index for the Visvarupa knowledge graph (02 §2.1, 06 F3).

Describes what the *external* Visvarupa graph can answer through its MCP server. It is context for
the planner, not a knowledge store of our own:

1. **Overview (always):** scriptures, traditions, search selectors, locus prefixes, live counts and
   the validated MCP tools — parsed from the ``visvarupa://canon`` resource (~2 KB).
2. **Overview guidance (per topic):** deterministic keyword hints from reviewed aliases/keywords.
3. **Details (on demand, selected corpora only):** theme summary, category, chapter/section
   hierarchy, counts and sources/licences from ``visvarupa://text/<slug>``. The server does not
   expose per-chapter listings; that is reported as unknown, never invented.

Resource text is third-party: only bounded, regex-extracted fields reach a model. When a resource
is unavailable or unparsable, the reviewed static registry (``visvarupa_catalog.json``) is used and
coverage is marked ``unknown``. The finished index is a versioned JSON artifact per revision.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.core.models import SUPPORTED_CORPORA
from backend.providers.azure_llm import LanguageModel, Usage
from backend.providers.visvarupa_mcp import McpError, ResourceContent, VisvarupaClient
from backend.storage.interface import ArtifactStore, put_json, revision_key

log = logging.getLogger(__name__)

INDEX_SCHEMA_VERSION = 1
REGISTRY_PATH = Path(__file__).with_name("visvarupa_catalog.json")
CHANNEL_SCOPE = (
    "Indian philosophy only, using the Sacred Texts available in Visvarupa. "
    "Single-topic explainer for a faceless YouTube channel; no debate format; "
    "no Taoism or other non-Indian traditions."
)
MAX_PREVIOUS_TOPICS = 30
COVERAGE_NOTE = (
    "Counts are live server metadata. Per-chapter listings are not exposed by the server; "
    "verse addresses must be confirmed with get_verse during research."
)
REFRESH_STRATEGY = (
    "Overview and details are fetched from the live MCP server at the start of every draft "
    "revision and frozen in that revision's snapshot. The static registry is reviewed manually "
    "(registry_version) and only used for selector mapping, topic hints and fallback."
)
FALLBACK_POLICY = (
    "If a catalogue resource is unavailable or cannot be parsed, the reviewed static registry "
    "supplies titles and traditions and coverage is marked 'unknown'; nothing is inferred."
)


@dataclass(frozen=True)
class CorpusEntry:
    title: str
    tradition: str
    text_id: str  # id used in visvarupa://canon
    resource_slug: str  # visvarupa://text/<slug>
    description: str
    themes: tuple[str, ...]
    example_question_types: tuple[str, ...]
    aliases: tuple[str, ...]
    keywords: tuple[str, ...]


def _load_registry() -> tuple[str, dict[str, CorpusEntry]]:
    data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    corpora = {
        selector: CorpusEntry(
            title=v["title"],
            tradition=v["tradition"],
            text_id=v["text_id"],
            resource_slug=v["resource_slug"],
            description=v["description"],
            themes=tuple(v["themes"]),
            example_question_types=tuple(v["example_question_types"]),
            aliases=tuple(v["aliases"]),
            keywords=tuple(v["keywords"]),
        )
        for selector, v in data["corpora"].items()
    }
    if set(corpora) != set(SUPPORTED_CORPORA):
        raise RuntimeError("visvarupa_catalog.json and SUPPORTED_CORPORA disagree")
    return data["registry_version"], corpora


REGISTRY_VERSION, CORPUS_REGISTRY = _load_registry()


@dataclass(frozen=True)
class ContextLimits:
    max_overview_chars: int = 6000
    max_detail_chars: int = 1500
    max_selected_corpora: int = 3

    def as_dict(self) -> dict[str, int]:
        return dict(vars(self))


class CatalogTooLarge(ValueError):
    pass


# --- parsing of third-party resource Markdown -------------------------------------------

_CANON_LINE = re.compile(
    r"^- \*\*(?P<title>[^*]{1,120})\*\* \(`(?P<id>[a-z0-9-]{1,32})`, "
    r"corpora (?P<corpora>[^)]{1,120})\): (?P<verses>[\d,]{1,12}) verses, "
    r"(?P<entities>[\d,]{1,12}) entities"
)
_CANON_TOTALS = re.compile(
    r"(?P<texts>\d+) Sacred Texts · (?P<verses>[\d,]+) verses · (?P<entities>[\d,]+) entities"
    r" · (?P<connections>[\d,]+) cited connections"
)
_CODE = re.compile(r"`([a-z0-9-]{1,16})`")
_TEXT_CORPUS = re.compile(r"`([a-z0-9-]{1,16})` ([^`(;]{1,80}?) \(([^)]{1,80})\)")
_TEXT_CATEGORY = re.compile(r"^- id `[a-z0-9-]{1,32}` · (?P<category>[a-z0-9 -]{1,60})$")
_TEXT_COUNTS = re.compile(
    r"^- (?P<verses>[\d,]+) verses, (?P<cited>[\d,]+) cited, (?P<entities>[\d,]+) entities, "
    r"(?P<connections>[\d,]+) connections"
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def _clean(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", _CONTROL.sub(" ", text)).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _int(value: str) -> int:
    return int(value.replace(",", ""))


def _size(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False))


def parse_canon(text: str) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """Return ({canon text id: live overview}, totals) from the visvarupa://canon Markdown."""
    entries: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        match = _CANON_LINE.match(line.strip())
        if match:
            entries[match["id"]] = {
                "verses": _int(match["verses"]),
                "entities": _int(match["entities"]),
                "locus_prefixes": _CODE.findall(match["corpora"])[:6],
            }
    totals_match = _CANON_TOTALS.search(text)
    totals = {k: _int(v) for k, v in totals_match.groupdict().items()} if totals_match else {}
    return entries, totals


def parse_text_resource(text: str) -> dict[str, Any]:
    """Extract bounded fields from a visvarupa://text/<slug> Markdown document."""
    lines = [line.rstrip() for line in text.splitlines()]
    theme = next(
        (ln for ln in lines[1:] if ln.strip() and not ln.startswith(("#", "-", "http"))), ""
    )
    out: dict[str, Any] = {"theme": _clean(theme, 300), "sections": []}
    for line in lines:
        if line.startswith("- corpora:"):
            out["sections"] = [
                {"locus_prefix": code, "name": _clean(name, 80), "hierarchy": _clean(h, 80)}
                for code, name, h in _TEXT_CORPUS.findall(line)
            ][:6]
        if category := _TEXT_CATEGORY.match(line):
            out["category"] = category["category"]
        if counts := _TEXT_COUNTS.match(line):
            out["counts"] = {k: _int(v) for k, v in counts.groupdict().items()}
    sources: list[dict[str, str]] = []
    in_sources = False
    for line in lines:
        if line.startswith("## "):
            in_sources = line.strip().lower() == "## sources"
            continue
        if in_sources and line.startswith("- "):
            parts = [p.strip() for p in line[2:].split(" — ")]
            if len(parts) >= 2:
                sources.append({"source": _clean(parts[0], 160), "licence": _clean(parts[1], 160)})
    out["text_editions"] = sources[:6]
    return out


# --- deterministic topic hints ----------------------------------------------------------


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in decomposed if c.isascii())))


_SUFFIXES = ("ments", "ment", "ness", "ings", "ing", "ions", "ion", "ed", "es", "s")


def _stem(word: str) -> str:
    """Tiny suffix stripper so 'attached'/'attachment'/'attaching' share the stem 'attach'."""
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            word = word[: -len(suffix)]
            break
    return word[:-1] if word.endswith("e") and len(word) > 4 else word


def _stems(text: str) -> str:
    return " ".join(_stem(w) for w in _fold(text).split())


def keyword_corpus_hints(text: str | None) -> list[str]:
    """Registry selectors whose reviewed keywords occur in ``text`` (diacritic-insensitive,
    whole words, light stemming)."""
    if not text:
        return []
    folded = f" {_stems(text)} "
    scored = []
    for selector, entry in CORPUS_REGISTRY.items():
        terms = [*entry.keywords, *entry.aliases, *entry.themes]
        hits = sum(1 for kw in terms if f" {_stems(kw)} " in folded)
        if hits:
            scored.append((-hits, selector))
    return [selector for _, selector in sorted(scored)]


# --- builder ----------------------------------------------------------------------------


class CatalogBuilder:
    def __init__(self, client: VisvarupaClient, limits: ContextLimits | None = None) -> None:
        self._client = client
        self.limits = limits or ContextLimits()
        self.resources: list[ResourceContent] = []
        self.warnings: list[str] = []

    async def _read(self, uri: str) -> ResourceContent | None:
        try:
            content = await self._client.read_resource(uri)
        except McpError as exc:
            self.warnings.append(f"{uri}: unavailable ({type(exc).__name__})")
            log.warning("Catalogue resource %s unavailable: %s", uri, exc)
            return None
        self.resources.append(content)
        return content

    async def overview(self, previous_topics: list[str]) -> dict[str, Any]:
        """Step 1: compact index of what the graph covers, within ``max_overview_chars``."""
        capabilities = self._client.capability_catalog()
        canon = await self._read("visvarupa://canon")
        parsed, totals = parse_canon(canon.text) if canon else ({}, {})
        if canon and not parsed:
            self.warnings.append("visvarupa://canon: no text entries could be parsed")
        known_ids = {entry.text_id for entry in CORPUS_REGISTRY.values()}
        for unknown in sorted(set(parsed) - known_ids):
            self.warnings.append(f"server lists unreviewed text {unknown!r} (not offered)")

        corpora = []
        for selector, entry in CORPUS_REGISTRY.items():
            item: dict[str, Any] = {
                "search_selector": selector,
                "title": entry.title,
                "tradition": entry.tradition,
                "description": entry.description,
                "themes": list(entry.themes)[:6],
                "example_question_types": list(entry.example_question_types)[:4],
                "aliases": list(entry.aliases)[:8],
            }
            live = parsed.get(entry.text_id)
            if live:
                item.update(live, coverage="verified")
            else:
                item["coverage"] = "unknown"
            corpora.append(item)

        overview: dict[str, Any] = {
            "channel_scope": CHANNEL_SCOPE,
            "knowledge_graph": {
                "name": "Visvarupa",
                "totals": totals or "unknown",
                "coverage_note": COVERAGE_NOTE,
            },
            "tools": capabilities["capabilities"],
            "corpora": corpora,
            "previous_topics": [_clean(t, 200) for t in previous_topics[-MAX_PREVIOUS_TOPICS:]],
        }
        limit = self.limits.max_overview_chars
        while _size(overview) > limit and overview["previous_topics"]:
            overview["previous_topics"].pop(0)  # oldest first
        if _size(overview) > limit:
            for corpus in overview["corpora"]:
                corpus["aliases"] = corpus.get("aliases", [])[:4]
                corpus["example_question_types"] = corpus.get("example_question_types", [])[:2]
                corpus["themes"] = corpus.get("themes", [])[:4]
                corpus["description"] = _clean(corpus.get("description", ""), 120)
        if _size(overview) > limit:
            for corpus in overview["corpora"]:
                corpus["aliases"] = corpus.get("aliases", [])[:2]
                corpus["example_question_types"] = corpus.get("example_question_types", [])[:1]
                corpus["themes"] = corpus.get("themes", [])[:2]
                corpus["description"] = _clean(corpus.get("description", ""), 80)
        if _size(overview) > limit:
            for corpus in overview["corpora"]:
                corpus.pop("aliases", None)
                corpus.pop("example_question_types", None)
                corpus["themes"] = corpus.get("themes", [])[:1]
                corpus["description"] = _clean(corpus.get("description", ""), 48)
        if _size(overview) > limit:
            overview["tools"] = [{"name": t["name"]} for t in overview["tools"]]
        if _size(overview) > limit:
            raise CatalogTooLarge(f"overview is {_size(overview)} chars (limit {limit})")
        self._canon = canon
        self._overview_source = "visvarupa://canon" if parsed else "static-registry"
        return overview

    async def corpus_details(self, selectors: list[str]) -> list[dict[str, Any]]:
        """Step 3 input: verified metadata for the selected corpora only, each size-bounded."""
        details: list[dict[str, Any]] = []
        for selector in list(dict.fromkeys(selectors))[: self.limits.max_selected_corpora]:
            entry = CORPUS_REGISTRY.get(selector)
            if entry is None:
                self.warnings.append(f"unknown corpus selector {selector!r} skipped")
                continue
            uri = f"visvarupa://text/{entry.resource_slug}"
            content = await self._read(uri)
            detail: dict[str, Any] = {
                "search_selector": selector,
                "title": entry.title,
                "tradition": entry.tradition,
            }
            if content is None:
                detail.update(coverage="unknown", note="details unavailable from server")
            else:
                parsed = parse_text_resource(content.text)
                detail.update(parsed)
                detail["coverage"] = "verified" if "counts" in parsed else "unknown"
                detail["chapter_listing"] = "unknown (not exposed by server)"
            while _size(detail) > self.limits.max_detail_chars and detail.get("text_editions"):
                detail["text_editions"].pop()
            if _size(detail) > self.limits.max_detail_chars:
                detail["theme"] = _clean(detail.get("theme", ""), 80)
            details.append(detail)
        return details

    def provenance(self) -> dict[str, Any]:
        canon = getattr(self, "_canon", None)
        return {
            "endpoint": self._client.endpoint,
            "server_version": self._client.server_info.get("version"),
            "protocol_version": self._client.protocol_version,
            "overview_source": getattr(self, "_overview_source", "static-registry"),
            "resources": [
                {"uri": r.uri, "sha256": r.content_sha256, "retrieved_at": r.retrieved_at}
                for r in self.resources
            ],
            "canon_sha256": canon.content_sha256 if canon else None,
            "registry_version": REGISTRY_VERSION,
        }


@dataclass
class PlannerContextIndex:
    overview: dict[str, Any]
    keyword_hints: list[str]
    document: dict[str, Any]

    @property
    def version(self) -> str:
        return self.document["index_version"]


async def build_context_index(
    builder: CatalogBuilder,
    llm: LanguageModel | None,
    *,
    question: str | None,
    previous_topics: list[str],
    usage: Usage | None = None,
) -> PlannerContextIndex:
    """Step 1 overview + deterministic topic hints. No corpus detail fetch before planning."""
    del llm, usage
    overview = await builder.overview(previous_topics)
    hints = keyword_corpus_hints(question)[: builder.limits.max_selected_corpora]
    content = {"overview": overview, "keyword_hints": hints}
    index_version = hashlib.sha256(
        json.dumps(content, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()[:16]
    document = {
        "schema_version": INDEX_SCHEMA_VERSION,
        "index_version": index_version,
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        **content,
        "provenance": builder.provenance(),
        "refresh_strategy": REFRESH_STRATEGY,
        "fallback": FALLBACK_POLICY,
        "context_limits": builder.limits.as_dict(),
        "warnings": list(builder.warnings),
    }
    return PlannerContextIndex(overview, hints, document)


def build_catalog(client: VisvarupaClient, previous_topics: list[str]) -> dict[str, Any]:
    """Static overview without resource reads (coverage ``unknown``); offline fallback."""
    catalog = client.capability_catalog()
    return {
        "channel_scope": CHANNEL_SCOPE,
        "knowledge_graph": {
            "name": "Visvarupa",
            "totals": "unknown",
            "coverage_note": COVERAGE_NOTE,
        },
        "tools": catalog["capabilities"],
        "corpora": [
            {
                "search_selector": s,
                "title": e.title,
                "tradition": e.tradition,
                "description": e.description,
                "themes": list(e.themes)[:6],
                "example_question_types": list(e.example_question_types)[:4],
                "aliases": list(e.aliases)[:8],
                "coverage": "unknown",
            }
            for s, e in CORPUS_REGISTRY.items()
        ],
        "previous_topics": [_clean(t, 200) for t in previous_topics[-MAX_PREVIOUS_TOPICS:]],
    }


def full_registry_context() -> dict[str, Any]:
    """Return the full reviewed Visvarupa registry JSON for downstream prompt context."""
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def _resource_key_name(uri: str) -> str:
    return uri.removeprefix("visvarupa://").replace("/", "-") + ".json"


async def persist_context_index(
    store: ArtifactStore,
    episode_id: str,
    revision: int,
    builder: CatalogBuilder,
    index: PlannerContextIndex,
) -> dict[str, str]:
    """Per-revision snapshot: raw resource bytes + the exact index the models were shown."""
    resources: dict[str, str] = {}
    for i, content in enumerate(builder.resources, start=1):
        key = revision_key(episode_id, revision, "catalog", _resource_key_name(content.uri))
        await store.put_bytes(key, content.raw_response, content_type="application/json")
        resources[f"catalog_resource_{i:02d}"] = key
    snapshot_key = revision_key(episode_id, revision, "catalog_snapshot.json")
    await put_json(store, snapshot_key, index.document)
    return {"catalog_snapshot": snapshot_key, **resources}
