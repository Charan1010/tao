"""Select immutable episode/revision identities from discovered artifact rows."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

# Compatibility aliases for the original accepted audition artifacts only.
LEGACY_EPISODES = {
    "gita": "2a002002-f531-454a-9e23-5c430c187efa",
    "katha": "32c49301-caa4-4a89-a1fb-1494fb999312",
}


def legacy_episode_alias(episode_id: str) -> str | None:
    return next((alias for alias, eid in LEGACY_EPISODES.items() if eid == episode_id), None)


def canonical_episode_id(value: object) -> str:
    text = str(value)
    try:
        canonical = str(UUID(text))
    except (ValueError, AttributeError) as exc:
        raise ValueError("Invalid episode UUID") from exc
    if canonical != text:
        raise ValueError("Episode UUID must use canonical lowercase form")
    return canonical


def revision_number(value: object) -> int:
    text = str(value)
    if not re.fullmatch(r"[0-9]{1,4}", text) or not 1 <= int(text) <= 9999:
        raise ValueError("Revision must be a number in 1..9999")
    return int(text)


def select_episode_rows(rows: list[dict[str, Any]], selector: str) -> list[dict[str, Any]]:
    """Never route by corpus or title. Explicit UUID alone must be unambiguous."""
    identities: dict[tuple[str, int], dict[str, Any]] = {}
    for row in rows:
        key = (
            canonical_episode_id(row.get("episode_id")),
            revision_number(row.get("revision")),
        )
        if key in identities:
            raise ValueError(f"Duplicate episode/revision: {key[0]}/{key[1]}")
        identities[key] = row
    if not identities:
        raise ValueError("No artifact episodes found")
    if selector == "all":
        return list(identities.values())
    if selector == "both" or selector in LEGACY_EPISODES:
        requested = list(LEGACY_EPISODES) if selector == "both" else [selector]
        missing = [
            alias
            for alias in requested
            if not any(key[0] == LEGACY_EPISODES[alias] for key in identities)
        ]
        if missing:
            raise ValueError(f"Missing legacy episodes: {', '.join(missing)}; use all or UUID")
        selected = []
        for alias in requested:
            candidates = [
                row for key, row in identities.items() if key[0] == LEGACY_EPISODES[alias]
            ]
            if len(candidates) != 1:
                raise ValueError(f"Ambiguous episode {alias}; select UUID/revision")
            selected.append(candidates[0])
        return selected
    episode, separator, revision = selector.partition("/")
    episode = canonical_episode_id(episode)
    number = revision_number(revision) if separator else None
    selected = [
        row
        for (key, rev), row in identities.items()
        if key == episode and (number is None or number == rev)
    ]
    if not selected:
        raise ValueError(f"Requested episode/revision not found: {selector}")
    if len(selected) != 1:
        raise ValueError(f"Ambiguous episode {episode}; select UUID/revision")
    return selected
