"""Run context index -> planner -> research end-to-end against the LIVE Visvarupa MCP server.

    uv run python scripts/demo_research.py
        Scripted offline model (deterministic, free).

    uv run python scripts/demo_research.py --llm ollama --question "..."
        Local Ollama model (free). Needs OLLAMA_MODEL (or --model) and a running Ollama.

    uv run python scripts/demo_research.py --llm azure|groq|xai \
        --authorize-paid-calls --question "..."
        Billed providers. Hard LLM_MAX_CALLS / LLM_MAX_TOTAL_TOKENS budgets apply.

Writes the snapshot, plan, receipts, evidence, research transcript, run.json and one readable
report.md to
runs/artifacts/<episode>/revisions/0001/ inside the project (git-ignored; --out to change), and
appends one line per run to runs/index.jsonl.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "runs"
sys.path.insert(0, str(ROOT))

from backend.agents.catalog import (  # noqa: E402
    CatalogBuilder,
    build_context_index,
    persist_context_index,
)
from backend.agents.planner import plan_episode  # noqa: E402
from backend.agents.researcher import (  # noqa: E402
    ReceiptLedger,
    ResearchAgent,
    ResearchLimits,
    persist_research,
)
from backend.core.config import LlmProvider, get_settings  # noqa: E402
from backend.providers.azure_llm import (  # noqa: E402
    BudgetedLanguageModel,
    LanguageModel,
    LlmResponse,
    ScriptedLanguageModel,
    Usage,
    scripted_json,
    scripted_tool_call,
)
from backend.providers.llm_factory import build_language_model  # noqa: E402
from backend.providers.visvarupa_mcp import VisvarupaClient  # noqa: E402
from backend.storage.interface import put_json, revision_key  # noqa: E402
from backend.storage.local import LocalArtifactStore  # noqa: E402
from scripts.show_run import write_report  # noqa: E402

DEMO_QUESTION = "How can we act without attachment to the outcome?"
DEMO_PLAN = {
    "topic": DEMO_QUESTION,
    "angle": "Distinguish committed action from attachment to its results",
    "audience": "Curious beginners",
    "target_seconds": 75,
    "research_questions": [
        {"id": "rq01", "objective": "What does the Gita say about action and its fruits?"},
        {"id": "rq02", "objective": "Does non-attachment mean inaction?"},
    ],
}


def _receipts_for(messages: list[dict], tool: str) -> list[str]:
    pattern = re.compile(rf"\[(R\d+) · {tool} ")
    return [
        m.group(1)
        for msg in messages
        if msg.get("role") == "tool" and (m := pattern.match(msg.get("content", "")))
    ]


def scripted_model() -> ScriptedLanguageModel:
    """Deterministic stand-in for CI/demo: a careful researcher on the demo question."""
    return ScriptedLanguageModel(
        [
            scripted_json(DEMO_PLAN),
            scripted_tool_call(
                "call_1",
                "lookup_entities",
                {"query": "nishkama karma", "corpus": "bhagavad-gita", "limit": 5},
            ),
            scripted_tool_call(
                "call_2", "get_entity_network", {"entity_id": "gita:concept/nishkama-karma"}
            ),
            scripted_tool_call("call_3", "get_verse", {"locus": "bg:2.47"}),
            scripted_tool_call("call_4", "get_verse", {"locus": "bg:2.48"}),
            lambda messages, _tools: scripted_json(
                {
                    "question_id": "rq01",
                    "resolved": True,
                    "status": "answered",
                    "supports": [
                        {"receipt_id": rid, "rationale": "Primary verse on action and its fruits."}
                        for rid in _receipts_for(messages, "get_verse")
                    ],
                    "remaining_gaps": [],
                    "next_search_terms": [],
                    "confidence_relevance": 1.0,
                    "confidence_coverage": 0.9,
                    "notes": "Scripted demo model; not an editorial judgement.",
                }
            ),
            LlmResponse(content="Research complete.", finish_reason="stop"),
            lambda messages, _tools: scripted_json(
                {
                    "question_id": "rq02",
                    "resolved": True,
                    "status": "answered",
                    "supports": [
                        {"receipt_id": rid, "rationale": "Primary verse on action and its fruits."}
                        for rid in _receipts_for(messages, "get_verse")
                    ],
                    "remaining_gaps": [],
                    "next_search_terms": [],
                    "confidence_relevance": 1.0,
                    "confidence_coverage": 0.9,
                    "notes": "Scripted demo model; not an editorial judgement.",
                }
            ),
        ]
    )


def make_model(kind: str, model: str | None, authorize_paid: bool) -> LanguageModel:
    settings = get_settings()
    if kind == "scripted":
        return BudgetedLanguageModel(
            scripted_model(),
            max_calls=settings.llm_max_calls,
            max_total_tokens=settings.llm_max_total_tokens,
        )
    if model:
        field = {
            "ollama": "ollama_model",
            "groq": "groq_model",
            "gemini": "gemini_model",
            "xai": "xai_model",
            "azure": "azure_openai_deployment",
        }
        settings = settings.model_copy(update={field[kind]: model})
    return build_language_model(settings, provider=LlmProvider(kind), authorize_paid=authorize_paid)


async def run(
    question: str | None, kind: str, model: str | None, authorize_paid: bool, out_dir: Path
) -> int:
    settings = get_settings()
    llm = make_model(kind, model, authorize_paid)
    store = LocalArtifactStore(out_dir)
    episode_id, revision = str(uuid.uuid4()), 1
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    timings: dict[str, float] = {}
    usage = {"context": Usage(), "planner": Usage()}

    async with VisvarupaClient(settings.visvarupa_mcp_url) as mcp:
        t0 = time.perf_counter()
        builder = CatalogBuilder(mcp)
        index = await build_context_index(
            builder, llm, question=question, previous_topics=[], usage=usage["context"]
        )
        await persist_context_index(store, episode_id, revision, builder, index)
        timings["context_index"] = time.perf_counter() - t0

        t0 = time.perf_counter()
        plan = await plan_episode(
            llm,
            question=question,
            corpus_overview=index.overview,
            target_seconds=75,
            usage=usage["planner"],
        )
        await put_json(
            store, revision_key(episode_id, revision, "research_plan.json"), plan.model_dump()
        )
        timings["planner"] = time.perf_counter() - t0

        t0 = time.perf_counter()
        limits = ResearchLimits(
            max_rounds=settings.max_research_rounds, max_tool_calls=settings.max_research_calls
        )
        ledger = ReceiptLedger(store, episode_id, revision)
        result = await ResearchAgent(llm, mcp, ledger, limits).run(plan, original_question=question)
        keys = await persist_research(store, episode_id, revision, 1, result)
        timings["research"] = time.perf_counter() - t0

    model_name = getattr(getattr(llm, "_inner", llm), "model", "scripted")
    print(f"episode {episode_id}  provider={kind}  model={model_name}")
    print(
        f"context index {index.version}: overview from "
        f"{index.document['provenance']['overview_source']}, "
        f"keyword hints {index.keyword_hints}"
    )
    print(
        f"plan: {plan.topic!r}\n  angle: {plan.angle}"
        f"\n  objectives: {[f'{q.id}: {q.objective}' for q in plan.research_questions]}"
    )
    print(
        f"research: {result.rounds} rounds, {result.tool_calls} MCP calls, "
        f"budget exhausted={result.budget_exhausted}, sufficient={result.sufficient}"
    )
    for r in result.receipts:
        print(
            f"  {r.receipt_id} {r.tool_name}({json.dumps(r.arguments, ensure_ascii=False)})"
            f" error={r.is_tool_error} {r.latency_ms} ms sha256={r.content_sha256[:12]}"
        )
    for e in result.evidence:
        quote = (e.english_translation or e.original_text or "")[:90]
        print(f"  {e.evidence_id} {e.locus} [{e.verification_status}] {e.translator}: {quote}…")
    for rej in result.rejected:
        print(f"  REJECTED {rej['receipt_id']}: {rej['reason'][:120]}")
    print(f"  notes: {result.notes[:300]}")
    total = Usage()
    for part in (usage["context"], usage["planner"], result.usage):
        total.add(part)
    print("timings: " + ", ".join(f"{k} {v:.1f}s" for k, v in timings.items()))
    print(
        f"llm usage: {total.calls} calls, {total.input_tokens} input + "
        f"{total.output_tokens} output tokens"
    )
    run_dir = out_dir / "artifacts" / episode_id / "revisions" / f"{revision:04d}"
    print(f"artifacts: {run_dir}")
    print(f"  {keys['evidence']}")
    await put_json(
        store,
        revision_key(episode_id, revision, "run.json"),
        {
            "question": question,
            "provider": kind,
            "model": model_name,
            "started_at": started_at,
            "timings_s": timings,
            "llm_usage_total": vars(total),
            "sufficient": result.sufficient,
        },
    )
    print(f"report: {await asyncio.to_thread(write_report, run_dir)}")
    entry = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "episode_id": episode_id,
        "question": question,
        "provider": kind,
        "model": model_name,
        "sufficient": result.sufficient,
        "evidence": [e.locus for e in result.evidence],
        "path": run_dir.relative_to(out_dir).as_posix(),
    }
    with (out_dir / "index.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return 0 if result.sufficient else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--question", default=DEMO_QUESTION)
    parser.add_argument(
        "--llm",
        choices=["scripted", "ollama", "azure", "groq", "gemini", "xai"],
        default="scripted",
    )
    parser.add_argument("--model", help="override the provider's model/deployment name")
    parser.add_argument("--authorize-paid-calls", action="store_true")
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"where run outputs go (default: {DEFAULT_OUT.relative_to(ROOT)}/, git-ignored)",
    )
    ns = parser.parse_args()
    if ns.llm in {"azure", "groq", "gemini", "xai"} and not ns.authorize_paid_calls:
        parser.error(f"--llm {ns.llm} makes billed model calls; add --authorize-paid-calls")
    if ns.llm == "scripted" and ns.question != DEMO_QUESTION:
        parser.error("the scripted model only knows the demo question")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    out_dir = ns.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    return asyncio.run(run(ns.question, ns.llm, ns.model, ns.authorize_paid_calls, out_dir))


if __name__ == "__main__":
    sys.exit(main())
