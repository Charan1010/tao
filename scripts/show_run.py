"""Render a saved research run as one readable Markdown report (report.md in the run folder).

    uv run python scripts/show_run.py                 # every run under runs/artifacts
    uv run python scripts/show_run.py <episode-id>    # one run (prefix is enough)

Reads only the saved artifacts: run.json, catalog_snapshot.json, research_plan.json,
receipts/*.json and attempts/research-NN/{mcp_receipts_index,evidence,transcript}.json.
Runs saved before transcript.json/run.json existed are rendered from what is available.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "runs"
RESULT_PREVIEW = 600


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _fence(text: str, lang: str = "") -> str:
    return f"```{lang}\n{text.rstrip()}\n```"


def _cut(text: str | None, limit: int = RESULT_PREVIEW) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + f" … [+{len(text) - limit} chars]"


def _index_entries(out_dir: Path) -> dict[str, dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    index = out_dir / "index.jsonl"
    if index.is_file():
        for line in index.read_text(encoding="utf-8-sig").splitlines():
            if line.strip():
                row = json.loads(line)
                entries[row["episode_id"]] = row
    return entries


def summarize_result(tool: str, raw: dict[str, Any] | None) -> list[str]:
    """Human summary of one raw MCP response."""
    if raw is None:
        return ["_(receipt file missing)_"]
    result = raw.get("result") or {}
    structured = result.get("structuredContent") or {}
    if result.get("isError"):
        hints = structured.get("hints") or []
        lines = [f"**Tool error:** {structured.get('error') or _cut(_text(result))}"]
        if hints:
            lines.append(f"Hints: {json.dumps(hints, ensure_ascii=False)}")
        return lines
    if tool == "search_canon" and "results" in structured:
        hits = structured["results"]
        lines = [f"{structured.get('count', len(hits))} result(s):"]
        for hit in hits:
            span = hit.get("first_locus") or (
                f"{hit.get('from')}–{hit.get('to')}" if hit.get("from") else hit.get("locus")
            )
            where = f" · `{span}`" if span else ""
            lines.append(
                f"- {hit.get('label')} — {hit.get('kind') or hit.get('type')}"
                f"{' · ' + hit['text'] if hit.get('text') else ''}{where} · id `{hit.get('id')}`"
            )
        return lines
    if tool == "get_verse" and "locus" in structured:
        lines = [f"Locus `{structured['locus']}` — {structured.get('label', '')}"]
        chapter = structured.get("chapter") or {}
        if chapter:
            lines.append(f"Chapter: {chapter.get('book', '')} · {chapter.get('name', '')}")
        sanskrit = structured.get("sanskrit") or {}
        english = structured.get("english") or {}
        if sanskrit:
            lines.append(f"Sanskrit: {sanskrit.get('devanagari') or ''}")
            if sanskrit.get("iast"):
                lines.append(f"IAST: {sanskrit['iast']}")
        elif structured.get("sanskrit_note"):
            lines.append(f"Sanskrit: _{structured['sanskrit_note']}_")
        if english:
            lines.append(
                f"English ({english.get('translator', '?')}, {english.get('licence', '?')}, "
                f"alignment={english.get('alignment', '?')}): {english.get('text', '')}"
            )
        else:
            lines.append("English: _none for this verse_")
        return lines
    return [_cut(_text(result) or json.dumps(structured, ensure_ascii=False))]


def _text(result: dict[str, Any]) -> str:
    return "\n".join(
        c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"
    )


def _attempts(rev: Path) -> list[Path]:
    return sorted(p for p in (rev / "attempts").glob("research-*") if p.is_dir())


def render(rev: Path, entry: dict[str, Any] | None = None) -> str:
    entry = entry or {}
    run = _load(rev / "run.json") or {}
    snapshot = _load(rev / "catalog_snapshot.json") or {}
    plan = _load(rev / "research_plan.json")
    episode = rev.parent.parent.name
    question = run.get("question") or entry.get("question")
    started = run.get("started_at") or snapshot.get("built_at") or entry.get("at", "?")
    out: list[str] = [f"# Research run `{episode}`", ""]

    out += [
        "| | |",
        "|---|---|",
        f"| Question | {question or '_not recorded (run saved before questions were stored)_'} |",
        f"| Provider / model | {run.get('provider') or entry.get('provider', '?')} / "
        f"{run.get('model') or entry.get('model', '?')} |",
        f"| Started | {started} |",
    ]
    if run.get("timings_s"):
        timings = ", ".join(f"{k} {v:.1f}s" for k, v in run["timings_s"].items())
        out.append(f"| Timings | {timings} |")
    if run.get("llm_usage_total"):
        u = run["llm_usage_total"]
        out.append(
            f"| LLM usage (all steps) | {u['calls']} calls, {u['input_tokens']} in + "
            f"{u['output_tokens']} out tokens |"
        )
    if entry.get("note"):
        out.append(f"| Note | {entry['note']} |")
    out.append("")

    # 1. Context index
    out += ["## 1. Planner context (catalogue index)", ""]
    if not snapshot:
        out += ["_No catalog snapshot saved._", ""]
    else:
        prov = snapshot.get("provenance", {})
        out.append(
            f"Index `{snapshot.get('index_version')}` built {snapshot.get('built_at')} from "
            f"`{prov.get('overview_source')}` (registry {prov.get('registry_version')}); "
            f"limits {json.dumps(snapshot.get('context_limits', {}))}."
        )
        out += ["", "**Corpora the planner was shown:**", ""]
        out += ["| Selector | Title | Tradition | Verses | Coverage |", "|---|---|---|---|---|"]
        for c in snapshot.get("overview", {}).get("corpora", []):
            out.append(
                f"| `{c.get('search_selector')}` | {c.get('title')} | {c.get('tradition', '')} | "
                f"{c.get('verses', '?')} | {c.get('coverage')} |"
            )
        out += [
            "",
            "**Keyword hints (Python, reviewed aliases/themes):**",
            "",
            f"- {snapshot.get('keyword_hints', [])}",
        ]
        if snapshot.get("warnings"):
            out += ["", f"Warnings: {snapshot['warnings']}"]
        out.append("")

    # 2. Plan
    out += ["## 2. Research plan (planner output)", ""]
    if plan is None:
        out += ["_No plan saved (run stopped before planning finished)._", ""]
    else:
        out += [
            f"- **Topic:** {plan.get('topic')}",
            f"- **Angle:** {plan.get('angle')}",
            f"- **Audience:** {plan.get('audience')} · target {plan.get('target_seconds')} s",
            "- **Research objectives:**",
            *[
                f"  {q.get('id', f'rq{i:02d}')}: {q.get('objective', q)}"
                for i, q in enumerate(plan.get("research_questions", []), 1)
            ],
            "",
        ]

    # 3. Research
    attempts = _attempts(rev)
    if not attempts:
        out += ["## 3. Research", "", "_No research attempt saved._", ""]
    for attempt in attempts:
        out += _render_attempt(rev, attempt)
    return "\n".join(out).rstrip() + "\n"


def _render_attempt(rev: Path, attempt: Path) -> list[str]:
    index = _load(attempt / "mcp_receipts_index.json") or {"receipts": []}
    evidence = _load(attempt / "evidence.json") or {}
    transcript = _load(attempt / "transcript.json")
    receipts = {r["receipt_id"]: r for r in index["receipts"]}
    out = [f"## 3. Research ({attempt.name})", ""]

    out += ["### Tool calls, in order", ""]
    if transcript:
        out += _render_transcript(rev, transcript, receipts)
    else:
        out += [
            "_No transcript saved for this run (added later); showing executed MCP calls only. "
            "Refused calls and the model's free-text turns were not recorded._",
            "",
        ]
        for rid, r in receipts.items():
            out += _render_receipt(rev, rid, r)

    budget = evidence.get("budget", {})
    usage = evidence.get("llm_usage", {})
    out += [
        "### Outcome",
        "",
        f"- **Sufficient: {evidence.get('sufficient')}**",
        f"- Budget: {budget.get('rounds')} rounds, {budget.get('tool_calls')} MCP calls, "
        f"exhausted={budget.get('exhausted')}",
        f"- Research LLM usage: {usage.get('calls')} calls, {usage.get('input_tokens')} in + "
        f"{usage.get('output_tokens')} out tokens",
        f"- Model's notes: {evidence.get('notes', '')}",
        "",
        "**Verified evidence (re-derived by Python from receipts):**",
        "",
    ]
    if not evidence.get("evidence"):
        out.append("_None._")
    for e in evidence.get("evidence", []):
        out += [
            f"- **{e['evidence_id']} `{e['locus']}`** [{e['verification_status']}] "
            f"from {e['receipt_id']} — {e.get('work', '')} · speaker {e.get('speaker') or '?'}",
            f"  - Sanskrit: {e.get('original_text') or '_none_'}",
            f"  - English ({e.get('translator')}, {e.get('translation_license')}): "
            f"{e.get('english_translation') or '_none_'}",
            f"  - Source: {e.get('source_url', '')}",
        ]
    out += ["", "**Rejected selections:**", ""]
    if not evidence.get("rejected_selections"):
        out.append("_None._")
    for rej in evidence.get("rejected_selections", []):
        out.append(f"- {rej['receipt_id']}: {rej['reason']}")
    reports = transcript.get("question_reports") if transcript else None
    if reports:
        out += ["", "**Per-question trace:**", ""]
        for r in reports:
            out.append(f"- {r.get('question_id')}: {r.get('objective')}")
            out.append(f"  - search_terms: {r.get('search_terms', [])}")
            out.append(f"  - lookup_queries: {r.get('lookup_queries', [])}")
            for tc in r.get("tool_calls", []):
                args = json.dumps(tc.get("arguments", {}), ensure_ascii=False)
                rid = tc.get("receipt_id") or "local"
                out.append(
                    f"  - {rid} {tc.get('tool')}({args}) "
                    f"status={tc.get('status', 'unknown')} error={tc.get('is_error')} "
                    f"candidates={tc.get('candidate_types', [])}"
                )
            for mt in r.get("model_turns", []):
                out.append(
                    "  - model_turn "
                    + json.dumps(
                        {
                            "phase": mt.get("phase"),
                            "usage": mt.get("usage"),
                            "status": mt.get("status"),
                        },
                        ensure_ascii=False,
                    )
                )
            for lead in r.get("skipped_leads", []):
                out.append(f"  - skipped_lead {lead.get('locus')}: {lead.get('reason')}")
            for rej in r.get("rejected_references", []):
                out.append(f"  - rejected tool {rej.get('tool', '?')}: {rej.get('reason', '')}")
    out.append("")
    return out


def _render_receipt(rev: Path, rid: str, r: dict[str, Any]) -> list[str]:
    raw = _load(rev.parents[2] / r["result_blob"]) if r.get("result_blob") else None
    if raw is None:
        raw = _load(rev / "receipts" / f"{rid}.json")
    args = json.dumps(r["arguments"], ensure_ascii=False)
    flag = " — **error**" if r.get("is_tool_error") else ""
    lines = [f"**{rid}** `{r['tool_name']}({args})` · {r.get('latency_ms')} ms{flag}", ""]
    lines += [
        f"> {line}" if line else ">"
        for item in summarize_result(r["tool_name"], raw)
        for line in item.splitlines()
    ]
    return [*lines, ""]


def _render_transcript(
    rev: Path, transcript: dict[str, Any], receipts: dict[str, dict[str, Any]]
) -> list[str]:
    out: list[str] = []
    messages = transcript.get("messages", [])
    results = {m.get("tool_call_id"): m.get("content", "") for m in messages if m["role"] == "tool"}
    by_call = {r.get("llm_call_id"): rid for rid, r in receipts.items()}
    turn = 0
    for m in messages:
        if m["role"] != "assistant":
            continue
        turn += 1
        calls = m.get("tool_calls") or []
        if m.get("content"):
            out += [f"**Model turn {turn}:** {_cut(m['content'], 1500)}", ""]
        elif calls:
            out += [f"**Model turn {turn}:**", ""]
        for call in calls:
            fn = call["function"]
            rid = by_call.get(call["id"])
            if rid:
                out += _render_receipt(rev, rid, receipts[rid])
            else:
                reply = results.get(call["id"], "")
                out += [f"- `{fn['name']}({fn['arguments']})` → _{_cut(reply, 300)}_", ""]
    assessments = transcript.get("assessments") or []
    if assessments:
        out += ["### Per-question assessments", ""]
        for a in assessments:
            out.append(
                f"- {a.get('question_id')}: status={a.get('status')}, "
                f"resolved={a.get('resolved')}, "
                f"relevance={a.get('confidence_relevance')}, "
                f"coverage={a.get('confidence_coverage')}"
            )
            for s in a.get("supports", []):
                out.append(f"  - support {s.get('receipt_id')}: {s.get('rationale', '')}")
            for gap in a.get("remaining_gaps", []):
                out.append(f"  - gap: {gap}")
        out.append("")
    return out


def write_report(rev: Path, entry: dict[str, Any] | None = None) -> Path:
    path = rev / "report.md"
    path.write_text(render(rev, entry), encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("episode", nargs="?", help="episode id or prefix (default: all runs)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ns = parser.parse_args()
    entries = _index_entries(ns.out)
    runs = sorted((ns.out / "artifacts").glob("*/revisions/*"))
    if ns.episode:
        runs = [r for r in runs if r.parent.parent.name.startswith(ns.episode)]
    if not runs:
        print("no matching runs", file=sys.stderr)
        return 1
    for rev in runs:
        print(write_report(rev, entries.get(rev.parent.parent.name)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
