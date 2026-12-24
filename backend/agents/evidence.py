"""Evidence records built and re-verified from MCP receipts (00 §3.2, 02 §6, 06 B3/C6).

The LLM may *select* which receipt supports a claim, but every source-derived field (locus, URL,
quoted text, translator, licence, alignment) is produced here from the stored raw receipt bytes.
An evidence record is accepted downstream only if re-deriving it from its receipt gives the same
values, so an LLM assertion alone can never make evidence "verified".
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from pydantic import ValidationError

from backend.core.models import EvidenceRecord, ToolReceipt
from backend.providers.visvarupa_mcp import McpProtocolError, decode_message

SOURCE_URL_PREFIX = "https://visvarupa.pages.dev/"
# Fields an editor/LLM may add afterwards; they are labelled and never treated as source text.
EDITORIAL_FIELDS = frozenset({"context", "interpretation"})


class EvidenceRejected(ValueError):
    """The receipt does not support a verified evidence record."""


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _structured_from_receipt(receipt: ToolReceipt, raw: bytes) -> dict[str, Any]:
    if receipt.tool_name != "get_verse":
        raise EvidenceRejected(f"{receipt.receipt_id}: evidence must come from get_verse")
    if not receipt.success or receipt.is_tool_error:
        raise EvidenceRejected(f"{receipt.receipt_id}: receipt is an error result")
    if hashlib.sha256(raw).hexdigest() != receipt.content_sha256:
        raise EvidenceRejected(f"{receipt.receipt_id}: raw bytes do not match receipt hash")
    try:
        message = decode_message(raw, receipt.content_type, receipt.mcp_message_id)
    except McpProtocolError as exc:
        raise EvidenceRejected(f"{receipt.receipt_id}: unreadable receipt ({exc})") from exc
    result = message.get("result")
    if not isinstance(result, dict) or result.get("isError"):
        raise EvidenceRejected(f"{receipt.receipt_id}: receipt has no successful result")
    structured = result.get("structuredContent")
    if not isinstance(structured, dict):
        raise EvidenceRejected(f"{receipt.receipt_id}: no structuredContent to verify against")
    return structured


def evidence_from_verse(evidence_id: str, receipt: ToolReceipt, raw: bytes) -> EvidenceRecord:
    """Build an evidence record from a get_verse receipt, or raise EvidenceRejected."""
    s = _structured_from_receipt(receipt, raw)
    rid = receipt.receipt_id
    locus = _text(s.get("locus"))
    if not locus or locus != receipt.arguments.get("locus"):
        raise EvidenceRejected(f"{rid}: returned locus does not match the requested locus")
    url = _text(s.get("url"))
    if not url or not url.startswith(SOURCE_URL_PREFIX):
        raise EvidenceRejected(f"{rid}: missing or untrusted canonical source URL")
    work = _text((s.get("text") or {}).get("title")) or _text((s.get("corpus") or {}).get("title"))
    if not work:
        raise EvidenceRejected(f"{rid}: missing work title")

    sanskrit = s.get("sanskrit") or {}
    original = _text(sanskrit.get("devanagari"))
    original_source = _text(sanskrit.get("source"))
    original_licence = _text(sanskrit.get("licence"))
    if not (original_source and original_licence):
        original = None  # unattributed text is never quoted

    english = s.get("english") or {}
    translation = translator = translation_licence = None
    if english.get("alignment") == "verse":
        translation = _text(english.get("text"))
        translator = _text(english.get("translator"))
        translation_licence = _text(english.get("licence"))
        if not (translation and translator and translation_licence):
            translation = translator = translation_licence = None
    # english_section is section-aligned and is never used as this verse's translation.

    try:
        return EvidenceRecord(
            evidence_id=evidence_id,
            receipt_id=rid,
            work=work,
            locus=locus,
            source_url=url,
            original_text=original,
            original_text_iast=_text(sanskrit.get("iast")) if original else None,
            original_text_source=original_source if original else None,
            original_text_license=original_licence if original else None,
            english_translation=translation,
            translator=translator,
            translation_license=translation_licence,
            translation_alignment="verse" if translation else None,
            translation_status=_text(english.get("status")) if translation else None,
            speaker=_text((s.get("speaker") or {}).get("speaker")),
            verification_status="verified_quote"
            if (original or translation)
            else ("verified_locus_only"),
        )
    except ValidationError as exc:
        raise EvidenceRejected(f"{rid}: {exc.errors()[0]['msg']}") from exc


def verify_evidence(record: EvidenceRecord, receipt: ToolReceipt, raw: bytes) -> EvidenceRecord:
    """Re-derive ``record`` from its receipt; reject any source field that differs."""
    if record.receipt_id != receipt.receipt_id:
        raise EvidenceRejected(f"{record.evidence_id}: receipt ID mismatch")
    expected = evidence_from_verse(record.evidence_id, receipt, raw)
    exclude = set(EDITORIAL_FIELDS)
    actual, wanted = record.model_dump(exclude=exclude), expected.model_dump(exclude=exclude)
    mismatched = sorted(k for k in wanted if actual.get(k) != wanted[k])
    if mismatched:
        raise EvidenceRejected(
            f"{record.evidence_id}: fields do not match receipt {receipt.receipt_id}: {mismatched}"
        )
    return record


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def quotation_supported(quote: str, record: EvidenceRecord) -> bool:
    """True if ``quote`` appears verbatim (whitespace-normalized) in the record's quoted text."""
    if record.verification_status != "verified_quote" or not quote.strip():
        return False
    needle = _normalize(quote)
    return any(
        needle in _normalize(text)
        for text in (record.original_text, record.original_text_iast, record.english_translation)
        if text
    )
