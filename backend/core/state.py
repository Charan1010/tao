"""Episode status transition table (04 §5 + 06 B5). Storage layers enforce it on every update."""

from __future__ import annotations

from backend.core.models import EpisodeStatus as S

ALLOWED_TRANSITIONS: dict[S, frozenset[S]] = {
    S.DRAFT_REQUESTED: frozenset({S.STARTING_DRAFT}),
    S.STARTING_DRAFT: frozenset({S.RESEARCHING, S.START_UNKNOWN, S.FAILED}),
    S.RESEARCHING: frozenset({S.SCRIPTING, S.NEEDS_REVIEW, S.FAILED}),
    S.SCRIPTING: frozenset({S.REVIEWING, S.NEEDS_REVIEW, S.FAILED}),
    S.REVIEWING: frozenset(
        {S.RESEARCHING, S.SCRIPTING, S.AWAITING_APPROVAL, S.NEEDS_REVIEW, S.FAILED}
    ),
    S.NEEDS_REVIEW: frozenset({S.DRAFT_REQUESTED}),
    S.AWAITING_APPROVAL: frozenset({S.PRODUCTION_REQUESTED, S.DRAFT_REQUESTED}),
    S.PRODUCTION_REQUESTED: frozenset({S.STARTING_PRODUCTION}),
    S.STARTING_PRODUCTION: frozenset({S.PRODUCING, S.START_UNKNOWN, S.FAILED}),
    S.PRODUCING: frozenset({S.RENDERING, S.FAILED}),
    S.RENDERING: frozenset({S.VERIFYING, S.FAILED}),
    S.VERIFYING: frozenset({S.COMPLETE, S.FAILED}),
    S.START_UNKNOWN: frozenset({S.FAILED, S.RESEARCHING, S.PRODUCING}),
    S.FAILED: frozenset({S.DRAFT_REQUESTED, S.STARTING_DRAFT, S.STARTING_PRODUCTION}),
    S.COMPLETE: frozenset(),
}

TERMINAL_FOR_POLLING: frozenset[S] = frozenset(
    {S.AWAITING_APPROVAL, S.NEEDS_REVIEW, S.COMPLETE, S.FAILED}
)


class InvalidTransition(ValueError):
    pass


def check_transition(current: S, target: S) -> None:
    if target not in ALLOWED_TRANSITIONS[current]:
        raise InvalidTransition(f"Illegal status transition {current} -> {target}")
