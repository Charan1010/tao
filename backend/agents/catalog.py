"""Catalog context for the topic planner (02 §2.1): what Visvarupa can actually answer.

Deterministic: built from the connected, compatibility-checked MCP client plus channel history.
Never sends the graph itself; persisted per revision for reproducibility.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from backend.providers.visvarupa_mcp import VisvarupaClient

CHANNEL_SCOPE = (
    "Indian philosophy only, using the Sacred Texts available in Visvarupa. "
    "Single-topic explainer for a faceless YouTube channel; no debate format; "
    "no Taoism or other non-Indian traditions."
)
MAX_PREVIOUS_TOPICS = 30


def build_catalog(client: VisvarupaClient, previous_topics: list[str]) -> dict[str, Any]:
    catalog = client.capability_catalog()
    return {
        "endpoint": client.endpoint,
        "protocol_version": catalog["protocol_version"],
        "server": {
            "name": client.server_info.get("name"),
            "version": client.server_info.get("version"),
        },
        "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "capabilities": catalog["capabilities"],
        "corpora": catalog["corpora"],
        "channel_scope": CHANNEL_SCOPE,
        "previous_topics": [t[:200] for t in previous_topics[-MAX_PREVIOUS_TOPICS:]],
        "compatibility": {
            "changes": client.compatibility.changes,
            "disabled_tools": client.compatibility.excluded,
        },
    }
