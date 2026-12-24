"""Evidence integrity: records are derived from, and re-verified against, raw MCP receipts."""

from __future__ import annotations

import copy
import hashlib
import json

import pytest
from pydantic import ValidationError

from backend.agents.evidence import (
    EvidenceRejected,
    evidence_from_verse,
    quotation_supported,
    verify_evidence,
)
from backend.core.models import EvidenceRecord, ToolReceipt
from tests.mcp_replay import VERSE_KEY, recorded_message

ERROR_KEY = 'tools/call:get_verse:{"locus": "bg:99.99"}'
SEARCH_KEY = 'tools/call:search_canon:{"limit": 3, "query": "karma", "text": "bhagavad-gita"}'


def receipt_for(message: dict, *, tool="get_verse", locus="bg:2.47", **overrides):
    raw = json.dumps(message, ensure_ascii=False).encode("utf-8")
    fields = dict(
        receipt_id="R03",
        tool_name=tool,
        arguments={"locus": locus},
        mcp_message_id=message["id"],
        retrieved_at="2026-12-24T00:00:00+00:00",
        result_blob="receipts/R03.json",
        content_sha256=hashlib.sha256(raw).hexdigest(),
        success=True,
        is_tool_error=bool(message.get("result", {}).get("isError")),
    )
    fields.update(overrides)
    return ToolReceipt(**fields), raw


def verse_message(mutate=None) -> dict:
    msg = copy.deepcopy(recorded_message(VERSE_KEY))
    if mutate:
        mutate(msg["result"]["structuredContent"])
    return msg


def test_verified_quote_built_from_receipt_uses_verse_aligned_translation_only():
    receipt, raw = receipt_for(verse_message())
    ev = evidence_from_verse("E01", receipt, raw)
    assert ev.verification_status == "verified_quote"
    assert ev.locus == "bg:2.47"
    assert ev.source_url.startswith("https://visvarupa.pages.dev/")
    assert ev.translator == "Swami Swarupananda"
    assert ev.translation_alignment == "verse"
    assert ev.english_translation.startswith("Thy right is to work only")
    assert "Ganguli" not in (ev.translator or "")  # section-aligned excerpt never used
    assert ev.original_text and ev.original_text_source and ev.original_text_license
    assert verify_evidence(ev, receipt, raw) is ev


@pytest.mark.parametrize(
    "tamper",
    [
        {"english_translation": "Thy right is to the fruits of work."},
        {"translator": "K. M. Ganguli"},
        {"locus": "bg:2.48"},
        {"source_url": "https://evil.example/bg-2-47"},
        {"translation_license": "Public domain"},
    ],
    ids=["quote", "translator", "locus", "url", "licence"],
)
def test_record_that_differs_from_receipt_is_rejected(tamper):
    receipt, raw = receipt_for(verse_message())
    genuine = evidence_from_verse("E01", receipt, raw)
    forged = genuine.model_copy(update=tamper)
    with pytest.raises(EvidenceRejected, match="do not match receipt"):
        verify_evidence(forged, receipt, raw)


def test_editorial_fields_may_be_added_without_breaking_verification():
    receipt, raw = receipt_for(verse_message())
    ev = evidence_from_verse("E01", receipt, raw).model_copy(
        update={"interpretation": "Interpretation: act without craving results."}
    )
    verify_evidence(ev, receipt, raw)


def test_llm_assertion_without_quoted_text_cannot_be_verified_quote():
    with pytest.raises(ValidationError, match="verified_quote requires"):
        EvidenceRecord(
            evidence_id="E01",
            receipt_id="R03",
            work="Bhagavad Gita",
            locus="bg:2.47",
            source_url="https://visvarupa.pages.dev/x",
            verification_status="verified_quote",
        )


def test_unattributed_original_text_rejected_by_model():
    with pytest.raises(ValidationError, match="source and licence"):
        EvidenceRecord(
            evidence_id="E01",
            receipt_id="R03",
            work="Bhagavad Gita",
            locus="bg:2.47",
            source_url="https://visvarupa.pages.dev/x",
            original_text="कर्मण्येवाधिकारस्ते",
            verification_status="verified_quote",
        )


def test_tampered_receipt_bytes_rejected():
    receipt, raw = receipt_for(verse_message())
    with pytest.raises(EvidenceRejected, match="hash"):
        evidence_from_verse("E01", receipt, raw.replace(b"Thy right", b"Our right"))


@pytest.mark.parametrize(
    ("message_key", "kwargs", "match"),
    [
        (ERROR_KEY, {"locus": "bg:99.99"}, "error result"),
        (SEARCH_KEY, {"tool": "search_canon"}, "must come from get_verse"),
        (VERSE_KEY, {"locus": "bg:2.48"}, "does not match the requested locus"),
    ],
    ids=["tool-error", "wrong-tool", "locus-mismatch"],
)
def test_unsuitable_receipts_rejected(message_key, kwargs, match):
    receipt, raw = receipt_for(recorded_message(message_key), **kwargs)
    with pytest.raises(EvidenceRejected, match=match):
        evidence_from_verse("E01", receipt, raw)


def test_untrusted_source_url_rejected():
    receipt, raw = receipt_for(verse_message(lambda s: s.update(url="https://evil.example/x")))
    with pytest.raises(EvidenceRejected, match="untrusted canonical source URL"):
        evidence_from_verse("E01", receipt, raw)


def test_missing_structured_content_rejected():
    def strip(msg):
        msg["result"].pop("structuredContent")
        return msg

    receipt, raw = receipt_for(strip(verse_message()))
    with pytest.raises(EvidenceRejected, match="structuredContent"):
        evidence_from_verse("E01", receipt, raw)


def test_text_without_attribution_downgrades_to_locus_only():
    def strip_licences(s):
        s["sanskrit"]["licence"] = None
        s["english"]["licence"] = None

    receipt, raw = receipt_for(verse_message(strip_licences))
    ev = evidence_from_verse("E01", receipt, raw)
    assert ev.verification_status == "verified_locus_only"
    assert ev.original_text is None and ev.english_translation is None
    assert not quotation_supported("Thy right is to work only", ev)


def test_quotation_check_requires_verbatim_text():
    receipt, raw = receipt_for(verse_message())
    ev = evidence_from_verse("E01", receipt, raw)
    assert quotation_supported("Thy right is to work   only; but never to the fruits", ev)
    assert not quotation_supported("You have a right to your actions alone", ev)
    assert not quotation_supported("   ", ev)
