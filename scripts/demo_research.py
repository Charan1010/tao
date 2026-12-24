"""Run planner + research agent end-to-end and write receipts/evidence to local storage.

uv run python scripts/demo_research.py
    Scripted (offline) model + LIVE free read-only Visvarupa MCP. No paid calls.

uv run python scripts/demo_research.py --llm azure --authorize-paid-calls --question "..."
    Real Azure OpenAI deployment (billed). Requires STUDIO_MODE=live and AZURE_OPENAI_* settings.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.agents.catalog import build_catalog  # noqa: E402
from backend.agents.planner import plan_episode  # noqa: E402
from backend.agents.researcher import (  # noqa: E402
    ReceiptLedger,
    ResearchAgent,
    ResearchLimits,
    persist_research,
)
from backend.core.config import StudioMode, get_settings  # noqa: E402
from backend.providers.azure_llm import (  # noqa: E402
    AzureOpenAIChat,
    LanguageModel,
    LlmResponse,
    ScriptedLanguageModel,
    scripted_json,
    scripted_tool_call,
)
from backend.providers.visvarupa_mcp import VisvarupaClient  # noqa: E402
from backend.storage.interface import put_json, revision_key  # noqa: E402
from backend.storage.local import LocalArtifactStore  # noqa: E402

DEMO_QUESTION = "How can we act without attachment to the outcome?"
DEMO_PLAN = {
    "topic": DEMO_QUESTION,
    "angle": "Distinguish committed action from attachment to its results",
    "tradition": "Bhagavad Gita",
    "audience": "Curious beginners",
    "research_questions": [
        "What does the Gita say about action and its fruits?",
        "Does non-attachment mean inaction?",
    ],
    "candidate_search_terms": ["karma", "nishkama karma"],
    "preferred_corpora": ["bhagavad-gita"],
    "target_seconds": 75,
}


def _receipt_for(messages: list[dict], tool: str) -> list[str]:
    ids = []
    for m in messages:
        if m.get("role") == "tool":
            match = re.match(rf"\[(R\d+) · {tool} ", m.get("content", ""))
            if match:
                ids.append(match.group(1))
    return ids


def scripted_model() -> ScriptedLanguageModel:
    """Offline stand-in that behaves like a careful researcher on the demo question."""
    return ScriptedLanguageModel(
        [
            scripted_json(DEMO_PLAN),
            scripted_tool_call(
                "call_1", "search_canon", {"query": "karma", "text": "bhagavad-gita", "limit": 5}
            ),
            scripted_tool_call(
                "call_2", "get_entity_network", {"entity_id": "gita:concept/nishkama-karma"}
            ),
            scripted_tool_call("call_3", "get_verse", {"locus": "bg:2.47"}),
            scripted_tool_call("call_4", "get_verse", {"locus": "bg:2.48"}),
            LlmResponse(content="Research complete.", finish_reason="stop"),
            lambda messages, _tools: scripted_json(
                {
                    "sufficient": True,
                    "selections": [
                        {"receipt_id": rid, "why": "Primary verse on action and its fruits."}
                        for rid in _receipt_for(messages, "get_verse")
                    ],
                    "notes": "Scripted demo model; not an editorial judgement.",
                }
            ),
        ]
    )


def azure_model() -> LanguageModel:
    settings = get_settings()
    missing = settings.missing_settings_for("draft")
    if settings.studio_mode is not StudioMode.LIVE or missing or not settings.azure_openai_api_key:
        raise SystemExit(
            "Azure model needs STUDIO_MODE=live, AZURE_OPENAI_BASE_URL, AZURE_OPENAI_DEPLOYMENT "
            f"and AZURE_OPENAI_API_KEY (missing: {missing or ['AZURE_OPENAI_API_KEY']})."
        )
    return AzureOpenAIChat(
        base_url=settings.azure_openai_base_url or "",
        deployment=settings.azure_openai_deployment,
        api_key=settings.azure_openai_api_key.get_secret_value(),
    )


async def run(question: str | None, llm_kind: str) -> int:
    settings = get_settings()
    llm = scripted_model() if llm_kind == "scripted" else azure_model()
    store = LocalArtifactStore(settings.studio_data_dir)
    episode_id, revision = str(uuid.uuid4()), 1

    async with VisvarupaClient(settings.visvarupa_mcp_url) as mcp:
        catalog = build_catalog(mcp, previous_topics=[])
        await put_json(store, revision_key(episode_id, revision, "catalog_snapshot.json"), catalog)
        await put_json(
            store, revision_key(episode_id, revision, "tool_schemas.json"),
            mcp.function_definitions(),
        )  # fmt: skip
        plan = await plan_episode(llm, question=question, catalog=catalog, target_seconds=75)
        await put_json(
            store, revision_key(episode_id, revision, "research_plan.json"), plan.model_dump()
        )
        limits = ResearchLimits(
            max_rounds=settings.max_research_rounds, max_tool_calls=settings.max_research_calls
        )
        ledger = ReceiptLedger(store, episode_id, revision)
        result = await ResearchAgent(llm, mcp, ledger, limits).run(plan)
        keys = await persist_research(store, episode_id, revision, 1, result)

    print(f"episode {episode_id} (model: {llm_kind})")
    print(f"plan: {plan.topic!r} -> corpora {plan.preferred_corpora}")
    print(
        f"research: {result.rounds} rounds, {result.tool_calls} MCP calls, "
        f"budget exhausted={result.budget_exhausted}, sufficient={result.sufficient}"
    )
    for r in result.receipts:
        print(
            f"  {r.receipt_id} {r.tool_name}({json.dumps(r.arguments, ensure_ascii=False)})"
            f" error={r.is_tool_error} sha256={r.content_sha256[:12]}"
        )
    for e in result.evidence:
        quote = (e.english_translation or e.original_text or "")[:70]
        print(f"  {e.evidence_id} {e.locus} [{e.verification_status}] {e.translator}: {quote}…")
    for rej in result.rejected:
        print(f"  REJECTED {rej['receipt_id']}: {rej['reason']}")
    print(f"artifacts: {settings.studio_data_dir / 'artifacts' / episode_id}")
    print(f"  {keys['evidence']}")
    return 0 if result.sufficient else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--question", default=DEMO_QUESTION)
    parser.add_argument("--llm", choices=["scripted", "azure"], default="scripted")
    parser.add_argument("--authorize-paid-calls", action="store_true")
    ns = parser.parse_args()
    if ns.llm == "azure" and not ns.authorize_paid_calls:
        parser.error("--llm azure makes billed model calls; add --authorize-paid-calls")
    if ns.llm == "scripted" and ns.question != DEMO_QUESTION:
        parser.error("the scripted model only knows the demo question; use --llm azure")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    return asyncio.run(run(ns.question, ns.llm))


if __name__ == "__main__":
    sys.exit(main())
