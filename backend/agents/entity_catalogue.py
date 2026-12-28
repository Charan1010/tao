from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from difflib import SequenceMatcher
from typing import Any

import httpx2

from backend.agents.catalog import CORPUS_REGISTRY
from backend.storage.interface import ArtifactStore, get_json, put_json, revision_key

ENTITY_INDEX_URL = "https://visvarupa.pages.dev/data/api-index.json"
ENTITY_INDEX_ATTRIBUTION = "Visvarupa API index (CC BY 4.0)"
ENTITY_INDEX_USER_AGENT = "tao-entity-catalogue/1.0"
_ALNUM = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class EntityMatch:
    id: str
    label: str
    kind: str
    first_locus: str
    aliases: list[str]
    hub: str | None
    rank_hint: int | None


def _fold(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text).lower()
    stripped = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return " ".join(_ALNUM.findall(stripped))


def _tokens(text: str) -> set[str]:
    return set(_fold(text).split())


def _to_aliases(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return []
        return [p.strip() for p in re.split(r"[|;,/]\s*", cleaned) if p.strip()]
    return []


def _known_corpus_filters() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for selector, entry in CORPUS_REGISTRY.items():
        selector_folded = _fold(selector)
        text_id_folded = _fold(entry.text_id)
        names = {selector_folded, text_id_folded}
        names.update(_fold(alias) for alias in entry.aliases if alias)
        names.add(_fold(entry.title))
        names.add(_fold(entry.resource_slug))
        prefixes = {entry.text_id.lower()}
        if selector == "bhagavad-gita":
            prefixes.add("gita")
        out[selector_folded] = {p for p in prefixes if p}
        for name in names:
            if name:
                out.setdefault(name, set()).update(out[selector_folded])
    return out


_CORPUS_FILTERS = _known_corpus_filters()


class EntityCatalogue:
    def __init__(
        self,
        store: ArtifactStore,
        episode_id: str,
        revision: int,
        *,
        source_url: str = ENTITY_INDEX_URL,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        self._store = store
        self._source_url = source_url
        self._owns_http = http_client is None
        self._http = http_client or httpx2.AsyncClient()
        self._snapshot_key = revision_key(
            episode_id, revision, "catalog", "entity_index_snapshot.json"
        )
        self._loaded = False
        self._matches: list[EntityMatch] = []
        self._metadata: dict[str, Any] = {}

    @classmethod
    def from_snapshot_document(cls, document: dict[str, Any]) -> EntityCatalogue:
        obj = cls.__new__(cls)
        obj._store = None
        obj._source_url = str(document.get("source_url") or ENTITY_INDEX_URL)
        obj._http = None
        obj._owns_http = False
        obj._snapshot_key = ""
        obj._loaded = True
        obj._matches = obj._parse_matches(document.get("index") or {})
        obj._metadata = dict(document.get("metadata") or {})
        return obj

    async def aclose(self) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()

    async def ensure_loaded(self) -> None:
        if self._loaded:
            return
        if await self._store.exists(self._snapshot_key):
            cached = await get_json(self._store, self._snapshot_key)
            self._matches = self._parse_matches(cached.get("index") or {})
            self._metadata = dict(cached.get("metadata") or {})
            self._loaded = True
            return

        headers = {"Accept": "application/json", "User-Agent": ENTITY_INDEX_USER_AGENT}
        response = await self._http.get(self._source_url, headers=headers, timeout=30.0)
        response.raise_for_status()
        payload = response.json()
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        self._matches = self._parse_matches(payload)
        self._metadata = {
            "source_url": self._source_url,
            "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "content_sha256": hashlib.sha256(raw).hexdigest(),
            "attribution": ENTITY_INDEX_ATTRIBUTION,
            "entities": len(self._matches),
        }
        snapshot = {"metadata": self._metadata, "index": payload}
        await put_json(self._store, self._snapshot_key, snapshot)
        self._loaded = True

    @staticmethod
    def tool_definition() -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": "lookup_entities",
                "description": (
                    "Local Visvarupa index lookup for entity discovery by name/concept/alias. "
                    "Returns indexed candidates only; all evidence must still come from "
                    "MCP tool receipts."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "minLength": 1, "maxLength": 120},
                        "corpus": {"type": "string"},
                        "kind": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
        }

    async def lookup(
        self, *, query: str, corpus: str | None = None, kind: str | None = None, limit: int = 20
    ) -> dict[str, Any]:
        await self.ensure_loaded()
        query = query.strip()
        cap = max(1, min(int(limit), 50))
        if not query:
            return {"query": query, "results": [], "count": 0, "source": self._metadata}
        query_folded = _fold(query)
        query_tokens = _tokens(query)
        corpus_folded = _fold(corpus or "")
        kind_folded = _fold(kind or "")
        corpus_prefixes = _CORPUS_FILTERS.get(
            corpus_folded, {corpus_folded} if corpus_folded else set()
        )

        scored: list[tuple[int, float, dict[str, Any]]] = []
        for item in self._matches:
            if corpus_folded:
                corpus_hit = (
                    any(item.id.lower().startswith(f"{prefix}:") for prefix in corpus_prefixes)
                    or any(
                        item.first_locus.lower().startswith(f"{prefix}:")
                        for prefix in corpus_prefixes
                    )
                    or corpus_folded in item.id.lower()
                )
                if not corpus_hit:
                    continue
            if kind_folded and _fold(item.kind) != kind_folded:
                continue
            outcome = self._score_match(item, query_folded, query_tokens)
            if outcome is None:
                continue
            tier, score, reason = outcome
            scored.append(
                (
                    -tier,
                    -score,
                    {
                        "id": item.id,
                        "label": item.label,
                        "kind": item.kind,
                        "first_locus": item.first_locus,
                        "aliases": item.aliases[:12],
                        "hub": item.hub,
                        "rank_hint": item.rank_hint,
                        "match_reason": reason,
                        "match_score": round(score, 4),
                    },
                )
            )
        scored.sort(key=lambda t: (t[0], t[1], t[2]["label"].lower()))
        results = [row for _, _, row in scored[:cap]]
        return {"query": query, "results": results, "count": len(results), "source": self._metadata}

    @staticmethod
    def _score_match(
        item: EntityMatch, query_folded: str, query_tokens: set[str]
    ) -> tuple[int, float, str] | None:
        label_folded = _fold(item.label)
        alias_folded = [_fold(a) for a in item.aliases if a]
        if not query_folded:
            return None
        if label_folded == query_folded:
            return (4, 1.0, "exact_label")
        if query_folded in alias_folded:
            return (4, 0.99, "exact_alias")
        if query_folded in label_folded and len(query_folded) >= 3:
            return (3, 0.93, "label_contains_query")
        for alias in alias_folded:
            if query_folded in alias and len(query_folded) >= 3:
                return (3, 0.91, "alias_contains_query")

        best_score = 0.0
        best_reason = ""
        for candidate, source in [(label_folded, "label"), *[(a, "alias") for a in alias_folded]]:
            if not candidate:
                continue
            candidate_tokens = set(candidate.split())
            overlap = (
                len(query_tokens & candidate_tokens) / len(query_tokens | candidate_tokens)
                if query_tokens and candidate_tokens
                else 0.0
            )
            fuzzy = SequenceMatcher(None, query_folded, candidate).ratio()
            score = max(0.0, 0.65 * overlap + 0.35 * fuzzy)
            if score > best_score:
                best_score = score
                best_reason = f"{source}_token_overlap_fuzzy"
        if best_score >= 0.35:
            return (2, best_score, best_reason or "fuzzy")
        return None

    @staticmethod
    def _parse_matches(payload: dict[str, Any]) -> list[EntityMatch]:
        ent_cols = payload.get("ent_cols")
        ents = payload.get("ents")
        kinds = payload.get("kinds")
        hubs = payload.get("hubs")
        if not isinstance(ent_cols, list) or not isinstance(ents, list):
            raise ValueError("Invalid entity index payload: missing ent_cols/ents")
        col_index = {str(name): idx for idx, name in enumerate(ent_cols)}
        out: list[EntityMatch] = []
        for row in ents:
            if not isinstance(row, list):
                continue
            item = {name: row[idx] for name, idx in col_index.items() if idx < len(row)}
            entity_id = str(item.get("id") or "").strip()
            label = str(item.get("label") or "").strip()
            if not entity_id or not label:
                continue
            kind = item.get("kind")
            kind_name = ""
            if isinstance(kind, int) and isinstance(kinds, list) and 0 <= kind < len(kinds):
                kind_name = str(kinds[kind])
            elif isinstance(kind, str):
                kind_name = kind
            first_locus = str(item.get("first") or "").strip()
            hub_value = item.get("hub")
            hub_id: str | None = None
            if isinstance(hub_value, str):
                hub_id = hub_value
            elif (
                isinstance(hub_value, int) and isinstance(hubs, list) and 0 <= hub_value < len(hubs)
            ):
                hub_item = hubs[hub_value]
                if isinstance(hub_item, dict):
                    raw = hub_item.get("id")
                    hub_id = str(raw).strip() if raw else None
                elif isinstance(hub_item, str):
                    hub_id = hub_item
            rank_raw = item.get("rank")
            rank = int(rank_raw) if isinstance(rank_raw, (int, float)) else None
            aliases = _to_aliases(item.get("aka"))
            out.append(
                EntityMatch(
                    id=entity_id,
                    label=label,
                    kind=kind_name,
                    first_locus=first_locus,
                    aliases=aliases,
                    hub=hub_id,
                    rank_hint=rank,
                )
            )
        return out
