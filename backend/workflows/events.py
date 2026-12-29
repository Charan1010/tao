"""Bounded public telemetry. Evidence receipts and stage manifests remain authoritative."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.core.models import StrictModel
from backend.providers.visvarupa_mcp import ToolCallResult
from backend.workflows.contracts import Stage

EventKind = Literal[
    "stage_started",
    "source_receipt",
    "speech_generated",
    "image_candidate",
    "planner_ready",
    "research_question_started",
    "research_question_completed",
    "model_activity",
    "source_tool_activity",
    "validation_activity",
    "visual_review",
    "visual_candidate_review",
    "visual_asset_selected",
    "visual_asset_preview",
    "music_mix",
]
MAX_EVENTS = 2000
MAX_EVENT_BYTES = 24_000


class WorkflowEvent(StrictModel):
    sequence: int = Field(ge=1, le=MAX_EVENTS)
    episode_id: UUID
    revision: int = Field(ge=1, le=9999)
    run_id: UUID
    stage: Stage
    kind: EventKind
    recorded_at: datetime
    payload: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def bounded(self) -> WorkflowEvent:
        if (
            len(json.dumps(self.payload, ensure_ascii=False, allow_nan=False).encode())
            > MAX_EVENT_BYTES
        ):
            raise ValueError("Public event too large")
        return self


def new_event(
    sequence: int,
    episode_id: UUID,
    revision: int,
    run_id: UUID,
    stage: Stage,
    kind: EventKind,
    payload: dict[str, Any],
) -> WorkflowEvent:
    return WorkflowEvent(
        sequence=sequence,
        episode_id=episode_id,
        revision=revision,
        run_id=run_id,
        stage=stage,
        kind=kind,
        recorded_at=datetime.now(UTC),
        payload=payload,
    )


def _text(value: Any, n: int = 180) -> str | None:
    return value[:n] if isinstance(value, str) and value else None


def _node(data: Any) -> dict | None:
    if not isinstance(data, dict):
        return None
    # Do not truncate source identifiers, which would create different nodes.
    identifier = data.get("id")
    if not isinstance(identifier, str) or not 1 <= len(identifier) <= 250:
        return None
    return {
        "id": identifier,
        "label": _text(data.get("label")) or identifier,
        "kind": _text(data.get("kind"), 50) or "entity",
    }


def source_projection(result: ToolCallResult, receipt_id: str) -> dict:
    """Only explicitly returned graph edges; no LLM prose, arguments, or invented adjacency."""
    data = result.structured
    payload: dict[str, Any] = {
        "receipt_id": receipt_id,
        "tool": result.tool_name,
        "error": result.is_error,
        "latency_ms": result.latency_ms,
        "nodes": [],
        "edges": [],
    }
    if result.is_error or not isinstance(data, dict):
        return payload
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    if result.tool_name == "get_entity_network":
        root = _node(data)
        if root is None:
            return payload
        nodes[root["id"]] = root
        connections = data.get("connections")
        if isinstance(connections, list):
            for connection in connections[:40]:
                if not isinstance(connection, dict):
                    continue
                other = _node(connection.get("other"))
                direction = connection.get("direction")
                predicate = _text(connection.get("predicate"), 80)
                if other is None or direction not in ("incoming", "outgoing") or not predicate:
                    continue
                nodes[other["id"]] = other
                start, end = (other, root) if direction == "incoming" else (root, other)
                edges.append(
                    {
                        "source": start["id"],
                        "target": end["id"],
                        "predicate": predicate,
                        "locus": _text(connection.get("locus"), 100),
                        "directed": True,
                    }
                )
    elif result.tool_name == "get_verse":
        locus = data.get("locus")
        if isinstance(locus, str) and 1 <= len(locus) <= 250:
            nodes[locus] = {
                "id": locus,
                "label": _text(data.get("label")) or locus,
                "kind": "verse",
            }
            payload["locus"] = locus
            english = data.get("english")
            sanskrit = data.get("sanskrit")
            if isinstance(english, dict) and english.get("alignment") == "verse":
                preview = _text(english.get("text"), 600)
                attribution = _text(english.get("translator"))
                licence = _text(english.get("licence"))
                if preview and attribution and licence:
                    payload["verse_preview"] = {
                        "text": preview,
                        "language": "English",
                        "attribution": attribution,
                        "licence": licence,
                    }
            if "verse_preview" not in payload and isinstance(sanskrit, dict):
                preview = _text(sanskrit.get("devanagari"), 600)
                attribution = _text(sanskrit.get("source"))
                licence = _text(sanskrit.get("licence"))
                if preview and attribution and licence:
                    payload["verse_preview"] = {
                        "text": preview,
                        "language": "Sanskrit",
                        "attribution": attribution,
                        "licence": licence,
                    }
            linked = data.get("linked_entities")
            if isinstance(linked, list):
                for entity in linked[:40]:
                    node = _node(entity)
                    if node is None:
                        continue
                    nodes[node["id"]] = node
                    # Source payload does not always specify edge direction.
                    edges.append(
                        {
                            "source": locus,
                            "target": node["id"],
                            "predicate": _text(entity.get("predicate"), 80) or "linked_entity",
                            "locus": locus,
                            "directed": False,
                        }
                    )
    payload["nodes"] = list(nodes.values())
    payload["edges"] = edges
    # Limit worst-case string sizes without truncating identifiers individually.
    while len(json.dumps(payload, ensure_ascii=False).encode()) > MAX_EVENT_BYTES - 128:
        if not edges:
            payload["nodes"] = []
            break
        edges.pop()
        used = {i for e in edges for i in (e["source"], e["target"])}
        payload["nodes"] = [n for n in payload["nodes"] if n["id"] in used]
        payload["truncated"] = True
    return payload
