"""Run M3 scriptwriter on curated fixtures and persist draft artifacts under runs/."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "runs"
FIXTURE_DIR = ROOT / "docs" / "Tao_M3" / "fixtures"
sys.path.insert(0, str(ROOT))

from backend.agents.scriptwriter import (  # noqa: E402
    ScriptContext,
    Scriptwriter,
    persist_scriptwriter_result,
    prepare_script_context,
)
from backend.providers.azure_llm import (  # noqa: E402
    ScriptedLanguageModel,
    scripted_json,
)
from backend.storage.interface import put_json, revision_key  # noqa: E402
from backend.storage.local import LocalArtifactStore  # noqa: E402


def _fixture_path(name: str) -> Path:
    if name not in {"gita", "katha"}:
        raise ValueError(f"Unknown fixture {name!r}")
    return FIXTURE_DIR / f"{name}_m2_curated.json"


def _scripted_draft(context: ScriptContext) -> dict:
    target = context.episode.target_seconds
    if context.episode.topic.lower().startswith("how can we act without attachment"):
        return {
            "schema_version": "1",
            "title": "What part of action truly belongs to us?",
            "central_question": context.episode.question,
            "through_line": (
                "The Gita asks us to give ourselves fully to the work while loosening our grip "
                "on outcomes we cannot fully control."
            ),
            "target_seconds": target,
            "language": "en",
            "audience": context.episode.audience,
            "readiness": "draft_for_review",
            "story_beats": [
                {
                    "beat_id": "B01",
                    "function": "hook",
                    "purpose": "Open with a familiar anxiety after sincere effort.",
                    "narration": (
                        "You finish something important and then keep checking for the result, "
                        "as if worry itself could change what happens next."
                    ),
                    "narration_kind": "illustrative_example",
                    "support_evidence_ids": [],
                    "claims": [],
                    "quote_reveal": None,
                    "visual_intent": {
                        "family": "human_dilemma",
                        "description": "A desk at dusk, notebook closed, phone face down.",
                        "mood": "contemplative tension",
                        "motif": "window light and still hands",
                    },
                    "audio_intent": {
                        "delivery": "quiet and conversational",
                        "pause_after_ms": 250,
                        "pronunciation_notes": [],
                    },
                    "estimated_seconds": 10,
                },
                {
                    "beat_id": "B02",
                    "function": "verse_reveal",
                    "purpose": "Introduce the core distinction between action and fruits.",
                    "narration": (
                        "The Bhagavad Gita makes a precise distinction: your responsibility is "
                        "to action, not ownership of the fruit."
                    ),
                    "narration_kind": "grounded_interpretation",
                    "support_evidence_ids": ["E01"],
                    "claims": [
                        {
                            "text": (
                                "The verse separates disciplined action from attachment "
                                "to outcomes."
                            ),
                            "support_evidence_ids": ["E01"],
                            "kind": "grounded_interpretation",
                        }
                    ],
                    "quote_reveal": {
                        "evidence_id": "E01",
                        "display": "sanskrit_then_english",
                        "spoken_quote": False,
                        "translation_excerpt_spec": "full",
                        "desired_hold_seconds": 10,
                    },
                    "visual_intent": {
                        "family": "verse_card",
                        "description": (
                            "Dark quote card with Sanskrit then English and attribution."
                        ),
                        "mood": "stillness",
                        "motif": "warm paper texture",
                    },
                    "audio_intent": {
                        "delivery": "unhurried and attentive",
                        "pause_after_ms": 700,
                        "pronunciation_notes": ["Bhagavad Gita", "Krishna"],
                    },
                    "estimated_seconds": 15,
                },
                {
                    "beat_id": "B03",
                    "function": "example",
                    "purpose": "Apply the teaching without reducing it to passivity.",
                    "narration": (
                        "This is not a call to care less. It is a call to place your energy where "
                        "it can actually act: preparation, integrity, and steadiness."
                    ),
                    "narration_kind": "grounded_interpretation",
                    "support_evidence_ids": ["E03", "E04"],
                    "claims": [
                        {
                            "text": "Detachment is framed as disciplined action, not inaction.",
                            "support_evidence_ids": ["E03", "E04"],
                            "kind": "grounded_interpretation",
                        }
                    ],
                    "quote_reveal": None,
                    "visual_intent": {
                        "family": "modern_application",
                        "description": (
                            "A person revising notes, breathing, then returning to work."
                        ),
                        "mood": "grounded resolve",
                        "motif": "same notebook now open",
                    },
                    "audio_intent": {
                        "delivery": "steady and clarifying",
                        "pause_after_ms": 350,
                        "pronunciation_notes": [],
                    },
                    "estimated_seconds": 16,
                },
                {
                    "beat_id": "B04",
                    "function": "closing",
                    "purpose": "Return to the opening tension with a practical reframing.",
                    "narration": (
                        "When the result is still uncertain, ask one quieter question: what action "
                        "is still mine to do, right now?"
                    ),
                    "narration_kind": "connective_tissue",
                    "support_evidence_ids": ["E01"],
                    "claims": [],
                    "quote_reveal": None,
                    "visual_intent": {
                        "family": "quiet_reflection",
                        "description": "Riverbank at dusk, subtle movement in water, no spectacle.",
                        "mood": "calm clarity",
                        "motif": "soft reflected light",
                    },
                    "audio_intent": {
                        "delivery": "gentle close",
                        "pause_after_ms": 500,
                        "pronunciation_notes": [],
                    },
                    "estimated_seconds": 15,
                },
            ],
            "open_gaps": list(context.coverage.essential_missing_claims),
            "editorial_notes": (
                "Scoped to a short pilot: core detachment principle is grounded; full practical "
                "equanimity program remains an explicit open gap."
            ),
        }
    return {
        "schema_version": "1",
        "title": "The good and the pleasant are not always the same",
        "central_question": context.episode.question,
        "through_line": (
            "Katha Upanishad frames ethical clarity as discernment: seeing where each choice "
            "leads before we call it freedom."
        ),
        "target_seconds": target,
        "language": "en",
        "audience": context.episode.audience,
        "readiness": "draft_for_review",
        "story_beats": [
            {
                "beat_id": "B01",
                "function": "hook",
                "purpose": "Open with a familiar conflict between comfort and consequence.",
                "narration": (
                    "Sometimes the easiest choice feels right only because it is immediate, "
                    "not because it is good."
                ),
                "narration_kind": "illustrative_example",
                "support_evidence_ids": [],
                "claims": [],
                "quote_reveal": None,
                "visual_intent": {
                    "family": "human_dilemma",
                    "description": "Two paths at twilight, one lit and crowded, one quiet.",
                    "mood": "quiet tension",
                    "motif": "pathway contrast",
                },
                "audio_intent": {
                    "delivery": "reflective opening",
                    "pause_after_ms": 250,
                    "pronunciation_notes": [],
                },
                "estimated_seconds": 10,
            },
            {
                "beat_id": "B02",
                "function": "verse_reveal",
                "purpose": "Introduce śreyas and preyas as distinct directions.",
                "narration": (
                    "The Katha Upanishad names this difference directly: śreyas, the good, and "
                    "preyas, the merely pleasant."
                ),
                "narration_kind": "grounded_interpretation",
                "support_evidence_ids": ["E01"],
                "claims": [
                    {
                        "text": (
                            "The text distinguishes the good from the pleasant as different paths."
                        ),
                        "support_evidence_ids": ["E01"],
                        "kind": "grounded_interpretation",
                    }
                ],
                "quote_reveal": {
                    "evidence_id": "E01",
                    "display": "sanskrit_then_english",
                    "spoken_quote": False,
                    "translation_excerpt_spec": "full",
                    "desired_hold_seconds": 10,
                },
                "visual_intent": {
                    "family": "verse_card",
                    "description": (
                        "Dark bilingual quote card with source and translator attribution."
                    ),
                    "mood": "stillness",
                    "motif": "lamp-lit manuscript texture",
                },
                "audio_intent": {
                    "delivery": "clear and careful",
                    "pause_after_ms": 700,
                    "pronunciation_notes": ["Katha Upanishad", "śreyas", "preyas"],
                },
                "estimated_seconds": 15,
            },
            {
                "beat_id": "B03",
                "function": "nuance",
                "purpose": "Deepen the distinction as discernment, not moral panic.",
                "narration": (
                    "The next verse sharpens the point: wisdom is not rejecting all pleasure; it "
                    "is recognizing consequences and choosing with foresight."
                ),
                "narration_kind": "grounded_interpretation",
                "support_evidence_ids": ["E02"],
                "claims": [
                    {
                        "text": "The wise distinguish the two and choose deliberately.",
                        "support_evidence_ids": ["E02"],
                        "kind": "grounded_interpretation",
                    }
                ],
                "quote_reveal": {
                    "evidence_id": "E02",
                    "display": "english_only",
                    "spoken_quote": False,
                    "translation_excerpt_spec": "full",
                    "desired_hold_seconds": 9,
                },
                "visual_intent": {
                    "family": "historical_context",
                    "description": (
                        "Palm-leaf manuscript detail transitioning to a modern doorstep."
                    ),
                    "mood": "thoughtful clarity",
                    "motif": "continuity across eras",
                },
                "audio_intent": {
                    "delivery": "measured and precise",
                    "pause_after_ms": 400,
                    "pronunciation_notes": ["śreyas", "preyas"],
                },
                "estimated_seconds": 18,
            },
            {
                "beat_id": "B04",
                "function": "closing",
                "purpose": "Return to practical life with a reflective question.",
                "narration": (
                    "The next time comfort and clarity diverge, pause and ask: which one carries "
                    "me where I actually want to go?"
                ),
                "narration_kind": "connective_tissue",
                "support_evidence_ids": ["E01", "E02"],
                "claims": [],
                "quote_reveal": None,
                "visual_intent": {
                    "family": "quiet_reflection",
                    "description": "A calm path at dusk, soft wind in trees, no dramatic motion.",
                    "mood": "settled reflection",
                    "motif": "pathway contrast resolved",
                },
                "audio_intent": {
                    "delivery": "gentle close",
                    "pause_after_ms": 500,
                    "pronunciation_notes": [],
                },
                "estimated_seconds": 16,
            },
        ],
        "open_gaps": [],
        "editorial_notes": (
            "Uses the two central verses for a concise pilot; supplementary narrative verses "
            "remain contextual leads for a longer cut."
        ),
    }


def _scripted_model_for(context: ScriptContext) -> ScriptedLanguageModel:
    return ScriptedLanguageModel([scripted_json(_scripted_draft(context))])


async def run_fixture(fixture_name: str, out_dir: Path) -> int:
    payload = json.loads(_fixture_path(fixture_name).read_text(encoding="utf-8"))
    context = prepare_script_context(payload)
    llm = _scripted_model_for(context)
    writer = Scriptwriter(llm)
    started = time.perf_counter()
    result = await writer.write(context)
    elapsed = time.perf_counter() - started

    store = LocalArtifactStore(out_dir)
    episode_id = payload.get("episode_id") or str(uuid.uuid4())
    revision = 1
    keys = await persist_scriptwriter_result(store, episode_id, revision, 1, result)
    run_key = revision_key(episode_id, revision, "attempts", "script-01", "script_run.json")
    await put_json(
        store,
        run_key,
        {
            "fixture": fixture_name,
            "elapsed_seconds": elapsed,
            "attempts": result.attempts,
            "llm_usage": vars(result.usage),
            "keys": keys,
        },
    )

    print(f"fixture={fixture_name} episode={episode_id}")
    print(f"title: {result.draft.title}")
    print(f"beats: {len(result.draft.story_beats)}")
    print(f"open_gaps: {result.draft.open_gaps}")
    print("first beat:")
    print(result.draft.story_beats[0].narration)
    print(f"artifacts root: {out_dir / 'artifacts' / episode_id / 'revisions' / '0001'}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", choices=["gita", "katha"], required=True)
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"where run outputs go (default: {DEFAULT_OUT.relative_to(ROOT)}/, git-ignored)",
    )
    ns = parser.parse_args()
    return asyncio.run(run_fixture(ns.fixture, ns.out.resolve()))


if __name__ == "__main__":
    raise SystemExit(main())
