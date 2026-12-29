"""Read-only Tao diagnostics. Public CI output contains fixed labels/counts only."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from uuid import UUID

from scripts import azure_operations as ops

TOOLS = {
    "lookup_entities",
    "search_canon",
    "get_entity_network",
    "get_verse",
    "compare_concept",
    "trace_karma_chain",
    "find_sutra_path",
}
STATUSES = {"answered", "unsupported", "unanswerable", "budget_limited", "needs_more_research"}
READINESS = {"ready_for_scripting", "partial_needs_review", "partial_budget_limited"}
CALL_STATUSES = {"live", "cached", "local", "refused"}
WORKLOADS = {"tao-studio", "tao-draft", "tao-produce"}
LOG_KINDS = {"console", "system"}
REASONS = {
    "csrf",
    "authorization",
    "rate_limit",
    "provider_failure",
    "timeout",
    "startup_probe",
    "image_pull",
    "insufficient_evidence",
    "draft_error",
    "error",
    "warning",
    "other",
}
BUDGET_FIELDS = (
    "rounds",
    "tool_calls",
    "attempted_tool_calls",
    "live_mcp_calls",
    "cache_hits",
    "local_lookup_calls",
    "refused_tool_calls",
)
EVIDENCE_KEY = re.compile(r"[0-9a-f-]{36}/revisions/[0-9]{4}/attempts/research-01/evidence\.json")
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024


class DiagnosticError(Exception):
    """An intentionally non-sensitive diagnostic result."""


def read_cli(*args, output="json"):
    result = subprocess.run(
        ["az", *args, "--only-show-errors", "--output", output],
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )
    if result.returncode:
        # Do not emit subprocess arguments, raw responses, or stderr into public CI.
        error = result.stderr.lower()
        if any(s in error for s in ("authorization", "forbidden", "403", "permission")):
            raise DiagnosticError("read_access_denied")
        raise DiagnosticError("read_request_failed")
    return json.loads(result.stdout) if output == "json" else None


def obj(value):
    return value if isinstance(value, dict) else {}


def seq(value):
    return value if isinstance(value, list) else []


def count(value):
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10_000_000:
        return value
    return None


def boolean(value):
    return value if isinstance(value, bool) else None


def label(value, allowed):
    return value if isinstance(value, str) and value in allowed else "other"


def research_summary(doc):
    """No question text, verse, tool arguments, LLM prose, receipt ID, or blob key."""
    evidence = seq(doc.get("evidence"))
    budget = obj(doc.get("budget"))
    package = obj(doc.get("package_assessment"))
    archive = obj(doc.get("research_archive"))
    reports = seq(archive.get("question_reports"))
    questions = []
    tool_counts = Counter()
    for i, raw_report in enumerate(reports[:20], 1):
        report = obj(raw_report)
        assessment = obj(report.get("assessment"))
        calls = Counter()
        for raw in seq(report.get("tool_calls"))[:500]:
            row = obj(raw)
            tool = label(row.get("tool"), TOOLS)
            status = label(row.get("status"), CALL_STATUSES)
            outcome = "error" if row.get("is_error") is True else "not_error"
            calls[(tool, status, outcome)] += 1
            tool_counts[(tool, status, outcome)] += 1

        questions.append(
            {
                "question_number": i,
                "status": label(assessment.get("status"), STATUSES),
                "resolved": boolean(assessment.get("resolved")),
                "support_count": len(seq(assessment.get("supports"))),
                "remaining_gap_count": len(seq(assessment.get("remaining_gaps"))),
                "candidate_count": len(seq(report.get("candidates"))),
                "rejected_reference_count": len(seq(report.get("rejected_references"))),
                "calls": format_calls(calls),
            }
        )
    return {
        "sufficient": boolean(doc.get("sufficient")),
        "readiness": label(package.get("readiness"), READINESS),
        "central_question_supported": boolean(package.get("central_question_supported")),
        "essential_claims_supported": boolean(package.get("essential_claims_supported")),
        "essential_missing_claim_count": len(seq(package.get("essential_missing_claims"))),
        "evidence_count": len(evidence),
        "verified_quote_count": sum(
            obj(e).get("verification_status") == "verified_quote" for e in evidence
        ),
        "rejected_selection_count": len(seq(doc.get("rejected_selections"))),
        "budget_exhausted": boolean(budget.get("exhausted")),
        "budget": {key: count(budget.get(key)) for key in BUDGET_FIELDS},
        "tool_counts": format_calls(tool_counts),
        "questions": questions,
    }


def format_calls(calls):
    return [
        {"tool": tool, "status": status, "outcome": outcome, "count": n}
        for (tool, status, outcome), n in sorted(calls.items())
    ]


def select_evidence(rows, episode):
    if episode:
        episode = str(UUID(episode))
    if len(rows) >= 5000:
        raise DiagnosticError("too_many_blobs_specify_episode")
    candidates = []
    for row in rows:
        name = row.get("name", "")
        if not isinstance(name, str) or not EVIDENCE_KEY.fullmatch(name):
            continue
        try:
            canonical_id = str(UUID(name.split("/")[0]))
        except ValueError:
            continue
        if canonical_id != name.split("/")[0] or (episode and canonical_id != episode):
            continue
        props = obj(row.get("properties"))
        size = props.get("contentLength")
        modified = props.get("lastModified")
        if (
            not isinstance(size, int)
            or isinstance(size, bool)
            or not 0 <= size <= MAX_ARTIFACT_BYTES
        ):
            continue
        if not isinstance(modified, str):
            continue
        candidates.append((modified, name))
    return max(candidates)[1] if candidates else None


def read_research(base, episode):
    account = read_cli(
        "deployment",
        "group",
        "show",
        "--resource-group",
        ops.RG,
        "--name",
        "tao-bootstrap",
        "--query",
        "properties.outputs.storageAccountName.value",
    )
    if not isinstance(account, str) or not re.fullmatch(r"tao[a-z0-9]{3,21}", account):
        raise DiagnosticError("unexpected_storage_account")
    storage = read_cli("storage", "account", "show", "-g", ops.RG, "-n", account)
    expected = f"{base}/providers/Microsoft.Storage/storageAccounts/{account}"
    if (
        storage.get("id", "").lower() != expected.lower()
        or storage.get("tags", {}).get("project") != "tao"
    ):
        raise DiagnosticError("unexpected_storage_account")
    auth = ("--account-name", account, "--container-name", "episodes", "--auth-mode", "login")
    prefix = ("--prefix", str(UUID(episode)) + "/") if episode else ()
    rows = read_cli("storage", "blob", "list", *auth, *prefix, "--num-results", "5000")
    key = select_evidence(rows, episode)
    if not key:
        return {"status": "no_saved_research"}
    with tempfile.TemporaryDirectory(prefix="tao-diagnostics-") as temp:
        path = Path(temp) / "evidence.json"
        read_cli(
            "storage",
            "blob",
            "download",
            *auth,
            "--name",
            key,
            "--file",
            str(path),
            "--no-progress",
            output="none",
        )
        if path.stat().st_size > MAX_ARTIFACT_BYTES:
            raise DiagnosticError("research_artifact_too_large")
        return {"status": "ok", **research_summary(json.loads(path.read_text(encoding="utf-8")))}


def logs_query(hours):
    if hours not in (1, 6, 24):
        raise ValueError("Only fixed diagnostic windows are allowed")
    return f"""
