"""M3 scriptwriter: curate M2 evidence into a grounded narration draft with story beats."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.providers.azure_llm import LanguageModel, Message, Usage, strict_json_schema
from backend.storage.interface import ArtifactStore, put_json, revision_key

SCRIPTWRITER_SYSTEM = """You write original, reflective English video essays about Indian \
philosophy for curious beginners. Produce one coherent narration with ordered semantic story beats.

Use only the provided episode context and verified evidence IDs. Do not invent verse wording,
scripture addresses, speakers, translations, facts or citations. If evidence is insufficient for
an essential claim, report the gap clearly rather than guessing.

Write an essay, not a list. Use one central tension, natural transitions, and clear beginner
language. Verse reveals are deliberate beats: request them by evidence ID and exact/full excerpt
spec only. Interpretations are not quotations.

Output strict JSON that matches the schema exactly."""


class ScriptwriterFailed(Exception):
    """Scriptwriter could not produce a valid grounded draft."""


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
    narrative_role_hint: str = Field(default="supporting", min_length=3, max_length=80)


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
    support_evidence_ids: list[str] = Field(default_factory=list, max_length=12)
    source_receipt_ids: list[str] = Field(default_factory=list, max_length=12)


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
    essential_missing_claims: list[str] = Field(default_factory=list, max_length=16)
    known_nonessential_gaps: list[str] = Field(default_factory=list, max_length=16)


class ScriptContext(_StrictModel):
    episode: EpisodeContext
    evidence_candidates: list[ScriptEvidence] = Field(min_length=1, max_length=64)
    supplementary_context: list[SupplementaryPassage] = Field(default_factory=list, max_length=64)
    research_findings: list[ScriptFinding] = Field(default_factory=list, max_length=32)
    graph_context: list[GraphContextItem] = Field(default_factory=list, max_length=64)
    coverage: CoverageContext
    provenance: dict[str, str] = Field(default_factory=dict)

    @field_validator("evidence_candidates")
    @classmethod
    def _unique_evidence_ids(cls, value: list[ScriptEvidence]) -> list[ScriptEvidence]:
        ids = [row.evidence_id for row in value]
        if len(ids) != len(set(ids)):
            raise ValueError("evidence_candidates must have unique evidence_id values")
        return value


class BeatClaim(_StrictModel):
    text: str = Field(min_length=3, max_length=500)
    support_evidence_ids: list[str] = Field(default_factory=list, max_length=12)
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
    support_evidence_ids: list[str] = Field(default_factory=list, max_length=12)
    claims: list[BeatClaim] = Field(default_factory=list, max_length=8)
    quote_reveal: QuoteReveal | None = None
    visual_intent: VisualIntent
    audio_intent: AudioIntent
    estimated_seconds: int = Field(ge=3, le=40)


class ScriptDraft(_StrictModel):
    schema_version: Literal["1"] = "1"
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


class Scriptwriter:
    def __init__(
        self,
        llm: LanguageModel,
        *,
        max_attempts: int = 3,
        max_output_tokens: int = 4_000,
    ) -> None:
        self._llm = llm
        self._max_attempts = max(1, max_attempts)
        self._max_output_tokens = max_output_tokens

    async def write(self, context: ScriptContext) -> ScriptwriterResult:
        usage = Usage()
        messages = scriptwriter_messages(context)
        schema = ("scriptwriter_draft", strict_json_schema(ScriptDraft))
        parse_error = "no response"
        for attempt in range(1, self._max_attempts + 1):
            response = await self._llm.complete(
                messages, response_schema=schema, max_output_tokens=self._max_output_tokens
            )
            usage.add(response.usage)
            try:
                draft = ScriptDraft.model_validate_json(response.content or "")
            except Exception as exc:  # noqa: BLE001
                parse_error = f"schema parse failed: {exc}"
                messages = _repair_messages(messages, response.content or "", [parse_error])
                continue
            issues = validate_script_draft(draft, context)
            fatals = [item for item in issues if item.severity == "fatal"]
            if not fatals:
                hydrated = hydrate_script_quotes(draft, context)
                return ScriptwriterResult(
                    context=context,
                    draft=draft,
                    hydrated_script=hydrated,
                    issues=issues,
                    usage=usage,
                    attempts=attempt,
                )
            if attempt >= self._max_attempts:
                break
            messages = _repair_messages(
                messages, response.content or "", [i.message for i in fatals]
            )
        raise ScriptwriterFailed(
            f"Scriptwriter did not produce a valid grounded draft: {parse_error}"
        )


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


def prepare_script_context(evidence_document: dict[str, Any]) -> ScriptContext:
    handoff = evidence_document.get("scriptwriter_handoff") or {}
    question_rows = list(handoff.get("questions") or [])
    evidence_rows = list(evidence_document.get("evidence") or [])
    if not evidence_rows:
        raise ScriptwriterFailed("No verified evidence available for scriptwriter")
    evidence = [ScriptEvidence.model_validate(row) for row in evidence_rows]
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
        scored.append((score, row))
    scored.sort(key=lambda item: (-item[0], item[1].evidence_id))
    evidence_candidates = [row for _, row in scored]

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

    supplementary: list[SupplementaryPassage] = []
    for row in evidence_document.get("supplementary_retrieved_passages") or []:
        speaker = row.get("speaker")
        speaker_name = speaker.get("speaker") if isinstance(speaker, dict) else None
        supplementary.append(
            SupplementaryPassage(
                receipt_id=str(row.get("receipt_id") or ""),
                locus=str(row.get("locus") or ""),
                work=str(row.get("work") or row.get("book") or ""),
                label=str(row.get("label") or ""),
                speaker=speaker_name if isinstance(speaker_name, str) else None,
                translation=str(row.get("translation") or "") or None,
                source_url=str(row.get("source_url") or "") or None,
                status=str(row.get("status") or "supplementary_unverified"),
            )
        )

    graph_context = [
        GraphContextItem.model_validate(row) for row in evidence_document.get("graph_context") or []
    ]

    episode = EpisodeContext(
        question=str(handoff.get("original_question") or handoff.get("topic") or "").strip(),
        topic=str(handoff.get("topic") or "").strip(),
        angle=str(handoff.get("angle") or "").strip(),
        target_seconds=int(handoff.get("target_seconds") or 75),
    )
    coverage = CoverageContext(
        readiness=str(handoff.get("readiness") or "partial_needs_review"),
        essential_missing_claims=[
            str(item) for item in handoff.get("essential_missing_claims") or [] if str(item).strip()
        ],
        known_nonessential_gaps=[
            str(item) for item in handoff.get("nonessential_gaps") or [] if str(item).strip()
        ],
    )
    provenance = {
        "episode_id": str(evidence_document.get("episode_id") or ""),
        "source_run": str(evidence_document.get("source_run") or ""),
    }
    return ScriptContext(
        episode=episode,
        evidence_candidates=evidence_candidates,
        supplementary_context=supplementary,
        research_findings=findings,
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
    messages: list[Message], previous_content: str, issues: list[str]
) -> list[Message]:
    details = "\n".join(f"- {item}" for item in issues[:8])
    return [
        *messages,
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


def validate_script_draft(draft: ScriptDraft, context: ScriptContext) -> list[ScriptIssue]:
    issues: list[ScriptIssue] = []
    evidence_by_id = {row.evidence_id: row for row in context.evidence_candidates}
    for beat in draft.story_beats:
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
            if (
                claim.kind in {"grounded_interpretation", "factual_statement"}
                and not claim.support_evidence_ids
            ):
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

    total_seconds = sum(beat.estimated_seconds for beat in draft.story_beats)
    lower = int(context.episode.target_seconds * 0.85)
    upper = int(context.episode.target_seconds * 1.15)
    if total_seconds < lower or total_seconds > upper:
        issues.append(
            ScriptIssue(
                severity="warning",
                code="duration_outside_target_window",
                message=(
                    f"estimated story beat duration {total_seconds}s is outside "
                    f"{lower}-{upper}s for target {context.episode.target_seconds}s"
                ),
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
        beat["hydrated_quote"] = {
            "evidence_id": evidence_id,
            "work": row.work,
            "locus": row.locus,
            "speaker": row.speaker,
            "original_text": row.original_text,
            "original_text_iast": row.original_text_iast,
            "english_translation": row.english_translation,
            "english_excerpt": english_excerpt,
            "translator": row.translator,
            "translation_status": row.translation_status,
            "source_url": row.source_url,
            "translation_license": row.translation_license,
            "original_text_source": row.original_text_source,
            "original_text_license": row.original_text_license,
        }
    return payload


def render_script_markdown(hydrated_script: dict[str, Any]) -> str:
    lines = [
        f"# {hydrated_script['title']}",
        "",
        f"- Central question: {hydrated_script['central_question']}",
        f"- Through-line: {hydrated_script['through_line']}",
        f"- Target seconds: {hydrated_script['target_seconds']}",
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
                f"**Narration:** {beat['narration']}",
                "",
                f"**Estimated seconds:** {beat['estimated_seconds']}",
            ]
        )
        quote = beat.get("hydrated_quote")
        if quote:
            lines.extend(
                [
                    "",
                    f"**Quote source:** {quote['work']} {quote['locus']}",
                    "",
                    "**Quote (English):** "
                    f"{quote.get('english_excerpt') or quote.get('english_translation') or ''}",
                ]
            )
        lines.append("")
    if hydrated_script.get("open_gaps"):
        lines.append("## Open gaps")
        lines.append("")
        for gap in hydrated_script["open_gaps"]:
            lines.append(f"- {gap}")
    return "\n".join(lines).strip() + "\n"


async def persist_scriptwriter_result(
    store: ArtifactStore,
    episode_id: str,
    revision: int,
    attempt: int,
    result: ScriptwriterResult,
) -> dict[str, str]:
    prefix = ("attempts", f"script-{attempt:02d}")
    written_at = datetime.now(UTC).isoformat(timespec="seconds")
    context_key = revision_key(episode_id, revision, *prefix, "script_context.json")
    script_key = revision_key(episode_id, revision, *prefix, "script.json")
    markdown_key = revision_key(episode_id, revision, *prefix, "script.md")
    report_key = revision_key(episode_id, revision, *prefix, "script_report.json")
    await put_json(store, context_key, result.context.model_dump(mode="json"))
    await put_json(store, script_key, result.hydrated_script)
    await store.put_bytes(
        markdown_key,
        render_script_markdown(result.hydrated_script).encode("utf-8"),
        content_type="text/markdown",
    )
    await put_json(
        store,
        report_key,
        {
            "written_at": written_at,
            "attempts": result.attempts,
            "llm_usage": vars(result.usage),
            "issues": [item.model_dump(mode="json") for item in result.issues],
            "target_seconds": result.context.episode.target_seconds,
            "estimated_seconds": sum(
                int(beat["estimated_seconds"]) for beat in result.hydrated_script["story_beats"]
            ),
            "coverage_readiness": result.context.coverage.readiness,
        },
    )
    return {
        "script_context": context_key,
        "script_json": script_key,
        "script_markdown": markdown_key,
        "script_report": report_key,
    }
