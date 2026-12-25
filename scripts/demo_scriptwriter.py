"""Run M3 scriptwriter on curated fixtures or a saved M2 revision and persist draft artifacts."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "runs"
FIXTURE_DIR = ROOT / "docs" / "Tao_M3" / "fixtures"
sys.path.insert(0, str(ROOT))

from backend.agents.scriptwriter import (  # noqa: E402
    ScriptContext,
    Scriptwriter,
    ScriptwriterFailed,
    persist_scriptwriter_result,
    prepare_script_context,
)
from backend.core.config import LlmProvider, get_settings  # noqa: E402
from backend.providers.azure_llm import LanguageModel, ScriptedLanguageModel, scripted_json  # noqa: E402
from backend.providers.llm_factory import build_language_model  # noqa: E402
from backend.storage.interface import put_json, revision_key  # noqa: E402
from backend.storage.local import LocalArtifactStore  # noqa: E402

PAID_PROVIDERS = {"azure", "groq", "gemini", "xai"}


def _fixture_path(name: str) -> Path:
    if name not in {"gita", "katha"}:
        raise ValueError(f"Unknown fixture {name!r}")
    return FIXTURE_DIR / f"{name}_m2_curated.json"


def _scripted_draft(context: ScriptContext) -> dict[str, Any]:
    primary = context.evidence_candidates[0].evidence_id
    secondary = (
        context.evidence_candidates[1].evidence_id
        if len(context.evidence_candidates) > 1
        else primary
    )
    return {
        "schema_version": "1",
        "title": "A grounded reflective pilot",
        "central_question": context.episode.question,
        "through_line": (
            "A listener can act more clearly when a verified passage reshapes "
            "how the tension is seen."
        ),
        "target_seconds": context.episode.target_seconds,
        "language": "en",
        "audience": context.episode.audience,
        "readiness": "draft_for_review",
        "story_beats": [
            {
                "beat_id": "B01",
                "function": "hook",
                "purpose": "Open with a recognisable present-day tension.",
                "narration": (
                    "A difficult choice can look simple in the moment, and "
                    "complicated again when we live with it."
                ),
                "narration_kind": "illustrative_example",
                "support_evidence_ids": [],
                "claims": [],
                "quote_reveal": None,
                "visual_intent": {
                    "family": "human_dilemma",
                    "description": "A desk by a window, notes paused, evening light shifting.",
                    "mood": "contemplative tension",
                    "motif": "window and notebook",
                },
                "audio_intent": {
                    "delivery": "calm and conversational",
                    "pause_after_ms": 250,
                    "pronunciation_notes": [],
                },
                "estimated_seconds": 18,
            },
            {
                "beat_id": "B02",
                "function": "verse_reveal",
                "purpose": "Introduce the first verified passage.",
                "narration": "A core verse reframes where our effort belongs.",
                "narration_kind": "grounded_interpretation",
                "support_evidence_ids": [primary],
                "claims": [
                    {
                        "text": "The passage distinguishes our effort from attachment to outcomes.",
                        "support_evidence_ids": [primary],
                        "kind": "grounded_interpretation",
                    }
                ],
                "quote_reveal": {
                    "evidence_id": primary,
                    "display": "sanskrit_then_english",
                    "spoken_quote": False,
                    "translation_excerpt_spec": "full",
                    "desired_hold_seconds": 10,
                },
                "visual_intent": {
                    "family": "verse_card",
                    "description": "Dark bilingual card with clear attribution and quiet hold.",
                    "mood": "stillness",
                    "motif": "lamp-lit paper texture",
                },
                "audio_intent": {
                    "delivery": "unhurried and attentive",
                    "pause_after_ms": 700,
                    "pronunciation_notes": [],
                },
                "estimated_seconds": 24,
            },
            {
                "beat_id": "B03",
                "function": "nuance",
                "purpose": "Add a complementary passage for depth.",
                "narration": (
                    "A second verse adds nuance, so detachment is not confused "
                    "with passivity or indifference."
                ),
                "narration_kind": "grounded_interpretation",
                "support_evidence_ids": [secondary],
                "claims": [
                    {
                        "text": (
                            "The complementary verse expands how disciplined action is practiced."
                        ),
                        "support_evidence_ids": [secondary],
                        "kind": "grounded_interpretation",
                    }
                ],
                "quote_reveal": {
                    "evidence_id": secondary,
                    "display": "english_only",
                    "spoken_quote": False,
                    "translation_excerpt_spec": "full",
                    "desired_hold_seconds": 9,
                },
                "visual_intent": {
                    "family": "historical_context",
                    "description": (
                        "Manuscript texture dissolving into an ordinary present-day scene."
                    ),
                    "mood": "thoughtful clarity",
                    "motif": "same light, different setting",
                },
                "audio_intent": {
                    "delivery": "measured and precise",
                    "pause_after_ms": 350,
                    "pronunciation_notes": [],
                },
                "estimated_seconds": 26,
            },
            {
                "beat_id": "B04",
                "function": "closing",
                "purpose": "Return to the opening tension with practical perspective.",
                "narration": (
                    "When the pressure returns, we can ask what action is truly "
                    "ours now, and release what is not."
                ),
                "narration_kind": "connective_tissue",
                "support_evidence_ids": [],
                "claims": [],
                "quote_reveal": None,
                "visual_intent": {
                    "family": "quiet_reflection",
                    "description": "A calm outdoor path with restrained movement and no spectacle.",
                    "mood": "settled reflection",
                    "motif": "the path from the opening, now clearer",
                },
                "audio_intent": {
                    "delivery": "gentle close",
                    "pause_after_ms": 500,
                    "pronunciation_notes": [],
                },
                "estimated_seconds": 18,
            },
        ],
        "open_gaps": list(context.coverage.essential_missing_claims),
        "editorial_notes": (
            "Scripted offline draft for deterministic tests; live mode must generate with provider."
        ),
    }


def _scripted_model_for(context: ScriptContext) -> ScriptedLanguageModel:
    return ScriptedLanguageModel([scripted_json(_scripted_draft(context))])


def _configure_model(kind: str, model: str | None, authorize_paid_calls: bool) -> LanguageModel:
    if kind in PAID_PROVIDERS and not authorize_paid_calls:
        raise SystemExit(
            f"{kind} is a paid provider; pass --authorize-paid-calls to run billed requests."
        )
    settings = get_settings()
    if model:
        field = {
            "ollama": "ollama_model",
            "groq": "groq_model",
            "gemini": "gemini_model",
            "xai": "xai_model",
            "azure": "azure_openai_deployment",
        }
        settings = settings.model_copy(update={field[kind]: model})
    return build_language_model(
        settings, provider=LlmProvider(kind), authorize_paid=authorize_paid_calls
    )


def _load_revision_input(revision_dir: Path, evidence_rel: str, index_rel: str) -> dict[str, Any]:
    evidence_path = revision_dir / evidence_rel
    payload = json.loads(evidence_path.read_text(encoding="utf-8"))
    index_path = revision_dir / index_rel
    index_doc = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else None
    receipt_blobs: dict[str, bytes] = {}
    if index_doc and isinstance(index_doc.get("receipts"), list):
        for row in index_doc["receipts"]:
            if not isinstance(row, dict):
                continue
            rid = str(row.get("receipt_id") or "")
            if not rid:
                continue
            blob_path = revision_dir / "receipts" / f"{rid}.json"
            if blob_path.exists():
                receipt_blobs[rid] = blob_path.read_bytes()
    return {"evidence": payload, "index": index_doc, "blobs": receipt_blobs}


async def _persist_failure(
    store: LocalArtifactStore,
    episode_id: str,
    revision: int,
    attempt: int,
    context: ScriptContext,
    exc: ScriptwriterFailed,
    *,
    run_metadata: dict[str, Any],
) -> dict[str, str]:
    prefix = ("attempts", f"script-{attempt:02d}")
    context_key = revision_key(episode_id, revision, *prefix, "script_context.json")
    failure_key = revision_key(episode_id, revision, *prefix, "script_failure.json")
    attempts_key = revision_key(episode_id, revision, *prefix, "script_attempts.json")
    await put_json(store, context_key, context.model_dump(mode="json"))
    await put_json(
        store,
        failure_key,
        {
            "error": str(exc),
            "llm_usage": vars(exc.usage),
            "run_metadata": run_metadata,
        },
    )
    await put_json(store, attempts_key, {"attempts": exc.attempt_records})
    return {
        "script_context": context_key,
        "script_failure": failure_key,
        "script_attempts": attempts_key,
    }


async def _next_revision(store: LocalArtifactStore, episode_id: str) -> int:
    for revision in range(1, 10_000):
        key = revision_key(episode_id, revision, "attempts", "script-01", "script_context.json")
        if not await store.exists(key):
            return revision
    raise SystemExit(f"No free revision slot available for episode {episode_id}")


async def run_one(
    *,
    fixture_name: str | None,
    evidence_payload: dict[str, Any],
    receipts_index: dict[str, Any] | None,
    receipt_blobs: dict[str, bytes],
    llm_kind: str,
    llm: LanguageModel | None,
    out_dir: Path,
    target_seconds: int,
    run_mode: str,
) -> int:
    context = prepare_script_context(
        evidence_payload,
        receipts_index=receipts_index,
        receipt_blobs=receipt_blobs,
        target_seconds_override=target_seconds,
    )
    model = llm
    if llm_kind == "scripted":
        model = _scripted_model_for(context)
    assert model is not None
    writer = Scriptwriter(model)
    started = time.perf_counter()
    store = LocalArtifactStore(out_dir)
    episode_id = evidence_payload.get("episode_id") or str(uuid.uuid4())
    revision = await _next_revision(store, episode_id)
    run_metadata = {
        "mode": run_mode,
        "provider": llm_kind,
        "fixture": fixture_name,
        "target_seconds": target_seconds,
    }
    try:
        result = await writer.write(context)
        elapsed = time.perf_counter() - started
        keys = await persist_scriptwriter_result(
            store,
            episode_id,
            revision,
            1,
            result,
            run_metadata={**run_metadata, "elapsed_seconds": elapsed},
        )
        print(
            f"PASS fixture={fixture_name or 'archive'} mode={run_mode} provider={llm_kind} "
            f"episode={episode_id} attempts={result.attempts} calls={result.usage.calls}"
        )
        print(f"artifacts: {out_dir / 'artifacts' / episode_id / 'revisions' / f'{revision:04d}'}")
        print(f"keys: {keys}")
        return 0
    except ScriptwriterFailed as exc:
        elapsed = time.perf_counter() - started
        keys = await _persist_failure(
            store,
            episode_id,
            revision,
            1,
            context,
            exc,
            run_metadata={**run_metadata, "elapsed_seconds": elapsed},
        )
        print(
            f"FAIL fixture={fixture_name or 'archive'} mode={run_mode} provider={llm_kind} "
            f"episode={episode_id} error={exc}"
        )
        print(f"failure artifacts: {keys}")
        return 1


async def run(args: argparse.Namespace) -> int:
    out_dir = args.out.resolve()
    llm: LanguageModel | None = None
    run_mode = "offline-scripted" if args.llm == "scripted" else "live-provider"
    if args.llm != "scripted":
        llm = _configure_model(args.llm, args.model, args.authorize_paid_calls)

    workloads: list[tuple[str | None, dict[str, Any], dict[str, Any] | None, dict[str, bytes]]] = []
    if args.research_revision:
        loaded = _load_revision_input(
            args.research_revision.resolve(),
            args.evidence_key,
            args.receipts_index_key,
        )
        workloads.append((None, loaded["evidence"], loaded["index"], loaded["blobs"]))
    else:
        fixtures = ["gita", "katha"] if args.fixture == "both" else [args.fixture]
        for name in fixtures:
            payload = json.loads(_fixture_path(name).read_text(encoding="utf-8"))
            workloads.append((name, payload, None, {}))

    code = 0
    for fixture_name, evidence_payload, index_doc, blobs in workloads:
        rc = await run_one(
            fixture_name=fixture_name,
            evidence_payload=evidence_payload,
            receipts_index=index_doc,
            receipt_blobs=blobs,
            llm_kind=args.llm,
            llm=llm,
            out_dir=out_dir,
            target_seconds=args.target_seconds,
            run_mode=run_mode,
        )
        code = code or rc
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", choices=["both", "gita", "katha"], default="both")
    parser.add_argument(
        "--llm",
        choices=["scripted", "azure", "ollama", "groq", "gemini", "xai"],
        default="scripted",
    )
    parser.add_argument("--model", default=None, help="provider model/deployment override")
    parser.add_argument("--target-seconds", type=int, default=90)
    parser.add_argument("--authorize-paid-calls", action="store_true")
    parser.add_argument(
        "--research-revision",
        type=Path,
        default=None,
        help="optional saved revision directory to read actual evidence/receipts from",
    )
    parser.add_argument(
        "--evidence-key",
        default="attempts/research-01/evidence.json",
        help="path inside --research-revision for evidence JSON",
    )
    parser.add_argument(
        "--receipts-index-key",
        default="attempts/research-01/mcp_receipts_index.json",
        help="path inside --research-revision for receipt index JSON",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"where run outputs go (default: {DEFAULT_OUT.relative_to(ROOT)}/, git-ignored)",
    )
    ns = parser.parse_args()
    if ns.target_seconds < 15 or ns.target_seconds > 600:
        raise SystemExit("--target-seconds must be within 15..600")
    return asyncio.run(run(ns))


if __name__ == "__main__":
    raise SystemExit(main())