union isfuzzy=true
(ContainerAppConsoleLogs_CL | extend Kind="console"),
(ContainerAppSystemLogs_CL | extend Kind="system")
| where TimeGenerated >= ago({hours}h)
| extend App=tostring(column_ifexists("ContainerAppName_s","")),
    Job=tostring(column_ifexists("JobName_s","")),
    Msg=tostring(column_ifexists("Log_s",""))
| extend Workload=iff(isnotempty(Job),Job,App)
| where Workload in ("tao-studio","tao-draft","tao-produce")
| extend Reason=case(
    Msg contains "CSRF","csrf",
    Msg contains "AuthorizationPermissionMismatch" or Msg contains "Forbidden","authorization",
    Msg contains "429" or Msg contains "rate limit","rate_limit",
    Msg contains "insufficient_evidence","insufficient_evidence",
    Msg contains "Draft failed","draft_error",
    Msg contains "provider" and Msg contains "error","provider_failure",
    Msg contains "timeout" or Msg contains "timed out","timeout",
    Msg contains "probe","startup_probe",
    Msg contains "image pull" or Msg contains "ErrImagePull","image_pull",
    Msg contains "error" or Msg contains "exception","error",
    Msg contains "warning","warning",
    "other")
| summarize Count=count() by Workload,Kind,Reason
"""


def read_logs(base, hours):
    workspaces = read_cli("monitor", "log-analytics", "workspace", "list", "-g", ops.RG)
    matches = [
        w
        for w in workspaces
        if w.get("tags", {}).get("project") == "tao"
        and w.get("id", "")
        .lower()
        .startswith(
            (base + "/providers/Microsoft.OperationalInsights/workspaces/tao-logs-").lower()
        )
    ]
    if len(matches) != 1:
        raise DiagnosticError("unexpected_log_workspace")
    customer = str(UUID(matches[0]["customerId"]))
    response = read_cli(
        "rest",
        "--method",
        "post",
        "--uri",
        f"https://api.loganalytics.azure.com/v1/workspaces/{customer}/query",
        "--resource",
        "https://api.loganalytics.io",
        "--body",
        json.dumps({"query": logs_query(hours)}),
    )
    rows = []
    for table in response.get("tables", []):
        columns = [c["name"] for c in table["columns"]]
        for values in table["rows"]:
            row = dict(zip(columns, values, strict=True))
            if (
                row.get("Workload") in WORKLOADS
                and row.get("Kind") in LOG_KINDS
                and row.get("Reason") in REASONS
                and count(row.get("Count")) is not None
            ):
                rows.append(
                    {
                        "workload": row["Workload"],
                        "kind": row["Kind"],
                        "reason": row["Reason"],
                        "count": row["Count"],
                    }
                )
    return {"status": "ok", "hours": hours, "counts": rows}


def safe_result(fn, *args):
    try:
        return fn(*args)
    except DiagnosticError as exc:
        return {"status": str(exc)}
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, subprocess.SubprocessError):
        return {"status": "diagnostic_unavailable"}


def main(hours, episode):
    if hours not in (1, 6, 24):
        raise SystemExit("Select an approved diagnostic window")
    if episode:
        episode = str(UUID(episode))
    base = ops.context()
    print(
        json.dumps(
            {
                "inventory": safe_result(ops.snapshot, base),
                "runtime_logs": safe_result(read_logs, base, hours),
                "research": safe_result(read_research, base, episode),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--hours", type=int, choices=(1, 6, 24), default=6)
    parser.add_argument("--episode", default="")
    args = parser.parse_args()
    main(args.hours, args.episode)
