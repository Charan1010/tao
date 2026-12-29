"""Reader diagnostics emit only bounded fields, never raw episode or log data."""

from __future__ import annotations

import json

import pytest

from scripts import azure_diagnostics as diag

FIRST = "11111111-1111-4111-8111-111111111111"
SECOND = "22222222-2222-4222-8222-222222222222"


def test_research_summary_reports_verdict_and_tools_without_private_content():
    doc = {
        "sufficient": False,
        "notes": "PRIVATE_QUESTION",
        "evidence": [{"verification_status": "verified_quote", "text": "SECRET_TEXT"}],
        "package_assessment": {
            "readiness": "partial_needs_review",
            "central_question_supported": True,
            "essential_claims_supported": False,
            "essential_missing_claims": ["private claim"],
        },
        "budget": {"rounds": 12, "exhausted": False},
        "research_archive": {
            "original_question": "PRIVATE_QUESTION",
            "question_reports": [
                {
                    "objective": "private objective",
                    "assessment": {"status": "answered", "resolved": True},
                    "tool_calls": [
                        {
                            "tool": "get_verse",
                            "status": "live",
                            "is_error": False,
                            "arguments": {"secret": "SECRET_TEXT"},
                        },
                        {"tool": "private_unknown", "status": "cached", "is_error": True},
                    ],
                }
            ],
        },
    }
    result = diag.research_summary(doc)
    assert result["verified_quote_count"] == 1
    assert result["central_question_supported"] is True
    assert result["essential_claims_supported"] is False
    assert result["questions"][0]["status"] == "answered"
    assert result["budget"]["rounds"] == 12
    assert result["tool_counts"][0]["tool"] == "get_verse"
    encoded = json.dumps(result)
    for value in ("PRIVATE_QUESTION", "SECRET_TEXT", "private claim", "private_unknown"):
        assert value not in encoded


def row(episode, timestamp, *, artifact="evidence.json"):
    return {
        "name": f"{episode}/revisions/0001/attempts/research-01/{artifact}",
        "properties": {"lastModified": timestamp, "contentLength": 123},
    }


def test_select_latest_or_exact_episode_only():
    rows = [
        row(FIRST, "2026-01-01T00:00:00Z"),
        row(SECOND, "2026-01-02T00:00:00Z"),
        row(FIRST, "2026-01-03T00:00:00Z", artifact="transcript.json"),
        row("not-a-uuid", "2026-01-04T00:00:00Z"),
    ]
    assert diag.select_evidence(rows, "") == rows[1]["name"]
    assert diag.select_evidence(rows, FIRST) == rows[0]["name"]
    rows[1]["properties"]["contentLength"] = diag.MAX_ARTIFACT_BYTES + 1
    assert diag.select_evidence(rows, "") == rows[0]["name"]
    with pytest.raises(ValueError):
        diag.select_evidence(rows, "not-a-uuid")


def test_log_query_fixed_lookback_and_no_raw_message_output():
    q = diag.logs_query(6)
    assert "ago(6h)" in q
    assert "summarize Count=count() by Workload,Kind,Reason" in q
    with pytest.raises(ValueError):
        diag.logs_query(999)


def test_safe_result_does_not_print_unknown_error_contents():
    def fail():
        raise ValueError("SECRET_TEXT")

    assert diag.safe_result(fail) == {"status": "diagnostic_unavailable"}
