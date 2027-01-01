"""M3 scriptwriter: curate M2 evidence into a grounded narration draft with story beats."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.agents.evidence import EvidenceRejected, evidence_from_verse, verify_evidence
from backend.core.models import EvidenceRecord, ToolReceipt
from backend.providers.azure_llm import LanguageModel, Message, Usage, strict_json_schema
from backend.storage.interface import ArtifactStore, put_json, revision_key

SCRIPTWRITER_PROMPT_VERSION = "tao-m3-runtime-prompt-anticipation-v2"
SCRIPTWRITER_SCHEMA_VERSION = "1"
_PROMPT_PATH = Path(__file__).resolve().parents[2] / "docs" / "Tao_M3" / "04_Scriptwriter_Prompt.md"


def _load_runtime_prompt() -> str:
    prompt = _PROMPT_PATH.read_text(encoding="utf-8").strip()
    if not prompt:
        raise RuntimeError(f"Scriptwriter prompt is empty: {_PROMPT_PATH}")
    return prompt


SCRIPTWRITER_SYSTEM = _load_runtime_prompt()
WORD_RE = re.compile(r"[^\W_]+(?:[-'][^\W_]+)*", re.UNICODE)


class ScriptwriterFailed(Exception):
    """Scriptwriter could not produce a valid grounded draft."""

    def __init__(
        self,
        message: str,
        *,
        attempt_records: list[dict[str, Any]] | None = None,
        usage: Usage | None = None,
    ) -> None:
        super().__init__(message)
        self.attempt_records = attempt_records or []
        self.usage = usage or Usage()


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EpisodeContext(_StrictModel):
    question: str = Field(min_length=3, max_length=500)
    topic: str = Field(min_length=3, max_length=500)
    angle: str = Field(min_length=3, max_length=500)
    audience: str = Field(default="curious beginners", min_length=2, max_length=200)
    language: Literal["en"] = "en"
    target_seconds: int = Field(ge=15, le=600)
    format: Literal["reflective_indian_philosophy_essay"] = "reflective_indian_philosophy_essay"


class ScriptEvidence(_StrictModel):
    evidence_id: str = Field(pattern=r"^E\d{2,3}$")
    receipt_id: str = Field(pattern=r"^R\d{2,3}$")
    locus: str = Field(min_length=3, max_length=120)
    work: str = Field(min_length=2, max_length=200)
    speaker: str | None = Field(default=None, max_length=200)
    original_text: str | None = None
    original_text_iast: str | None = None
    english_translation: str | None = None
    translator: str | None = None
    translation_alignment: str | None = None
    translation_status: str | None = None
    source_url: str = Field(min_length=8, max_length=1000)
    original_text_source: str | None = None
    original_text_license: str | None = None
    translation_license: str | None = None
    context: str | None = None
    interpretation: str | None = None
    verification_status: Literal["verified_quote", "verified_locus_only"]
    narrative_role_hint: str = Field(default="supporting", min_length=3, max_length=120)


class SupplementaryPassage(_StrictModel):
    receipt_id: str = Field(pattern=r"^R\d{2,3}$")
    locus: str = Field(min_length=3, max_length=120)
    work: str | None = Field(default=None, max_length=200)
    label: str | None = Field(default=None, max_length=200)
    speaker: str | None = Field(default=None, max_length=200)
    translation: str | None = None
    source_url: str | None = Field(default=None, max_length=1000)
    status: str = Field(min_length=3, max_length=200)


class ScriptFinding(_StrictModel):
    question_id: str = Field(pattern=r"^rq\d{2}$")
    finding: str = Field(min_length=8, max_length=10_000)
    support_evidence_ids: list[str] = Field(default_factory=list, max_length=24)
    source_receipt_ids: list[str] = Field(default_factory=list, max_length=24)


class ClaimMapping(_StrictModel):
    claim: str = Field(min_length=1, max_length=1200)
    rationale: str | None = Field(default=None, max_length=2000)
    support_evidence_ids: list[str] = Field(default_factory=list, max_length=24)
    source_receipt_ids: list[str] = Field(default_factory=list, max_length=24)
    unmapped_receipt_ids: list[str] = Field(default_factory=list, max_length=24)


class GraphContextItem(_StrictModel):
    receipt_id: str = Field(pattern=r"^R\d{2,3}$")
    entity_id: str | None = Field(default=None, max_length=200)
    entity_label: str | None = Field(default=None, max_length=200)
    predicate: str | None = Field(default=None, max_length=200)
    direction: str | None = Field(default=None, max_length=40)
    statement: str | None = Field(default=None, max_length=600)
    other_id: str | None = Field(default=None, max_length=200)
    other_label: str | None = Field(default=None, max_length=200)
    locus: str | None = Field(default=None, max_length=120)
    verse_url: str | None = Field(default=None, max_length=1000)
    review: bool | None = None
    graph_attribution: str | None = Field(default=None, max_length=200)
    graph_license: str | None = Field(default=None, max_length=120)
    status: str = Field(min_length=3, max_length=200)


class CoverageContext(_StrictModel):
    readiness: Literal["ready_for_scripting", "partial_needs_review", "partial_budget_limited"]
    essential_missing_claims: list[str] = Field(default_factory=list, max_length=32)
    known_nonessential_gaps: list[str] = Field(default_factory=list, max_length=32)


class ScriptContext(_StrictModel):
    episode: EpisodeContext
    evidence_candidates: list[ScriptEvidence] = Field(min_length=1, max_length=128)
    supplementary_context: list[SupplementaryPassage] = Field(default_factory=list, max_length=128)
    research_findings: list[ScriptFinding] = Field(default_factory=list, max_length=64)
    claim_mappings: list[ClaimMapping] = Field(default_factory=list, max_length=64)
    graph_context: list[GraphContextItem] = Field(default_factory=list, max_length=128)
    coverage: CoverageContext
    provenance: dict[str, Any] = Field(default_factory=dict)

    @field_validator("evidence_candidates")
    @classmethod
    def _unique_evidence_ids(cls, value: list[ScriptEvidence]) -> list[ScriptEvidence]:
        ids = [row.evidence_id for row in value]
        if len(ids) != len(set(ids)):
            raise ValueError("evidence_candidates must have unique evidence_id values")
        return value


class BeatClaim(_StrictModel):
    text: str = Field(min_length=3, max_length=500)
    support_evidence_ids: list[str] = Field(default_factory=list, max_length=16)
    kind: Literal[
        "grounded_interpretation",
        "factual_statement",
        "illustrative_example",
        "connective_tissue",
    ]


class QuoteExcerptSpec(_StrictModel):
    exact_substring: str = Field(min_length=3, max_length=2000)


class QuoteReveal(_StrictModel):
    evidence_id: str = Field(pattern=r"^E\d{2,3}$")
    display: Literal["sanskrit_then_english", "english_only", "sanskrit_only"]
    spoken_quote: bool = False
    translation_excerpt_spec: Literal["full"] | QuoteExcerptSpec = "full"
    desired_hold_seconds: int = Field(ge=4, le=40)


class VisualIntent(_StrictModel):
    family: Literal[
        "human_dilemma",
        "quiet_reflection",
        "historical_context",
        "scriptural_narrative",
        "verse_card",
        "modern_application",
        "transition",
    ]
    description: str = Field(min_length=5, max_length=400)
    mood: str = Field(min_length=2, max_length=100)
    motif: str | None = Field(default=None, max_length=120)


class AudioIntent(_StrictModel):
    delivery: str = Field(min_length=3, max_length=120)
    pause_after_ms: int = Field(default=300, ge=0, le=3000)
    pronunciation_notes: list[str] = Field(default_factory=list, max_length=8)


class StoryBeat(_StrictModel):
    beat_id: str = Field(pattern=r"^B\d{2}$")
    function: Literal[
        "hook",
        "context",
        "question",
        "verse_reveal",
        "interpretation",
        "example",
        "nuance",
        "transition",
        "takeaway",
        "closing",
    ]
    purpose: str = Field(min_length=8, max_length=240)
    narration: str = Field(min_length=8, max_length=1400)
    narration_kind: Literal[
        "verified_quote",
        "grounded_interpretation",
        "factual_statement",
        "illustrative_example",
        "connective_tissue",
    ]
    support_evidence_ids: list[str] = Field(default_factory=list, max_length=16)
    claims: list[BeatClaim] = Field(default_factory=list, max_length=10)
    quote_reveal: QuoteReveal | None = None
    visual_intent: VisualIntent
    audio_intent: AudioIntent
    estimated_seconds: int = Field(ge=3, le=40)


class ScriptDraft(_StrictModel):
    schema_version: Literal[SCRIPTWRITER_SCHEMA_VERSION] = SCRIPTWRITER_SCHEMA_VERSION
    title: str = Field(min_length=5, max_length=160)
    central_question: str = Field(min_length=5, max_length=500)
    through_line: str = Field(min_length=8, max_length=500)
    target_seconds: int = Field(ge=15, le=600)
    language: Literal["en"] = "en"
    audience: str = Field(min_length=2, max_length=200)
    readiness: Literal["draft_for_review", "gap_needs_research"]
    story_beats: list[StoryBeat] = Field(min_length=2, max_length=24)
    open_gaps: list[str] = Field(default_factory=list, max_length=20)
    editorial_notes: str = Field(default="", max_length=2000)

    @field_validator("story_beats")
    @classmethod
    def _unique_beat_ids(cls, value: list[StoryBeat]) -> list[StoryBeat]:
        ids = [row.beat_id for row in value]
        if len(ids) != len(set(ids)):
            raise ValueError("story_beats beat_id values must be unique")
        return value

    @model_validator(mode="after")
    def _ordered_beat_ids(self) -> ScriptDraft:
        expected = [f"B{i:02d}" for i in range(1, len(self.story_beats) + 1)]
        actual = [row.beat_id for row in self.story_beats]
        if actual != expected:
            raise ValueError("story_beats must be sequential (B01, B02, ...)")
        return self


class ScriptIssue(_StrictModel):
    severity: Literal["fatal", "warning"]
    code: str
    message: str


@dataclass
class ScriptwriterResult:
    context: ScriptContext
    draft: ScriptDraft
    hydrated_script: dict[str, Any]
    issues: list[ScriptIssue]
    usage: Usage = field(default_factory=Usage)
    attempts: int = 0
    attempt_records: list[dict[str, Any]] = field(default_factory=list)
    model_name: str | None = None
    provider_name: str | None = None


@dataclass(frozen=True)
class _ReceiptMeta:
    receipt_id: str
    tool_name: str
    arguments: dict[str, Any]
    success: bool
    is_tool_error: bool
    content_sha256: str | None = None
    content_type: str = "application/json"
    mcp_message_id: int | None = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> _ReceiptMeta:
        return cls(
            receipt_id=str(row.get("receipt_id") or ""),
            tool_name=str(row.get("tool_name") or ""),
            arguments=dict(row.get("arguments") or {}),
            success=bool(row.get("success", not bool(row.get("is_tool_error")))),
            is_tool_error=bool(row.get("is_tool_error")),
            content_sha256=str(row.get("content_sha256") or "") or None,
            content_type=str(row.get("content_type") or "application/json"),
            mcp_message_id=int(row["mcp_message_id"])
            if row.get("mcp_message_id") is not None
            else None,
        )

    def to_tool_receipt(self) -> ToolReceipt | None:
        if not (self.content_sha256 and self.mcp_message_id is not None):
            return None
        return ToolReceipt(
            receipt_id=self.receipt_id,
            tool_name=self.tool_name,
            arguments=self.arguments,
            mcp_message_id=self.mcp_message_id,
            retrieved_at="",
            result_blob="",
            content_sha256=self.content_sha256,
            content_type=self.content_type,
            success=self.success,
            is_tool_error=self.is_tool_error,
            latency_ms=None,
        )


class Scriptwriter:
    def __init__(
        self,
        llm: LanguageModel,
        *,
        max_attempts: int = 3,
        max_output_tokens: int = 4_000,
        progress_observer: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self._llm = llm
        self._max_attempts = max(1, max_attempts)
        self._max_output_tokens = max_output_tokens
        self._progress_observer = progress_observer

    async def write(self, context: ScriptContext) -> ScriptwriterResult:
        usage = Usage()
        base_messages = scriptwriter_messages(context)
        messages = list(base_messages)
        schema = ("scriptwriter_draft", strict_json_schema(ScriptDraft))
        parse_error = "no response"
        attempt_records: list[dict[str, Any]] = []
        for attempt in range(1, self._max_attempts + 1):
            response = await self._llm.complete(
                messages, response_schema=schema, max_output_tokens=self._max_output_tokens
            )
            usage.add(response.usage)
            raw_content = response.content or ""
            issues: list[ScriptIssue] = []
            parse_failure: str | None = None
            draft: ScriptDraft | None = None
            beat_ids_normalized = False
            if self._progress_observer:
                await self._progress_observer(
                    {"role": "python_validation", "phase": "started", "attempt": attempt}
                )
            try:
                payload = json.loads(raw_content)
                if not isinstance(payload, dict):
                    raise ValueError("model output must be a JSON object")
                beat_ids_normalized = _assign_sequential_beat_ids(payload)
                draft = ScriptDraft.model_validate(payload)
                issues = validate_script_draft(draft, context)
            except Exception as exc:  # noqa: BLE001
                parse_failure = str(exc)
                parse_error = f"schema parse failed: {exc}"
            fatals = [item for item in issues if item.severity == "fatal"]
            if self._progress_observer:
                await self._progress_observer(
                    {
                        "role": "python_validation",
                        "phase": "failed" if parse_failure or fatals else "completed",
                        "attempt": attempt,
                        "status": "retry"
                        if (parse_failure or fatals) and attempt < self._max_attempts
                        else "review",
                        "issue_count": len(issues),
                    }
                )
            attempt_records.append(
                {
                    "attempt": attempt,
                    "parse_failure": parse_failure,
                    "beat_ids_normalized": beat_ids_normalized,
                    "fatal_issues": [i.model_dump(mode="json") for i in fatals],
                    "all_issues": [i.model_dump(mode="json") for i in issues],
                    "raw_output": raw_content,
                }
            )
            if draft is not None and not fatals:
                hydrated = hydrate_script_quotes(draft, context)
                return ScriptwriterResult(
                    context=context,
                    draft=draft,
                    hydrated_script=hydrated,
                    issues=issues,
                    usage=usage,
                    attempts=attempt,
                    attempt_records=attempt_records,
                    model_name=_model_name(self._llm),
                    provider_name=_provider_name(self._llm),
                )
            if attempt >= self._max_attempts:
                break
            if parse_failure:
                repair_issues = [parse_error]
            else:
                repair_issues = [i.message for i in fatals]
            messages = _repair_messages(base_messages, raw_content, repair_issues)
        raise ScriptwriterFailed(
            f"Scriptwriter did not produce a valid grounded draft: {parse_error}",
            attempt_records=attempt_records,
            usage=usage,
        )


def _model_name(llm: LanguageModel) -> str | None:
    model = getattr(llm, "model", None)
    if isinstance(model, str) and model:
        return model
    inner = getattr(llm, "_inner", None)
    inner_model = getattr(inner, "model", None)
    return inner_model if isinstance(inner_model, str) else None


def _provider_name(llm: LanguageModel) -> str | None:
    provider = getattr(llm, "provider", None)
    if isinstance(provider, str) and provider:
        return provider
    inner = getattr(llm, "_inner", None)
    inner_provider = getattr(inner, "provider", None)
    return inner_provider if isinstance(inner_provider, str) else None


def _assign_sequential_beat_ids(payload: dict[str, Any]) -> bool:
    beats = payload.get("story_beats")
    if not isinstance(beats, list):
        return False
    changed = False
    for idx, beat in enumerate(beats, start=1):
        if not isinstance(beat, dict):
            continue
        expected = f"B{idx:02d}"
        if beat.get("beat_id") != expected:
            beat["beat_id"] = expected
            changed = True
    return changed


def _clean_finding_text(text: str) -> str:
    cleaned = re.sub(
        r"(?im)^\s*(if you want.*|would you like.*|let me know.*)$", "", text.strip()
    ).strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned


def _support_receipts_to_evidence(
    questions: list[dict[str, Any]], by_receipt: dict[str, str]
) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for row in questions:
        qid = str(row.get("question_id") or "")
        if not qid:
            continue
        ids: set[str] = set()
        for sup in row.get("supports") or []:
            receipt_id = str((sup or {}).get("receipt_id") or "").strip()
            evidence_id = by_receipt.get(receipt_id)
            if evidence_id:
                ids.add(evidence_id)
        if ids:
            out[qid] = ids
    return out


def _map_claims_to_evidence(
    claim_rows: list[dict[str, Any]],
    by_receipt: dict[str, str],
) -> list[ClaimMapping]:
    mapped: list[ClaimMapping] = []
    for row in claim_rows:
        if not isinstance(row, dict):
            continue
        claim = str(row.get("claim") or "").strip()
        if not claim:
            continue
        source_receipt_ids = [
            str(rid).strip() for rid in (row.get("receipt_ids") or []) if str(rid).strip()
        ]
        support_evidence_ids = sorted(
            {by_receipt[rid] for rid in source_receipt_ids if rid in by_receipt}
        )
        unmapped_receipt_ids = [rid for rid in source_receipt_ids if rid not in by_receipt]
        mapped.append(
            ClaimMapping(
                claim=claim,
                rationale=str(row.get("rationale") or "").strip() or None,
                support_evidence_ids=support_evidence_ids,
                source_receipt_ids=source_receipt_ids,
                unmapped_receipt_ids=unmapped_receipt_ids,
            )
        )
    return mapped


def _rank_evidence(
    evidence: list[ScriptEvidence], question_rows: list[dict[str, Any]], handoff: dict[str, Any]
) -> list[ScriptEvidence]:
    by_receipt = {row.receipt_id: row.evidence_id for row in evidence}
    support_map = _support_receipts_to_evidence(question_rows, by_receipt)
    claim_receipts: set[str] = set()
    for row in handoff.get("claim_to_evidence") or []:
        for receipt_id in row.get("receipt_ids") or []:
            if isinstance(receipt_id, str):
                claim_receipts.add(receipt_id)
    claim_evidence_ids = {by_receipt[rid] for rid in claim_receipts if rid in by_receipt}
    scored: list[tuple[int, ScriptEvidence]] = []
    for row in evidence:
        score = 0
        if row.evidence_id in claim_evidence_ids:
            score += 4
        if any(row.evidence_id in ids for ids in support_map.values()):
            score += 2
        if row.verification_status == "verified_quote":
            score += 1
        if row.narrative_role_hint == "supplementary":
            score -= 1
        scored.append((score, row))
    scored.sort(key=lambda item: (-item[0], item[1].evidence_id))
    return [row for _, row in scored]


def _next_evidence_id(existing_ids: set[str]) -> str:
    n = 1
    while True:
        candidate = f"E{n:02d}"
        if candidate not in existing_ids:
            return candidate
        n += 1


def _evidence_key(row: ScriptEvidence) -> tuple[str, str | None, str | None]:
    return (
        row.locus,
        row.translator.strip() if row.translator else None,
        row.translation_alignment.strip() if row.translation_alignment else None,
    )


def _script_evidence_from_record(
    record: Any,
    evidence_id: str,
    *,
    narrative_role_hint: str,
    context: str | None,
    interpretation: str | None,
) -> ScriptEvidence:
    return ScriptEvidence(
        evidence_id=evidence_id,
        receipt_id=record.receipt_id,
        locus=record.locus,
        work=record.work,
        speaker=record.speaker,
        original_text=record.original_text,
        original_text_iast=record.original_text_iast,
        english_translation=record.english_translation,
        translator=record.translator,
        translation_alignment=record.translation_alignment,
        translation_status=record.translation_status,
        source_url=record.source_url,
        original_text_source=record.original_text_source,
        original_text_license=record.original_text_license,
        translation_license=record.translation_license,
        context=context,
        interpretation=interpretation,
        verification_status=record.verification_status,
        narrative_role_hint=narrative_role_hint,
    )


def _extract_graph_from_network_receipt(
    receipt: _ReceiptMeta, raw_blob: bytes | None
) -> list[GraphContextItem]:
    if receipt.tool_name != "get_entity_network" or not raw_blob:
        return []
    tool_receipt = receipt.to_tool_receipt()
    if tool_receipt is None:
        return []
    try:
        from backend.providers.visvarupa_mcp import decode_message

        message = decode_message(raw_blob, tool_receipt.content_type, tool_receipt.mcp_message_id)
    except Exception:  # noqa: BLE001
        return []
    result = message.get("result")
    structured = result.get("structuredContent") if isinstance(result, dict) else None
    if not isinstance(structured, dict):
        return []
    rows = structured.get("connections")
    if not isinstance(rows, list):
        return []
    graph: list[GraphContextItem] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        locus = row.get("locus")
        if not isinstance(locus, str) or not locus.strip():
            continue
        graph.append(
            GraphContextItem(
                receipt_id=receipt.receipt_id,
                entity_id=str(row.get("entity_id") or row.get("source_id") or "") or None,
                entity_label=str(row.get("entity_label") or row.get("source_label") or "") or None,
                predicate=str(row.get("predicate") or "") or None,
                direction=str(row.get("direction") or "") or None,
                statement=str(row.get("statement") or "") or None,
                other_id=str(row.get("other_id") or row.get("target_id") or "") or None,
                other_label=str(row.get("other_label") or row.get("target_label") or "") or None,
                locus=locus,
                verse_url=str(row.get("verse_url") or row.get("url") or "") or None,
                review=bool(row.get("review")) if row.get("review") is not None else None,
                graph_attribution=str(row.get("graph_attribution") or "Viśvarūpa"),
                graph_license=str(row.get("graph_license") or "CC BY 4.0"),
                status="graph_context_not_scripture_quotation",
            )
        )
    return graph


def _merge_graph_context(
    base_rows: list[dict[str, Any]],
    receipts: dict[str, _ReceiptMeta],
    receipt_blobs: dict[str, bytes],
) -> list[GraphContextItem]:
    out: list[GraphContextItem] = []
    seen: set[tuple[str, str | None, str | None, str | None, str | None]] = set()
    for row in base_rows:
        item = GraphContextItem.model_validate(row)
        key = (item.receipt_id, item.entity_id, item.predicate, item.other_id, item.locus)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    for receipt in receipts.values():
        for item in _extract_graph_from_network_receipt(
            receipt, receipt_blobs.get(receipt.receipt_id)
        ):
            key = (item.receipt_id, item.entity_id, item.predicate, item.other_id, item.locus)
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
    return out


def _receipt_rows_from_index(
    evidence_document: dict[str, Any], receipts_index: dict[str, Any] | None
) -> list[dict[str, Any]]:
    if receipts_index and isinstance(receipts_index.get("receipts"), list):
        return [row for row in receipts_index["receipts"] if isinstance(row, dict)]
    return [
        row for row in (evidence_document.get("receipt_provenance") or []) if isinstance(row, dict)
    ]


def prepare_script_context(
    evidence_document: dict[str, Any],
    *,
    receipts_index: dict[str, Any] | None = None,
    receipt_blobs: dict[str, bytes] | None = None,
    target_seconds_override: int | None = 90,
) -> ScriptContext:
    handoff = evidence_document.get("scriptwriter_handoff") or {}
    archive = evidence_document.get("research_archive") or {}
    question_rows = list(handoff.get("questions") or archive.get("question_reports") or [])
    evidence_rows = list(evidence_document.get("evidence") or [])
    if not evidence_rows:
        raise ScriptwriterFailed("No verified evidence available for scriptwriter")
    receipt_blobs = receipt_blobs or {}
    receipt_rows = _receipt_rows_from_index(evidence_document, receipts_index)
    receipts: dict[str, _ReceiptMeta] = {}
    for row in receipt_rows:
        meta = _ReceiptMeta.from_row(row)
        if meta.receipt_id:
            receipts[meta.receipt_id] = meta

    evidence_candidates: list[ScriptEvidence] = []
    existing_ids: set[str] = set()
    seen_keys: set[tuple[str, str | None, str | None]] = set()
    revalidated: list[str] = []
    revalidation_failures: list[str] = []
    revalidation_rejected_evidence: list[dict[str, str]] = []
    for row in evidence_rows:
        candidate = ScriptEvidence.model_validate(row)
        receipt = receipts.get(candidate.receipt_id)
        blob = receipt_blobs.get(candidate.receipt_id)
        verification_attempted = False
        if receipt and blob:
            tool_receipt = receipt.to_tool_receipt()
            if tool_receipt is None:
                revalidation_failures.append(
                    f"{candidate.evidence_id}: missing tool receipt fields for verification"
                )
            else:
                verification_attempted = True
                try:
                    record_seed = EvidenceRecord(
                        evidence_id=candidate.evidence_id,
                        receipt_id=candidate.receipt_id,
                        work=candidate.work,
                        locus=candidate.locus,
                        source_url=candidate.source_url,
                        original_text=candidate.original_text,
                        original_text_iast=candidate.original_text_iast,
                        original_text_source=candidate.original_text_source,
                        original_text_license=candidate.original_text_license,
                        english_translation=candidate.english_translation,
                        translator=candidate.translator,
                        translation_license=candidate.translation_license,
                        translation_alignment=(
                            "verse" if candidate.translation_alignment == "verse" else None
                        ),
                        translation_status=candidate.translation_status,
                        speaker=candidate.speaker,
                        context=candidate.context,
                        interpretation=candidate.interpretation,
                        verification_status=candidate.verification_status,
                    )
                    verified = verify_evidence(
                        record_seed,
                        tool_receipt,
                        blob,
                    )
                    candidate = _script_evidence_from_record(
                        verified,
                        candidate.evidence_id,
                        narrative_role_hint=candidate.narrative_role_hint,
                        context=candidate.context,
                        interpretation=candidate.interpretation,
                    )
                    revalidated.append(candidate.evidence_id)
                except EvidenceRejected as exc:
                    revalidation_failures.append(
                        f"{candidate.evidence_id}/{candidate.receipt_id}: {exc}"
                    )
                    revalidation_rejected_evidence.append(
                        {
                            "evidence_id": candidate.evidence_id,
                            "receipt_id": candidate.receipt_id,
                            "locus": candidate.locus,
                            "reason": str(exc),
                        }
                    )
        if verification_attempted and candidate.evidence_id not in revalidated:
            continue
        key = _evidence_key(candidate)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        existing_ids.add(candidate.evidence_id)
        evidence_candidates.append(candidate)

    supplementary: list[SupplementaryPassage] = []
    supplementary_receipts: list[str] = []
    for row in evidence_document.get("supplementary_retrieved_passages") or []:
        speaker = row.get("speaker")
        speaker_name = speaker.get("speaker") if isinstance(speaker, dict) else None
        passage = SupplementaryPassage(
            receipt_id=str(row.get("receipt_id") or ""),
            locus=str(row.get("locus") or ""),
            work=str(row.get("work") or row.get("book") or ""),
            label=str(row.get("label") or ""),
            speaker=speaker_name if isinstance(speaker_name, str) else None,
            translation=str(row.get("translation") or "") or None,
            source_url=str(row.get("source_url") or "") or None,
            status=str(row.get("status") or "supplementary_unverified"),
        )
        supplementary.append(passage)
        supplementary_receipts.append(passage.receipt_id)

    promoted: list[str] = []
    if receipts and receipt_blobs:
        candidate_receipt_ids = list(dict.fromkeys(supplementary_receipts + sorted(receipts)))
        for receipt_id in candidate_receipt_ids:
            receipt = receipts.get(receipt_id)
            if receipt is None or receipt.tool_name != "get_verse":
                continue
            if not receipt.success or receipt.is_tool_error:
                continue
            if receipt_id in {row.receipt_id for row in evidence_candidates}:
                continue
            blob = receipt_blobs.get(receipt_id)
            tool_receipt = receipt.to_tool_receipt()
            if blob is None or tool_receipt is None:
                continue
            evidence_id = _next_evidence_id(existing_ids)
            try:
                verified = verify_evidence(
                    evidence_from_verse(evidence_id, tool_receipt, blob), tool_receipt, blob
                )
            except EvidenceRejected:
                continue
            candidate = _script_evidence_from_record(
                verified,
                evidence_id,
                narrative_role_hint="supplementary",
                context=None,
                interpretation=None,
            )
            key = _evidence_key(candidate)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            existing_ids.add(evidence_id)
            promoted.append(evidence_id)
            evidence_candidates.append(candidate)

    evidence_candidates = _rank_evidence(evidence_candidates, question_rows, handoff)
    if not evidence_candidates:
        raise ScriptwriterFailed(
            "No quote-eligible evidence remained after canonical receipt verification"
        )
    by_receipt = {row.receipt_id: row.evidence_id for row in evidence_candidates}
    support_map = _support_receipts_to_evidence(question_rows, by_receipt)
    claim_mappings = _map_claims_to_evidence(
        [row for row in handoff.get("claim_to_evidence") or [] if isinstance(row, dict)],
        by_receipt,
    )

    findings: list[ScriptFinding] = []
    for row in question_rows:
        qid = str(row.get("question_id") or "").strip()
        finding_text = _clean_finding_text("\n\n".join([str(x) for x in row.get("findings") or []]))
        if not qid or not finding_text:
            continue
        findings.append(
            ScriptFinding(
                question_id=qid,
                finding=finding_text,
                support_evidence_ids=sorted(support_map.get(qid, set())),
                source_receipt_ids=[
                    str((sup or {}).get("receipt_id") or "")
                    for sup in row.get("supports") or []
                    if str((sup or {}).get("receipt_id") or "").strip()
                ],
            )
        )

    graph_context = _merge_graph_context(
        [row for row in evidence_document.get("graph_context") or [] if isinstance(row, dict)],
        receipts,
        receipt_blobs,
    )
    question_text = str(
        handoff.get("original_question")
        or archive.get("original_question")
        or evidence_document.get("question")
        or handoff.get("topic")
        or archive.get("topic")
        or "Script from verified evidence"
    ).strip()
    topic_text = str(
        handoff.get("topic")
        or archive.get("topic")
        or question_text
        or "Verified scripture context"
    ).strip()
    angle_text = str(
        handoff.get("angle") or archive.get("angle") or "Evidence-grounded reflective explanation"
    ).strip()
    episode = EpisodeContext(
        question=question_text,
        topic=topic_text,
        angle=angle_text,
        target_seconds=int(target_seconds_override or handoff.get("target_seconds") or 90),
    )
    default_readiness = (
        "ready_for_scripting"
        if bool(evidence_document.get("sufficient"))
        else "partial_needs_review"
    )
    coverage = CoverageContext(
        readiness=str(handoff.get("readiness") or default_readiness),
        essential_missing_claims=[
            str(item) for item in handoff.get("essential_missing_claims") or [] if str(item).strip()
        ],
        known_nonessential_gaps=[
            str(item) for item in handoff.get("nonessential_gaps") or [] if str(item).strip()
        ],
    )
    provenance: dict[str, Any] = {
        "episode_id": str(evidence_document.get("episode_id") or ""),
        "source_run": str(evidence_document.get("source_run") or ""),
        "prompt_version": SCRIPTWRITER_PROMPT_VERSION,
        "source_target_seconds": int(handoff.get("target_seconds") or 0) or None,
        "effective_target_seconds": episode.target_seconds,
        "source_receipt_ids": sorted(by_receipt.keys()),
        "promoted_supplementary_evidence_ids": promoted,
        "revalidated_evidence_ids": revalidated,
        "revalidation_failures": revalidation_failures,
        "revalidation_rejected_evidence": revalidation_rejected_evidence,
        "selected_evidence_loci": [row.locus for row in evidence_candidates],
        "promoted_evidence_loci": [
            row.locus for row in evidence_candidates if row.evidence_id in promoted
        ],
    }
    return ScriptContext(
        episode=episode,
        evidence_candidates=evidence_candidates,
        supplementary_context=supplementary,
        research_findings=findings,
        claim_mappings=claim_mappings,
        graph_context=graph_context,
        coverage=coverage,
        provenance=provenance,
    )


def scriptwriter_messages(context: ScriptContext) -> list[Message]:
    payload = context.model_dump(mode="json")
    return [
        {"role": "system", "content": SCRIPTWRITER_SYSTEM},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def _repair_messages(
    base_messages: list[Message], previous_content: str, issues: list[str]
) -> list[Message]:
    details = "\n".join(f"- {item}" for item in issues[:8])
    return [
        *base_messages,
        {"role": "assistant", "content": previous_content},
        {
            "role": "user",
            "content": (
                "Revise only what is needed and return corrected JSON.\n"
                "Fix these issues exactly:\n"
                f"{details}"
            ),
        },
    ]


def _spoken_profile(draft: ScriptDraft, context: ScriptContext) -> dict[str, Any]:
    evidence_by_id = {row.evidence_id: row for row in context.evidence_candidates}
    words = 0
    pauses_seconds = 0.0
    visual_quote_hold_seconds = 0.0
    spoken_segments: list[dict[str, str]] = []
    seen_spoken_quotes: set[tuple[str, str]] = set()
    duplicate_spoken_quotes: list[dict[str, str]] = []
    for beat in draft.story_beats:
        spoken_segments.append(
            {"beat_id": beat.beat_id, "kind": "narration", "text": beat.narration}
        )
        words += len(WORD_RE.findall(beat.narration))
        pauses_seconds += beat.audio_intent.pause_after_ms / 1000.0
        reveal = beat.quote_reveal
        if reveal:
            if reveal.spoken_quote:
                ev = evidence_by_id.get(reveal.evidence_id)
                if ev:
                    if reveal.translation_excerpt_spec == "full":
                        spoken = ev.english_translation or ""
                    else:
                        spoken = reveal.translation_excerpt_spec.exact_substring
                    quote_key = (reveal.evidence_id, spoken.strip())
                    narration_text = beat.narration.strip()
                    narration_contains_spoken = bool(
                        spoken.strip() and spoken.strip() in narration_text
                    )
                    if spoken.strip() and quote_key not in seen_spoken_quotes:
                        seen_spoken_quotes.add(quote_key)
                        if not narration_contains_spoken:
                            spoken_segments.append(
                                {
                                    "beat_id": beat.beat_id,
                                    "kind": "spoken_quote",
                                    "text": spoken,
                                }
                            )
                            words += len(WORD_RE.findall(spoken))
                    elif spoken.strip():
                        duplicate_spoken_quotes.append(
                            {
                                "beat_id": beat.beat_id,
                                "evidence_id": reveal.evidence_id,
                            }
                        )
            else:
                visual_quote_hold_seconds += reveal.desired_hold_seconds
    speech_seconds = (words / 135.0) * 60.0
    total_seconds = speech_seconds + pauses_seconds + visual_quote_hold_seconds
    canonical_spoken_text = " ".join(
        segment["text"].strip() for segment in spoken_segments if segment["text"].strip()
    ).strip()
    return {
        "spoken_words": float(words),
        "speech_seconds_estimate": speech_seconds,
        "pause_seconds_estimate": pauses_seconds,
        "quote_hold_seconds_estimate": visual_quote_hold_seconds,
        "total_seconds_estimate": total_seconds,
        "speech_segments": spoken_segments,
        "canonical_spoken_text": canonical_spoken_text,
        "duplicate_spoken_quotes": duplicate_spoken_quotes,
    }


def _spoken_word_bounds(context: ScriptContext, profile: dict[str, Any]) -> tuple[int, int]:
    speech_budget_seconds = max(
        15.0,
        context.episode.target_seconds
        - float(profile["pause_seconds_estimate"])
        - float(profile["quote_hold_seconds_estimate"]),
    )
    expected_words_low = int(speech_budget_seconds * (125 / 60))
    expected_words_high = int(speech_budget_seconds * (145 / 60))
    return expected_words_low, expected_words_high


def validate_script_draft(draft: ScriptDraft, context: ScriptContext) -> list[ScriptIssue]:
    issues: list[ScriptIssue] = []
    evidence_by_id = {row.evidence_id: row for row in context.evidence_candidates}
    if draft.target_seconds != context.episode.target_seconds:
        issues.append(
            ScriptIssue(
                severity="fatal",
                code="target_seconds_mismatch",
                message=(
                    f"draft target_seconds {draft.target_seconds} must equal "
                    f"context target {context.episode.target_seconds}"
                ),
            )
        )
    if " ".join(draft.central_question.lower().split()) != " ".join(
        context.episode.question.lower().split()
    ):
        issues.append(
            ScriptIssue(
                severity="fatal",
                code="central_question_mismatch",
                message="draft central_question must match context episode question",
            )
        )
    # Keep new generation separate from archived/replayed scripts: this gate runs only
    # when validating a newly written draft, before hydration and human approval.
    opening = draft.story_beats[0]
    if opening.function != "hook":
        issues.append(
            ScriptIssue(
                severity="fatal",
                code="anticipation_hook_missing",
                message="B01 must be the anticipation hook, before any context or verse.",
            )
        )
    if (
        len(WORD_RE.findall(opening.narration)) > 18
        or opening.estimated_seconds > 9
        or opening.audio_intent.pause_after_ms > 500
    ):
        issues.append(
            ScriptIssue(
                severity="fatal",
                code="anticipation_hook_too_long",
                message="B01 must be at most 18 spoken words, 9 estimated seconds and 500ms pause.",
            )
        )
    if (
        opening.quote_reveal is not None
        or opening.narration_kind == "verified_quote"
        or any(mark in opening.narration for mark in ('"', "“", "”"))
    ):
        issues.append(
            ScriptIssue(
                severity="fatal",
                code="anticipation_hook_quote",
                message="B01 must use original narration, not quoted scripture or a quote reveal.",
            )
        )
    # A dilemma can be hypothetical. The later answer must actually have verified
    # support. Editorial faithfulness and whether it answers the hook remain
    # human-review judgments; IDs alone cannot establish semantic entailment.
    if not any(
        beat.narration_kind == "grounded_interpretation"
        and any(
            eid in evidence_by_id and evidence_by_id[eid].verification_status == "verified_quote"
            for eid in beat.support_evidence_ids
        )
        for beat in draft.story_beats[1:]
    ):
        issues.append(
            ScriptIssue(
                severity="fatal",
                code="anticipation_payoff_missing",
                message="Later beat must develop a grounded interpretation with verified support.",
            )
        )
    narration_requires_support = {"grounded_interpretation", "factual_statement"}
    claim_requires_support = {"grounded_interpretation", "factual_statement"}
    for beat in draft.story_beats:
        # Creative bridge/example narration is intentionally allowed without evidence IDs.
        # Grounded and factual assertions must remain evidence-backed.
        if beat.narration_kind in narration_requires_support and not beat.support_evidence_ids:
            issues.append(
                ScriptIssue(
                    severity="fatal",
                    code="narration_missing_support",
                    message=f"{beat.beat_id} has grounded/factual narration with no support IDs",
                )
            )
        for eid in beat.support_evidence_ids:
            if eid not in evidence_by_id:
                issues.append(
                    ScriptIssue(
                        severity="fatal",
                        code="unknown_support_evidence",
                        message=f"{beat.beat_id} references unknown support evidence {eid}",
                    )
                )
        if beat.narration_kind == "verified_quote" and beat.quote_reveal is None:
            issues.append(
                ScriptIssue(
                    severity="fatal",
                    code="quote_kind_missing_reveal",
                    message=f"{beat.beat_id} is verified_quote but has no quote_reveal",
                )
            )
        for claim in beat.claims:
            if claim.kind in claim_requires_support and not claim.support_evidence_ids:
                issues.append(
                    ScriptIssue(
                        severity="fatal",
                        code="claim_missing_support",
                        message=f"{beat.beat_id} claim '{claim.text}' has no support evidence IDs",
                    )
                )
            for eid in claim.support_evidence_ids:
                if eid not in evidence_by_id:
                    issues.append(
                        ScriptIssue(
                            severity="fatal",
                            code="claim_unknown_evidence",
                            message=f"{beat.beat_id} claim references unknown evidence {eid}",
                        )
                    )
        if beat.quote_reveal:
            q = beat.quote_reveal
            ev = evidence_by_id.get(q.evidence_id)
            if ev is None:
                issues.append(
                    ScriptIssue(
                        severity="fatal",
                        code="quote_unknown_evidence",
                        message=(
                            f"{beat.beat_id} quote_reveal references unknown evidence "
                            f"{q.evidence_id}"
                        ),
                    )
                )
                continue
            if ev.verification_status != "verified_quote":
                issues.append(
                    ScriptIssue(
                        severity="fatal",
                        code="quote_unverified_evidence",
                        message=(
                            f"{beat.beat_id} quote_reveal uses non-quote evidence {q.evidence_id}"
                        ),
                    )
                )
            if (
                q.display in {"english_only", "sanskrit_then_english"}
                and not ev.english_translation
            ):
                issues.append(
                    ScriptIssue(
                        severity="fatal",
                        code="quote_missing_translation",
                        message=f"{beat.beat_id} quote display needs English translation",
                    )
                )
            if q.display in {"sanskrit_only", "sanskrit_then_english"} and not ev.original_text:
                issues.append(
                    ScriptIssue(
                        severity="fatal",
                        code="quote_missing_sanskrit",
                        message=f"{beat.beat_id} quote display needs original text",
                    )
                )
            if isinstance(q.translation_excerpt_spec, QuoteExcerptSpec):
                translation = ev.english_translation or ""
                if q.translation_excerpt_spec.exact_substring not in translation:
                    issues.append(
                        ScriptIssue(
                            severity="fatal",
                            code="excerpt_not_exact_substring",
                            message=(
                                f"{beat.beat_id} excerpt is not an exact substring "
                                f"of {q.evidence_id}"
                            ),
                        )
                    )
            if q.spoken_quote and not ev.english_translation:
                issues.append(
                    ScriptIssue(
                        severity="fatal",
                        code="spoken_quote_missing_translation",
                        message=f"{beat.beat_id} spoken quote needs a verified translation",
                    )
                )
            if q.spoken_quote and ev.english_translation:
                spoken_text = (
                    ev.english_translation
                    if q.translation_excerpt_spec == "full"
                    else q.translation_excerpt_spec.exact_substring
                )
                narration_has_direct_quote = any(ch in beat.narration for ch in ['"', "“", "”"])
                if (
                    narration_has_direct_quote
                    and spoken_text.strip()
                    and spoken_text.strip() not in beat.narration
                ):
                    issues.append(
                        ScriptIssue(
                            severity="fatal",
                            code="spoken_quote_not_verbatim_in_narration",
                            message=(
                                f"{beat.beat_id} includes a direct quote in narration that does "
                                "not match the verified spoken quote text"
                            ),
                        )
                    )
            if not (ev.source_url and ev.translation_license):
                issues.append(
                    ScriptIssue(
                        severity="fatal",
                        code="quote_missing_attribution",
                        message=(
                            f"{beat.beat_id} quote evidence {q.evidence_id} missing attribution"
                        ),
                    )
                )

    profile = _spoken_profile(draft, context)
    expected_words_low, expected_words_high = _spoken_word_bounds(context, profile)
    if (
        profile["spoken_words"] < expected_words_low
        or profile["spoken_words"] > expected_words_high
    ):
        issues.append(
            ScriptIssue(
                severity="warning",
                code="spoken_words_outside_target_window",
                message=(
                    f"spoken words {int(profile['spoken_words'])} outside "
                    f"{expected_words_low}-{expected_words_high} for target "
                    f"{context.episode.target_seconds}s"
                ),
            )
        )
    lower = context.episode.target_seconds * (60 / 90)
    upper = context.episode.target_seconds * (120 / 90)
    if profile["total_seconds_estimate"] < lower or profile["total_seconds_estimate"] > upper:
        issues.append(
            ScriptIssue(
                severity="warning",
                code="duration_outside_target_window",
                message=(
                    f"estimated total duration {profile['total_seconds_estimate']:.1f}s is outside "
                    f"{lower:.1f}-{upper:.1f}s for target {context.episode.target_seconds}s"
                ),
            )
        )
    if profile["total_seconds_estimate"] > 180.0:
        issues.append(
            ScriptIssue(
                severity="warning",
                code="duration_requires_human_review",
                message=("estimated total duration exceeds ~180s; keep for human editorial review"),
            )
        )
    if profile["duplicate_spoken_quotes"]:
        issues.append(
            ScriptIssue(
                severity="warning",
                code="duplicate_spoken_quote_removed",
                message="duplicate spoken quotes were deduplicated in canonical spoken narration",
            )
        )
    if context.coverage.essential_missing_claims:
        missing = [
            gap for gap in context.coverage.essential_missing_claims if gap not in draft.open_gaps
        ]
        if missing:
            issues.append(
                ScriptIssue(
                    severity="fatal",
                    code="essential_gap_not_reported",
                    message=f"draft must report unresolved essential gaps: {missing}",
                )
            )
    return issues


def hydrate_script_quotes(draft: ScriptDraft, context: ScriptContext) -> dict[str, Any]:
    evidence_by_id = {row.evidence_id: row for row in context.evidence_candidates}
    payload = draft.model_dump(mode="json")
    seen_spoken_quotes: set[tuple[str, str]] = set()
    for beat in payload["story_beats"]:
        reveal = beat.get("quote_reveal")
        if not reveal:
            continue
        evidence_id = reveal["evidence_id"]
        row = evidence_by_id[evidence_id]
        excerpt = reveal["translation_excerpt_spec"]
        if excerpt == "full":
            english_excerpt = row.english_translation
        else:
            english_excerpt = excerpt["exact_substring"]
        spoken_quote_text = None
        spoken_quote_deduplicated = False
        if reveal.get("spoken_quote"):
            key = (evidence_id, (english_excerpt or "").strip())
            narration_text = str(beat.get("narration") or "")
            narration_contains_spoken = bool(key[1] and key[1] in narration_text)
            if key[1] and key not in seen_spoken_quotes:
                seen_spoken_quotes.add(key)
                if not narration_contains_spoken:
                    spoken_quote_text = english_excerpt
                else:
                    spoken_quote_deduplicated = True
            elif key[1]:
                spoken_quote_deduplicated = True
        beat["hydrated_quote"] = {
            "evidence_id": evidence_id,
            "receipt_id": row.receipt_id,
            "work": row.work,
            "locus": row.locus,
            "speaker": row.speaker,
            "original_text": row.original_text,
            "original_text_iast": row.original_text_iast,
            "english_translation": row.english_translation,
            "english_excerpt": english_excerpt,
            "spoken_quote_text": spoken_quote_text,
            "spoken_quote_deduplicated": spoken_quote_deduplicated,
            "translator": row.translator,
            "translation_alignment": row.translation_alignment,
            "translation_status": row.translation_status,
            "source_url": row.source_url,
            "translation_license": row.translation_license,
            "original_text_source": row.original_text_source,
            "original_text_license": row.original_text_license,
        }
    spoken_profile = _spoken_profile(draft, context)
    payload["canonical_spoken_sequence"] = {
        "segments": spoken_profile["speech_segments"],
        "spoken_text": spoken_profile["canonical_spoken_text"],
        "spoken_words_estimate": int(spoken_profile["spoken_words"]),
        "speech_seconds_estimate": spoken_profile["speech_seconds_estimate"],
        "pause_seconds_estimate": spoken_profile["pause_seconds_estimate"],
        "quote_hold_seconds_estimate": spoken_profile["quote_hold_seconds_estimate"],
        "total_seconds_estimate": spoken_profile["total_seconds_estimate"],
    }
    return payload


def render_script_markdown(hydrated_script: dict[str, Any], context: ScriptContext) -> str:
    canonical = hydrated_script.get("canonical_spoken_sequence")
    if isinstance(canonical, dict):
        words = int(canonical.get("spoken_words_estimate") or 0)
        total_seconds = float(canonical.get("total_seconds_estimate") or 0.0)
    else:
        words = 0
        pauses_seconds = 0.0
        quote_hold_seconds = 0.0
        for beat in hydrated_script.get("story_beats", []):
            if not isinstance(beat, dict):
                continue
            words += len(WORD_RE.findall(str(beat.get("narration") or "")))
            audio = beat.get("audio_intent") or {}
            pauses_seconds += float(audio.get("pause_after_ms") or 0) / 1000.0
            reveal = beat.get("quote_reveal") or {}
            if not reveal:
                continue
            if reveal.get("spoken_quote"):
                hydrated = beat.get("hydrated_quote") or {}
                quote_text = hydrated.get("spoken_quote_text")
                if isinstance(quote_text, str):
                    words += len(WORD_RE.findall(quote_text))
            else:
                quote_hold_seconds += float(reveal.get("desired_hold_seconds") or 0)
        speech_seconds = (words / 135.0) * 60.0
        total_seconds = speech_seconds + pauses_seconds + quote_hold_seconds
    lines = [
        f"# {hydrated_script['title']}",
        "",
        f"- Central question: {hydrated_script['central_question']}",
        f"- Through-line: {hydrated_script['through_line']}",
        f"- Target seconds: {hydrated_script['target_seconds']}",
        f"- Spoken words (estimated): {int(words)}",
        f"- Duration estimate: {total_seconds:.1f}s",
        f"- Readiness: {hydrated_script['readiness']}",
        "",
    ]
    for beat in hydrated_script["story_beats"]:
        lines.extend(
            [
                f"## {beat['beat_id']} · {beat['function']}",
                "",
                f"**Purpose:** {beat['purpose']}",
                "",
                f"**Narration ({beat['narration_kind']}):** {beat['narration']}",
                "",
                f"**Estimated seconds:** {beat['estimated_seconds']}",
                "**Support evidence IDs:** "
                f"{', '.join(beat.get('support_evidence_ids') or []) or 'None'}",
                "",
                "**Visual intent:** "
                f"{beat['visual_intent']['family']} — "
                f"{beat['visual_intent']['description']}",
                "**Audio intent:** "
                f"{beat['audio_intent']['delivery']}; "
                f"pause {beat['audio_intent']['pause_after_ms']}ms",
            ]
        )
        if beat.get("claims"):
            lines.append("")
            lines.append("**Claims:**")
            for claim in beat["claims"]:
                supports = ", ".join(claim.get("support_evidence_ids") or [])
                lines.append(f"- ({claim['kind']}) {claim['text']} [{supports}]")
        quote = beat.get("hydrated_quote")
        if quote:
            lines.extend(
                [
                    "",
                    "**Quote source:** "
                    f"{quote['work']} {quote['locus']} "
                    f"({quote['evidence_id']} / {quote['receipt_id']})",
                    "**Translator/licence:** "
                    f"{quote.get('translator') or 'N/A'} · "
                    f"{quote.get('translation_license') or 'N/A'}",
                    f"**Source URL:** {quote.get('source_url') or 'N/A'}",
                    "",
                    f"**Sanskrit:** {quote.get('original_text') or ''}",
                    "",
                    "**English:** "
                    f"{quote.get('english_excerpt') or quote.get('english_translation') or ''}",
                ]
            )
        lines.append("")
    if hydrated_script.get("open_gaps"):
        lines.append("## Open gaps")
        lines.append("")
        for gap in hydrated_script["open_gaps"]:
            lines.append(f"- {gap}")
        lines.append("")
    if hydrated_script.get("editorial_notes"):
        lines.append("## Editorial notes")
        lines.append("")
        lines.append(hydrated_script["editorial_notes"])
        lines.append("")
    return "\n".join(lines).strip() + "\n"


async def persist_scriptwriter_result(
    store: ArtifactStore,
    episode_id: str,
    revision: int,
    attempt: int,
    result: ScriptwriterResult,
    *,
    run_metadata: dict[str, Any] | None = None,
) -> dict[str, str]:
    prefix = ("attempts", f"script-{attempt:02d}")
    written_at = datetime.now(UTC).isoformat(timespec="seconds")
    context_key = revision_key(episode_id, revision, *prefix, "script_context.json")
    script_key = revision_key(episode_id, revision, *prefix, "script.json")
    markdown_key = revision_key(episode_id, revision, *prefix, "script.md")
    report_key = revision_key(episode_id, revision, *prefix, "script_report.json")
    attempts_key = revision_key(episode_id, revision, *prefix, "script_attempts.json")
    await put_json(store, context_key, result.context.model_dump(mode="json"))
    await put_json(store, script_key, result.hydrated_script)
    await store.put_bytes(
        markdown_key,
        render_script_markdown(result.hydrated_script, result.context).encode("utf-8"),
        content_type="text/markdown",
    )
    await put_json(store, attempts_key, {"attempts": result.attempt_records})
    profile = _spoken_profile(result.draft, result.context)
    await put_json(
        store,
        report_key,
        {
            "written_at": written_at,
            "prompt_version": SCRIPTWRITER_PROMPT_VERSION,
            "schema_version": SCRIPTWRITER_SCHEMA_VERSION,
            "attempts": result.attempts,
            "llm_usage": vars(result.usage),
            "provider": result.provider_name,
            "model": result.model_name,
            "issues": [item.model_dump(mode="json") for item in result.issues],
            "target_seconds": result.context.episode.target_seconds,
            "spoken_words_estimate": int(profile["spoken_words"]),
            "speech_seconds_estimate": profile["speech_seconds_estimate"],
            "pause_seconds_estimate": profile["pause_seconds_estimate"],
            "quote_hold_seconds_estimate": profile["quote_hold_seconds_estimate"],
            "total_seconds_estimate": profile["total_seconds_estimate"],
            "coverage_readiness": result.context.coverage.readiness,
            "essential_missing_claims": result.context.coverage.essential_missing_claims,
            "provenance": result.context.provenance,
            "run_metadata": run_metadata or {},
        },
    )
    return {
        "script_context": context_key,
        "script_json": script_key,
        "script_markdown": markdown_key,
        "script_report": report_key,
        "script_attempts": attempts_key,
    }
