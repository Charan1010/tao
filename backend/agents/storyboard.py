"""M4 storyboard planner: director LLM + deterministic adapter, validation and hydration."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.providers.azure_llm import LanguageModel, Message, Usage, strict_json_schema
from backend.storage.interface import ArtifactStore, put_json, revision_key

STORYBOARD_PROMPT_VERSION = "tao-m4-director-runtime-prompt-anticipation-v2"
STORYBOARD_DRAFT_SCHEMA_VERSION = "1"
_PROMPT_PATH = (
    Path(__file__).resolve().parents[2] / "docs" / "Tao_M4" / "04_Storyboard_Runtime_Prompt.md"
)
_SCHEMA_PATH = (
    Path(__file__).resolve().parents[2] / "docs" / "Tao_M4" / "05_Storyboard_Draft_Schema.json"
)
WORD_RE = re.compile(r"[^\W_]+(?:[-'][^\W_]+)*", re.UNICODE)
_SENTENCE_BOUNDARY = re.compile(r"[.!?:]")
_DECIMAL_RE = re.compile(r"\d\.\d")
_URL_RE = re.compile(r"https?://|www\.", re.IGNORECASE)
_ASSET_ID_LOOSE_RE = re.compile(r"^A(\d{1,3})$")
_CLAUSE_BOUNDARY_RE = re.compile(r"[,;:—–-]")
_CLAUSE_WORD_RE = re.compile(
    r"\b(and|but|while|yet|so|because|which|that|whereas)\b", re.IGNORECASE
)
_TEXT_REQUEST_PATTERNS = [
    re.compile(r"\b(legible|readable|visible)\s+(text|writing|letters?|lettering|script)\b", re.I),
    re.compile(
        r"\b(sanskrit|devanagari|english)\s+(verse|text|writing|lettering|calligraphy|script|translation)\b",
        re.I,
    ),
    re.compile(r"\b(gold|golden)\s+(lettering|text|script)\b", re.I),
    re.compile(r"\b(calligraphy|inscription|caption|subtitle)\b", re.I),
    re.compile(r"\bwritten\s+(sanskrit|english|verse|text)\b", re.I),
]
_TEXT_PROHIBITION_RE = re.compile(
    r"\b(no|without|avoid|exclude|non[-\s]?legible|do not|don't)\b", re.IGNORECASE
)
_STRONG_TEXT_FREE_RE = re.compile(
    r"\b(text[-\s]?free|no legible text|blank of any legible writing|"
    r"blank of any .* text|without legible writing)\b",
    re.IGNORECASE,
)


def _load_runtime_prompt() -> str:
    prompt = _PROMPT_PATH.read_text(encoding="utf-8")
    if not prompt.strip():
        raise RuntimeError(f"Storyboard prompt is empty: {_PROMPT_PATH}")
    return prompt


def _load_schema_doc() -> dict[str, Any]:
    loaded = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise RuntimeError(f"Storyboard draft schema must be a JSON object: {_SCHEMA_PATH}")
    return loaded


STORYBOARD_SYSTEM = _load_runtime_prompt()
STORYBOARD_DRAFT_SCHEMA = _load_schema_doc()


class StoryboardFailed(Exception):
    """Storyboard planner could not produce a valid draft."""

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


class StoryboardIssue(_StrictModel):
    severity: Literal["fatal", "warning"]
    code: str
    message: str


class StoryboardProfile(_StrictModel):
    aspect_ratio: Literal["9:16", "16:9"] = "9:16"
    width: int
    height: int
    max_short_duration_seconds: int = 180


class StoryboardQuoteContext(_StrictModel):
    beat_id: str = Field(pattern=r"^B\d{2}$")
    evidence_id: str = Field(pattern=r"^E\d{2,3}$")
    display_mode: Literal["sanskrit_then_english", "english_only", "sanskrit_only"]
    spoken_quote: bool
    desired_hold_seconds: int = Field(ge=0, le=60)
    hydrated_quote: dict[str, Any]


class StoryboardBeatContext(_StrictModel):
    beat_id: str = Field(pattern=r"^B\d{2}$")
    narration: str
    function: str | None = None
    purpose: str | None = None
    visual_intent: dict[str, Any]
    audio_intent: dict[str, Any]
    quote_reveal: StoryboardQuoteContext | None = None


class StoryboardTimingUnit(_StrictModel):
    unit_id: str = Field(pattern=r"^U\d{3}$")
    beat_id: str = Field(pattern=r"^B\d{2}$")
    kind: Literal["narration", "spoken_quote"]
    parent_segment_index: int = Field(ge=0)
    start_char: int = Field(ge=0)
    end_char: int = Field(ge=0)
    text: str
    word_count: int = Field(ge=0)
    speech_seconds_estimate: float = Field(ge=0.0)


class StoryboardContext(_StrictModel):
    schema_version: Literal["1"] = "1"
    profile: StoryboardProfile
    source: dict[str, Any]
    timing: dict[str, float]
    units: list[StoryboardTimingUnit] = Field(min_length=1, max_length=400)
    beats: list[StoryboardBeatContext] = Field(min_length=1, max_length=64)
    canonical_spoken_sequence: dict[str, Any]

    @model_validator(mode="after")
    def _unique_units(self) -> StoryboardContext:
        ids = [row.unit_id for row in self.units]
        if len(ids) != len(set(ids)):
            raise ValueError("timing units must have unique unit_id values")
        return self


class DraftTreatment(_StrictModel):
    concept: str = Field(min_length=1)
    palette: str = Field(min_length=1, max_length=240)
    lighting: str = Field(min_length=1, max_length=300)
    continuity: str = Field(min_length=1, max_length=700)
    mood: str = Field(min_length=1, max_length=250)
    soundscape: str = Field(min_length=1, max_length=400)


class DraftAsset(_StrictModel):
    asset_id: str = Field(pattern=r"^A[0-9]{3}$")
    image_prompt: str = Field(min_length=1, max_length=1800)
    continuity_note: str = Field(min_length=1, max_length=400)


class DraftAudioIntent(_StrictModel):
    delivery: str = Field(min_length=1, max_length=200)
    ambience: str = Field(min_length=1, max_length=200)
    music: str = Field(min_length=1, max_length=200)


class DraftVerseOverlay(_StrictModel):
    evidence_id: str = Field(pattern=r"^E[0-9]{2,3}$")
    display_mode: Literal["sanskrit_then_english", "english_only", "sanskrit_only"]
    layout: Literal["dark_card", "darkened_background", "sequential_cards"]
    reading_intent: str = Field(min_length=1, max_length=300)


class DraftShot(_StrictModel):
    shot_id: str = Field(pattern=r"^S[0-9]{3}$")
    unit_ids: list[str] = Field(min_length=1, max_length=64)
    visual_role: Literal[
        "human_dilemma",
        "context",
        "verse_card",
        "reflection",
        "metaphor",
        "application",
        "closing",
    ]
    asset_id: str | None = Field(default=None, pattern=r"^A[0-9]{3}$")
    framing: str = Field(min_length=1, max_length=400)
    motion: Literal[
        "static",
        "slow_push",
        "slow_pull",
        "slow_pan_left",
        "slow_pan_right",
        "slow_pan_up",
        "slow_pan_down",
    ]
    transition: Literal["cut", "dissolve", "fade_in", "fade_out"]
    audio_intent: DraftAudioIntent
    verse_overlay: DraftVerseOverlay | None = None
    extra_hold_seconds: float = Field(ge=0.0, le=15.0)
    hold_reason: str | None = Field(default=None, min_length=1, max_length=300)

    @model_validator(mode="after")
    def _hold_reason_required_with_extra(self) -> DraftShot:
        if self.extra_hold_seconds > 0.0 and not self.hold_reason:
            raise ValueError("hold_reason is required when extra_hold_seconds is greater than zero")
        if self.extra_hold_seconds == 0.0 and self.hold_reason is not None:
            raise ValueError("hold_reason must be null when extra_hold_seconds is zero")
        return self


class StoryboardDraft(_StrictModel):
    schema_version: Literal["1"] = "1"
    aspect_ratio: Literal["9:16", "16:9"]
    treatment: DraftTreatment
    assets: list[DraftAsset] = Field(default_factory=list, max_length=48)
    shots: list[DraftShot] = Field(min_length=1, max_length=64)
    editorial_notes: list[str] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def _unique_ids(self) -> StoryboardDraft:
        shot_ids = [row.shot_id for row in self.shots]
        if len(shot_ids) != len(set(shot_ids)):
            raise ValueError("shot IDs must be unique")
        asset_ids = [row.asset_id for row in self.assets]
        if len(asset_ids) != len(set(asset_ids)):
            raise ValueError("asset IDs must be unique")
        return self


@dataclass
class StoryboardResult:
    context: StoryboardContext
    draft: StoryboardDraft
    storyboard: dict[str, Any]
    issues: list[StoryboardIssue]
    usage: Usage = field(default_factory=Usage)
    attempts: int = 0
    attempt_records: list[dict[str, Any]] = field(default_factory=list)
    model_name: str | None = None
    provider_name: str | None = None


class StoryboardPlanner:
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

    async def create(self, context: StoryboardContext) -> StoryboardResult:
        usage = Usage()
        base_messages = storyboard_messages(context)
        messages = list(base_messages)
        schema = ("storyboard_draft", strict_json_schema(StoryboardDraft))
        last_error = "no response"
        attempt_records: list[dict[str, Any]] = []
        for attempt in range(1, self._max_attempts + 1):
            response = await self._llm.complete(
                messages, response_schema=schema, max_output_tokens=self._max_output_tokens
            )
            usage.add(response.usage)
            raw_content = response.content or ""
            parse_failure: str | None = None
            issues: list[StoryboardIssue] = []
            draft: StoryboardDraft | None = None
            shot_ids_normalized = False
            asset_ids_normalized = False
            verse_card_assets_normalized = False
            hold_reason_normalized = False
            try:
                payload = json.loads(raw_content)
                if not isinstance(payload, dict):
                    raise ValueError("model output must be a JSON object")
                shot_ids_normalized = _assign_sequential_shot_ids(payload)
                asset_ids_normalized = _normalize_asset_ids(payload)
                verse_card_assets_normalized = _normalize_pure_verse_cards(payload)
                hold_reason_normalized = _normalize_hold_reason(payload)
                draft = StoryboardDraft.model_validate(payload)
                issues = validate_storyboard_draft(draft, context)
            except Exception as exc:  # noqa: BLE001
                parse_failure = str(exc)
                last_error = f"schema parse failed: {exc}"
            fatals = [item for item in issues if item.severity == "fatal"]
            if fatals:
                last_error = "; ".join(item.message for item in fatals)
            attempt_records.append(
                {
                    "attempt": attempt,
                    "parse_failure": parse_failure,
                    "shot_ids_normalized": shot_ids_normalized,
                    "asset_ids_normalized": asset_ids_normalized,
                    "verse_card_assets_normalized": verse_card_assets_normalized,
                    "hold_reason_normalized": hold_reason_normalized,
                    "fatal_issues": [i.model_dump(mode="json") for i in fatals],
                    "all_issues": [i.model_dump(mode="json") for i in issues],
                    "raw_output": raw_content,
                }
            )
            if draft is not None and not fatals:
                hydrated = hydrate_storyboard(draft, context, issues=issues)
                return StoryboardResult(
                    context=context,
                    draft=draft,
                    storyboard=hydrated,
                    issues=issues,
                    usage=usage,
                    attempts=attempt,
                    attempt_records=attempt_records,
                    model_name=_model_name(self._llm),
                    provider_name=_provider_name(self._llm),
                )
            if attempt >= self._max_attempts:
                break
            repair_issues = [last_error] if parse_failure else [item.message for item in fatals]
            messages = _repair_messages(base_messages, raw_content, repair_issues)
        raise StoryboardFailed(
            f"Storyboard planner did not produce a valid draft: {last_error}",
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


def _assign_sequential_shot_ids(payload: dict[str, Any]) -> bool:
    shots = payload.get("shots")
    if not isinstance(shots, list):
        return False
    changed = False
    for idx, shot in enumerate(shots, start=1):
        if not isinstance(shot, dict):
            continue
        expected = f"S{idx:03d}"
        if shot.get("shot_id") != expected:
            shot["shot_id"] = expected
            changed = True
    return changed


def _normalize_asset_ids(payload: dict[str, Any]) -> bool:
    assets = payload.get("assets")
    shots = payload.get("shots")
    if not isinstance(assets, list):
        return False
    if not isinstance(shots, list):
        return False
    mapping: dict[str, str] = {}
    seen_targets: dict[str, str] = {}
    changed = False
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        raw_asset_id = asset.get("asset_id")
        if not isinstance(raw_asset_id, str):
            continue
        match = _ASSET_ID_LOOSE_RE.fullmatch(raw_asset_id)
        if not match:
            continue
        normalized = f"A{int(match.group(1)):03d}"
        previous = seen_targets.get(normalized)
        if previous is not None and previous != raw_asset_id:
            raise ValueError(
                f"asset_id normalization collision: {previous} and {raw_asset_id} "
                f"both map to {normalized}"
            )
        seen_targets[normalized] = raw_asset_id
        mapping[raw_asset_id] = normalized
        if raw_asset_id != normalized:
            asset["asset_id"] = normalized
            changed = True
    normalized_assets = {asset_id for asset_id in mapping.values()}
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        raw_asset_id = shot.get("asset_id")
        if raw_asset_id is None:
            continue
        if not isinstance(raw_asset_id, str):
            continue
        match = _ASSET_ID_LOOSE_RE.fullmatch(raw_asset_id)
        if not match:
            continue
        normalized = f"A{int(match.group(1)):03d}"
        if normalized not in normalized_assets:
            raise ValueError(
                f"shot references unknown asset_id {raw_asset_id} (normalized: {normalized})"
            )
        if raw_asset_id != normalized:
            shot["asset_id"] = normalized
            changed = True
    return changed


def _normalize_pure_verse_cards(payload: dict[str, Any]) -> bool:
    assets = payload.get("assets")
    shots = payload.get("shots")
    if not isinstance(assets, list) or not isinstance(shots, list):
        return False
    changed = False
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        if shot.get("verse_overlay") is None:
            continue
        if shot.get("visual_role") != "verse_card":
            continue
        if shot.get("asset_id") is not None:
            shot["asset_id"] = None
            changed = True
    referenced_assets = {
        shot.get("asset_id")
        for shot in shots
        if isinstance(shot, dict) and isinstance(shot.get("asset_id"), str)
    }
    filtered_assets = [
        asset
        for asset in assets
        if isinstance(asset, dict) and asset.get("asset_id") in referenced_assets
    ]
    if len(filtered_assets) != len(assets):
        payload["assets"] = filtered_assets
        changed = True
    return changed


def _normalize_hold_reason(payload: dict[str, Any]) -> bool:
    shots = payload.get("shots")
    if not isinstance(shots, list):
        return False
    changed = False
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        hold_reason = shot.get("hold_reason")
        if not isinstance(hold_reason, str):
            continue
        if hold_reason.strip() != "":
            continue
        extra_hold_raw = shot.get("extra_hold_seconds")
        try:
            extra_hold = float(extra_hold_raw)
        except (TypeError, ValueError):
            continue
        if extra_hold == 0.0:
            shot["hold_reason"] = None
            changed = True
    return changed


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


def storyboard_messages(context: StoryboardContext) -> list[Message]:
    payload = context.model_dump(mode="json")
    return [
        {"role": "system", "content": STORYBOARD_SYSTEM},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def _aspect_dimensions(aspect_ratio: str) -> tuple[int, int]:
    if aspect_ratio == "16:9":
        return (1920, 1080)
    return (1080, 1920)


def _split_sentences(
    text: str,
    *,
    protected_ranges: list[tuple[int, int]],
) -> list[tuple[int, int]]:
    if not text:
        return [(0, 0)]
    boundaries: list[int] = [0]
    for match in _SENTENCE_BOUNDARY.finditer(text):
        idx = match.start()
        if idx + 1 >= len(text):
            continue
        window = text[max(0, idx - 1) : min(len(text), idx + 2)]
        if _DECIMAL_RE.search(window):
            continue
        j = idx + 1
        while j < len(text) and text[j].isspace():
            j += 1
        if j >= len(text):
            continue
        if any(start < j <= end for start, end in protected_ranges):
            continue
        nxt = text[j]
        if nxt.isupper() or nxt in {'"', "'", "“", "‘", "(", "["}:
            boundaries.append(j)
    boundaries.append(len(text))
    ranges: list[tuple[int, int]] = []
    for start, end in zip(boundaries, boundaries[1:], strict=False):
        if start >= end:
            continue
        ranges.append((start, end))
    if not ranges:
        return [(0, len(text))]
    refined: list[tuple[int, int]] = []
    for start, end in ranges:
        refined.extend(_split_long_sentence_by_clause(text, start, end, protected_ranges))
    rebuilt = "".join(text[start:end] for start, end in refined)
    if rebuilt != text:
        return ranges
    ranges = refined
    joined = "".join(text[start:end] for start, end in ranges)
    if joined != text:
        return [(0, len(text))]
    return ranges


def _find_protected_ranges(text: str, protected_phrases: list[str]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for phrase in protected_phrases:
        phrase = phrase.strip()
        if not phrase:
            continue
        start = text.find(phrase)
        if start < 0:
            continue
        out.append((start, start + len(phrase)))
    return out


def _is_split_allowed(index: int, protected_ranges: list[tuple[int, int]]) -> bool:
    return not any(start < index < end for start, end in protected_ranges)


def _split_long_sentence_by_clause(
    text: str,
    start: int,
    end: int,
    protected_ranges: list[tuple[int, int]],
) -> list[tuple[int, int]]:
    segment_text = text[start:end]
    if len(WORD_RE.findall(segment_text)) <= 22:
        return [(start, end)]
    candidates: list[int] = []
    for match in _CLAUSE_BOUNDARY_RE.finditer(segment_text):
        split_at = start + match.end()
        while split_at < end and text[split_at].isspace():
            split_at += 1
        if split_at <= start or split_at >= end:
            continue
        if _is_split_allowed(split_at, protected_ranges):
            candidates.append(split_at)
    for match in _CLAUSE_WORD_RE.finditer(segment_text):
        split_at = start + match.start()
        if split_at <= start or split_at >= end:
            continue
        if _is_split_allowed(split_at, protected_ranges):
            candidates.append(split_at)
    candidates = sorted(set(candidates))
    if not candidates:
        return [(start, end)]
    parts: list[tuple[int, int]] = []
    cursor = start
    while True:
        remaining_words = len(WORD_RE.findall(text[cursor:end]))
        if remaining_words <= 18:
            break
        midpoint = cursor + ((end - cursor) // 2)
        viable = [pos for pos in candidates if cursor + 18 <= pos <= end - 18]
        if not viable:
            break
        split_at = min(viable, key=lambda pos: abs(pos - midpoint))
        parts.append((cursor, split_at))
        cursor = split_at
    parts.append((cursor, end))
    if len(parts) == 1:
        return parts
    rebuilt = "".join(text[s:e] for s, e in parts)
    if rebuilt != segment_text:
        return [(start, end)]
    return parts


def _build_timing_units(
    script: dict[str, Any],
    beats_by_id: dict[str, dict[str, Any]],
) -> list[StoryboardTimingUnit]:
    canonical = script.get("canonical_spoken_sequence")
    if not isinstance(canonical, dict):
        raise StoryboardFailed("script.json missing canonical_spoken_sequence")
    segments = canonical.get("segments")
    if not isinstance(segments, list) or not segments:
        raise StoryboardFailed("script.json canonical_spoken_sequence.segments is missing or empty")
    units: list[StoryboardTimingUnit] = []
    for seg_idx, segment in enumerate(segments):
        if not isinstance(segment, dict):
            raise StoryboardFailed("canonical_spoken_sequence.segments must contain objects")
        beat_id = str(segment.get("beat_id") or "").strip()
        kind = str(segment.get("kind") or "").strip()
        text = str(segment.get("text") or "")
        if beat_id not in beats_by_id:
            raise StoryboardFailed(f"canonical segment references unknown beat_id {beat_id!r}")
        if kind not in {"narration", "spoken_quote"}:
            raise StoryboardFailed(f"canonical segment kind is invalid: {kind!r}")
        if kind == "spoken_quote":
            parts = [(0, len(text))]
        else:
            beat = beats_by_id[beat_id]
            protected_phrases: list[str] = []
            reveal = beat.get("quote_reveal") or {}
            hydrated = beat.get("hydrated_quote") or {}
            if reveal.get("spoken_quote"):
                excerpt = hydrated.get("english_excerpt") or hydrated.get("english_translation")
                if isinstance(excerpt, str) and excerpt.strip():
                    protected_phrases.append(excerpt)
            parts = _split_sentences(
                text, protected_ranges=_find_protected_ranges(text, protected_phrases)
            )
        rebuilt = "".join(text[start:end] for start, end in parts)
        if rebuilt != text:
            raise StoryboardFailed(
                f"timing unit split failed to preserve canonical segment text for beat {beat_id}"
            )
        for start_char, end_char in parts:
            unit_id = f"U{len(units) + 1:03d}"
            slice_text = text[start_char:end_char]
            units.append(
                StoryboardTimingUnit(
                    unit_id=unit_id,
                    beat_id=beat_id,
                    kind="spoken_quote" if kind == "spoken_quote" else "narration",
                    parent_segment_index=seg_idx,
                    start_char=start_char,
                    end_char=end_char,
                    text=slice_text,
                    word_count=len(WORD_RE.findall(slice_text)),
                    speech_seconds_estimate=0.0,
                )
            )
    speech_seconds = float(canonical.get("speech_seconds_estimate") or 0.0)
    total_words = sum(row.word_count for row in units)
    remaining = speech_seconds
    for idx, unit in enumerate(units):
        if total_words <= 0:
            unit_seconds = 0.0
        elif idx == len(units) - 1:
            unit_seconds = max(0.0, remaining)
        else:
            unit_seconds = speech_seconds * (unit.word_count / total_words)
        remaining -= unit_seconds
        units[idx] = unit.model_copy(update={"speech_seconds_estimate": round(unit_seconds, 6)})
    return units


def _quote_candidate_map(script_context: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = script_context.get("evidence_candidates")
    if not isinstance(rows, list):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        evidence_id = str(row.get("evidence_id") or "").strip()
        if evidence_id:
            out[evidence_id] = row
    return out


def _advisory_shot_budget(total_seconds: float) -> dict[str, int]:
    if total_seconds <= 0.0:
        return {"min_shots": 1, "target_shots": 1, "max_shots": 1}
    min_shots = max(1, int(round(total_seconds / 8.0)))
    max_shots = max(min_shots, int(round(total_seconds / 5.0)))
    target_shots = min(max_shots, max(min_shots, int(round(total_seconds / 6.5))))
    return {
        "min_shots": min_shots,
        "target_shots": target_shots,
        "max_shots": max_shots,
    }


def _verify_hydrated_quote_against_candidate(
    *,
    beat_id: str,
    evidence_id: str,
    hydrated: dict[str, Any],
    candidate: dict[str, Any],
) -> None:
    if str(candidate.get("verification_status") or "") != "verified_quote":
        raise StoryboardFailed(
            f"quote_reveal in beat {beat_id} uses evidence {evidence_id} that is not verified_quote"
        )
    fields = [
        ("receipt_id", "receipt_id"),
        ("locus", "locus"),
        ("work", "work"),
        ("source_url", "source_url"),
        ("translator", "translator"),
        ("translation_license", "translation_license"),
        ("translation_alignment", "translation_alignment"),
        ("original_text", "original_text"),
        ("original_text_iast", "original_text_iast"),
        ("original_text_source", "original_text_source"),
        ("original_text_license", "original_text_license"),
        ("english_translation", "english_translation"),
    ]
    for hydrated_key, candidate_key in fields:
        hydrated_value = hydrated.get(hydrated_key)
        candidate_value = candidate.get(candidate_key)
        if hydrated_value != candidate_value:
            raise StoryboardFailed(
                f"quote_reveal in beat {beat_id} has hydrated {hydrated_key} mismatch for "
                f"{evidence_id}: {hydrated_value!r} vs candidate {candidate_value!r}"
            )
    english_excerpt = hydrated.get("english_excerpt")
    english_translation = candidate.get("english_translation")
    if (
        isinstance(english_excerpt, str)
        and english_excerpt
        and isinstance(english_translation, str)
        and english_excerpt not in english_translation
    ):
        raise StoryboardFailed(
            f"quote_reveal in beat {beat_id} has english_excerpt not present in verified "
            f"translation for {evidence_id}"
        )


def prepare_storyboard_context(
    *,
    script_json_bytes: bytes,
    script_context: dict[str, Any],
    script_report: dict[str, Any],
    source: dict[str, Any],
    aspect_ratio: Literal["9:16", "16:9"] = "9:16",
) -> StoryboardContext:
    try:
        script = json.loads(script_json_bytes)
    except Exception as exc:  # noqa: BLE001
        raise StoryboardFailed(f"script.json is not valid JSON: {exc}") from exc
    if not isinstance(script, dict):
        raise StoryboardFailed("script.json must be a JSON object")
    beats = script.get("story_beats")
    if not isinstance(beats, list) or not beats:
        raise StoryboardFailed("script.json missing story_beats")
    beats_by_id: dict[str, dict[str, Any]] = {}
    quote_candidates = _quote_candidate_map(script_context)
    beat_context: list[StoryboardBeatContext] = []
    for beat in beats:
        if not isinstance(beat, dict):
            raise StoryboardFailed("story_beats must contain objects")
        beat_id = str(beat.get("beat_id") or "").strip()
        if not beat_id:
            raise StoryboardFailed("story_beats contains a beat without beat_id")
        beats_by_id[beat_id] = beat
    for beat in beats:
        beat_id = str(beat.get("beat_id") or "").strip()
        quote_context: StoryboardQuoteContext | None = None
        reveal = beat.get("quote_reveal")
        if reveal:
            if not isinstance(reveal, dict):
                raise StoryboardFailed(f"quote_reveal for beat {beat_id} must be an object")
            hydrated = beat.get("hydrated_quote")
            if not isinstance(hydrated, dict):
                raise StoryboardFailed(f"quote_reveal in beat {beat_id} is missing hydrated_quote")
            evidence_id = str(reveal.get("evidence_id") or "")
            if evidence_id != str(hydrated.get("evidence_id") or ""):
                raise StoryboardFailed(
                    f"quote_reveal evidence_id mismatch in beat {beat_id}: "
                    f"{evidence_id!r} vs hydrated quote"
                )
            display_mode = str(reveal.get("display") or "")
            if display_mode not in {"sanskrit_then_english", "english_only", "sanskrit_only"}:
                raise StoryboardFailed(f"quote_reveal display mode invalid in beat {beat_id}")
            candidate = quote_candidates.get(evidence_id)
            if not candidate:
                raise StoryboardFailed(
                    f"quote_reveal in beat {beat_id} references unknown evidence_id "
                    f"{evidence_id} in script_context"
                )
            _verify_hydrated_quote_against_candidate(
                beat_id=beat_id,
                evidence_id=evidence_id,
                hydrated=hydrated,
                candidate=candidate,
            )
            quote_context = StoryboardQuoteContext(
                beat_id=beat_id,
                evidence_id=evidence_id,
                display_mode=display_mode,  # type: ignore[arg-type]
                spoken_quote=bool(reveal.get("spoken_quote")),
                desired_hold_seconds=int(reveal.get("desired_hold_seconds") or 0),
                hydrated_quote=hydrated,
            )
        beat_context.append(
            StoryboardBeatContext(
                beat_id=beat_id,
                narration=str(beat.get("narration") or ""),
                function=beat.get("function"),
                purpose=beat.get("purpose"),
                visual_intent=dict(beat.get("visual_intent") or {}),
                audio_intent=dict(beat.get("audio_intent") or {}),
                quote_reveal=quote_context,
            )
        )
    units = _build_timing_units(script, beats_by_id)
    source_sha = hashlib.sha256(script_json_bytes).hexdigest()
    canonical = script.get("canonical_spoken_sequence") or {}
    timing = {
        "speech_seconds_estimate": float(canonical.get("speech_seconds_estimate") or 0.0),
        "pause_seconds_estimate": float(canonical.get("pause_seconds_estimate") or 0.0),
        "quote_hold_seconds_estimate": float(canonical.get("quote_hold_seconds_estimate") or 0.0),
        "total_seconds_estimate": float(canonical.get("total_seconds_estimate") or 0.0),
    }
    advisory_shots = _advisory_shot_budget(timing["total_seconds_estimate"])
    width, height = _aspect_dimensions(aspect_ratio)
    return StoryboardContext(
        profile=StoryboardProfile(aspect_ratio=aspect_ratio, width=width, height=height),
        source={
            **source,
            "source_script_sha256": source_sha,
            "script_schema_version": script.get("schema_version"),
            "script_target_seconds": script.get("target_seconds"),
            "script_title": script.get("title"),
            "script_central_question": script.get("central_question"),
            "script_readiness": script.get("readiness"),
            "script_open_gaps": script.get("open_gaps") or [],
            "script_editorial_notes": script.get("editorial_notes") or "",
            "advisory_shot_budget": advisory_shots,
            "advisory_nonquote_shot_seconds": {"target_min": 5.0, "target_max": 8.0},
            "script_context_provenance": script_context.get("provenance"),
            "script_report_provenance": script_report.get("provenance"),
            "script_report_run_metadata": script_report.get("run_metadata"),
        },
        timing=timing,
        units=units,
        beats=beat_context,
        canonical_spoken_sequence=dict(canonical),
    )


def _is_text_request_negated(prompt: str, index: int) -> bool:
    window_start = max(0, index - 24)
    window = prompt[window_start:index]
    return bool(_TEXT_PROHIBITION_RE.search(window))


def _requests_legible_text(prompt: str) -> bool:
    if _STRONG_TEXT_FREE_RE.search(prompt):
        return False
    for pattern in _TEXT_REQUEST_PATTERNS:
        for match in pattern.finditer(prompt):
            if _is_text_request_negated(prompt, match.start()):
                continue
            return True
    return False


def validate_storyboard_draft(
    draft: StoryboardDraft,
    context: StoryboardContext,
) -> list[StoryboardIssue]:
    issues: list[StoryboardIssue] = []
    if draft.aspect_ratio != context.profile.aspect_ratio:
        issues.append(
            StoryboardIssue(
                severity="fatal",
                code="aspect_ratio_mismatch",
                message=(
                    f"draft aspect_ratio {draft.aspect_ratio} must equal "
                    f"context profile {context.profile.aspect_ratio}"
                ),
            )
        )
    unit_by_id = {row.unit_id: row for row in context.units}
    expected_unit_ids = [row.unit_id for row in context.units]
    shot_unit_ids: list[str] = []
    used_assets: set[str] = set()
    beat_pause_ms: dict[str, int] = {}
    quote_by_beat: dict[str, StoryboardQuoteContext] = {}
    for beat in context.beats:
        beat_pause_ms[beat.beat_id] = int(beat.audio_intent.get("pause_after_ms") or 0)
        if beat.quote_reveal:
            quote_by_beat[beat.beat_id] = beat.quote_reveal
    overlay_counts: dict[str, int] = {beat_id: 0 for beat_id in quote_by_beat}
    asset_ids = [row.asset_id for row in draft.assets]
    asset_set = set(asset_ids)
    suspicious_prompt_assets: set[str] = set()
    for asset in draft.assets:
        if _URL_RE.search(asset.image_prompt):
            issues.append(
                StoryboardIssue(
                    severity="fatal",
                    code="asset_prompt_external_url",
                    message=f"{asset.asset_id} image_prompt contains a URL, which is not allowed",
                )
            )
        if _requests_legible_text(asset.image_prompt):
            suspicious_prompt_assets.add(asset.asset_id)
    shot_duration_estimates: list[float] = []
    nonquote_assets: set[str] = set()
    for shot in draft.shots:
        shot_unit_ids.extend(shot.unit_ids)
        unknown = [uid for uid in shot.unit_ids if uid not in unit_by_id]
        if unknown:
            issues.append(
                StoryboardIssue(
                    severity="fatal",
                    code="unknown_unit_id",
                    message=f"{shot.shot_id} references unknown unit IDs: {unknown}",
                )
            )
            continue
        unit_indexes = [expected_unit_ids.index(uid) for uid in shot.unit_ids]
        first = unit_indexes[0]
        contiguous = list(range(first, first + len(unit_indexes)))
        if unit_indexes != contiguous:
            issues.append(
                StoryboardIssue(
                    severity="fatal",
                    code="non_contiguous_units_in_shot",
                    message=f"{shot.shot_id} must use contiguous unit IDs in canonical order",
                )
            )
        beats = {unit_by_id[uid].beat_id for uid in shot.unit_ids}
        if len(beats) != 1:
            issues.append(
                StoryboardIssue(
                    severity="fatal",
                    code="mixed_beats_in_shot",
                    message=f"{shot.shot_id} spans multiple beats; each shot must stay in one beat",
                )
            )
            continue
        beat_id = next(iter(beats))
        if shot.asset_id is not None:
            if shot.asset_id not in asset_set:
                issues.append(
                    StoryboardIssue(
                        severity="fatal",
                        code="unknown_asset_reference",
                        message=f"{shot.shot_id} references unknown asset_id {shot.asset_id}",
                    )
                )
            else:
                used_assets.add(shot.asset_id)
                if shot.visual_role != "verse_card":
                    nonquote_assets.add(shot.asset_id)
        elif shot.verse_overlay is None:
            issues.append(
                StoryboardIssue(
                    severity="fatal",
                    code="null_asset_without_verse_card",
                    message=f"{shot.shot_id} uses null asset_id but has no verse_overlay",
                )
            )
        if shot.verse_overlay:
            expected_quote = quote_by_beat.get(beat_id)
            if expected_quote is None:
                issues.append(
                    StoryboardIssue(
                        severity="fatal",
                        code="unexpected_verse_overlay",
                        message=f"{shot.shot_id} has verse_overlay but beat {beat_id} has no quote",
                    )
                )
            else:
                overlay_counts[beat_id] += 1
                if shot.verse_overlay.evidence_id != expected_quote.evidence_id:
                    issues.append(
                        StoryboardIssue(
                            severity="fatal",
                            code="verse_overlay_wrong_evidence",
                            message=(
                                f"{shot.shot_id} uses evidence {shot.verse_overlay.evidence_id} "
                                f"but beat {beat_id} requires {expected_quote.evidence_id}"
                            ),
                        )
                    )
                if shot.verse_overlay.display_mode != expected_quote.display_mode:
                    issues.append(
                        StoryboardIssue(
                            severity="fatal",
                            code="verse_overlay_wrong_display_mode",
                            message=(
                                f"{shot.shot_id} uses display_mode "
                                f"{shot.verse_overlay.display_mode} but beat "
                                f"{beat_id} requires {expected_quote.display_mode}"
                            ),
                        )
                    )
                if expected_quote.spoken_quote:
                    has_spoken = any(
                        unit_by_id[uid].kind == "spoken_quote" for uid in shot.unit_ids
                    )
                    if not has_spoken:
                        issues.append(
                            StoryboardIssue(
                                severity="warning",
                                code="spoken_quote_not_localized",
                                message=(
                                    f"{shot.shot_id} quote beat {beat_id} has spoken_quote but "
                                    "the selected units do not include a spoken_quote segment"
                                ),
                            )
                        )
        shot_seconds = sum(unit_by_id[uid].speech_seconds_estimate for uid in shot.unit_ids)
        shot_duration_estimates.append(shot_seconds)
        is_quote_shot = any(unit_by_id[uid].kind == "spoken_quote" for uid in shot.unit_ids)
        if shot_seconds > 16.0:
            issues.append(
                StoryboardIssue(
                    severity="warning",
                    code="long_shot_estimate",
                    message=(
                        f"{shot.shot_id} estimated speech duration is long ({shot_seconds:.1f}s)"
                    ),
                )
            )
        if not is_quote_shot and shot_seconds > 11.0:
            issues.append(
                StoryboardIssue(
                    severity="warning",
                    code="long_nonquote_shot",
                    message=(
                        f"{shot.shot_id} nonquote speech duration is {shot_seconds:.1f}s; "
                        "consider splitting into contiguous clause-level shots"
                    ),
                )
            )
        if shot.extra_hold_seconds > 5.0:
            issues.append(
                StoryboardIssue(
                    severity="warning",
                    code="extra_hold_exceeds_advisory",
                    message=(
                        f"{shot.shot_id} extra_hold_seconds={shot.extra_hold_seconds:.1f} "
                        "exceeds advisory 5.0s; review pacing manually"
                    ),
                )
            )
        if shot.asset_id and shot.visual_role == "verse_card":
            issues.append(
                StoryboardIssue(
                    severity="warning",
                    code="verse_card_has_asset",
                    message=(
                        f"{shot.shot_id} is verse_card with background asset; verify readability"
                    ),
                )
            )
    if shot_unit_ids != expected_unit_ids:
        missing = [uid for uid in expected_unit_ids if uid not in shot_unit_ids]
        extras = [uid for uid in shot_unit_ids if uid not in set(expected_unit_ids)]
        issues.append(
            StoryboardIssue(
                severity="fatal",
                code="unit_coverage_mismatch",
                message=(
                    "shot.unit_ids must cover all timing units exactly once in order; "
                    f"missing={missing[:10]}, extras={extras[:10]}"
                ),
            )
        )
    unused_assets = sorted(asset_set - used_assets)
    if unused_assets:
        issues.append(
            StoryboardIssue(
                severity="fatal",
                code="unused_assets",
                message=f"unused assets are not allowed: {unused_assets}",
            )
        )
    for beat_id in quote_by_beat:
        count = overlay_counts.get(beat_id, 0)
        if count < 1:
            issues.append(
                StoryboardIssue(
                    severity="fatal",
                    code="quote_overlay_count_mismatch",
                    message=f"beat {beat_id} quote reveal must appear at least once, found {count}",
                )
            )
        elif count > 1:
            issues.append(
                StoryboardIssue(
                    severity="warning",
                    code="quote_overlay_repeated",
                    message=(
                        f"beat {beat_id} quote reveal appears {count} times; "
                        "verify repetition is intentional"
                    ),
                )
            )
    unique_assets = len(asset_set)
    if unique_assets > 24:
        issues.append(
            StoryboardIssue(
                severity="warning",
                code="high_unique_asset_count",
                message=f"unique assets count {unique_assets} may increase production cost",
            )
        )
    if draft.shots:
        canonical_total = float(context.timing.get("total_seconds_estimate") or 0.0)
        avg_duration = (
            sum(shot_duration_estimates) / len(shot_duration_estimates)
            if shot_duration_estimates
            else 0.0
        )
        if canonical_total >= 90.0 and (len(draft.shots) < 8 or avg_duration > 11.0):
            issues.append(
                StoryboardIssue(
                    severity="warning",
                    code="sparse_shot_plan",
                    message=(
                        f"shot plan may be sparse for {canonical_total:.1f}s "
                        f"(shots={len(draft.shots)}, avg speech={avg_duration:.1f}s)"
                    ),
                )
            )
        if len(draft.shots) == len(context.beats) and len(draft.shots) >= 6:
            issues.append(
                StoryboardIssue(
                    severity="warning",
                    code="one_shot_per_beat_pattern",
                    message=(
                        "plan maps almost exactly one nonquote shot per beat; "
                        "consider viewpoint/composition variation within long beats"
                    ),
                )
            )
    for asset_id in sorted(suspicious_prompt_assets & nonquote_assets):
        issues.append(
            StoryboardIssue(
                severity="warning",
                code="asset_prompt_requests_legible_text",
                message=(
                    f"{asset_id} image_prompt appears to request rendered writing/text; "
                    "keep artwork text-free and rely on hydrated verse overlays"
                ),
            )
        )
    return issues


def hydrate_storyboard(
    draft: StoryboardDraft,
    context: StoryboardContext,
    *,
    issues: list[StoryboardIssue],
) -> dict[str, Any]:
    unit_by_id = {row.unit_id: row for row in context.units}
    unit_order = {row.unit_id: idx for idx, row in enumerate(context.units)}
    beat_by_id = {row.beat_id: row for row in context.beats}
    canonical_segments = context.canonical_spoken_sequence.get("segments")
    if not isinstance(canonical_segments, list):
        raise StoryboardFailed("canonical_spoken_sequence.segments is missing for hydration")
    canonical_segment_texts = [str(row.get("text") or "") for row in canonical_segments]
    canonical_spoken_text = str(context.canonical_spoken_sequence.get("spoken_text") or "")
    separators = _segment_separators(canonical_segment_texts, canonical_spoken_text)
    beat_last_shot_index: dict[str, int] = {}
    for idx, shot in enumerate(draft.shots):
        if shot.unit_ids:
            beat_id = unit_by_id[shot.unit_ids[0]].beat_id
            beat_last_shot_index[beat_id] = idx
    shots_out: list[dict[str, Any]] = []
    elapsed = 0.0
    proposed_extra = 0.0
    total_without_extra = 0.0
    quote_hold_applied_by_beat: set[str] = set()
    for idx, shot in enumerate(draft.shots):
        first_unit = unit_by_id[shot.unit_ids[0]]
        beat_id = first_unit.beat_id
        beat = beat_by_id[beat_id]
        speech_seconds = sum(unit_by_id[uid].speech_seconds_estimate for uid in shot.unit_ids)
        pause_seconds = (
            float(beat.audio_intent.get("pause_after_ms") or 0) / 1000.0
            if beat_last_shot_index.get(beat_id) == idx
            else 0.0
        )
        quote_hold_seconds = 0.0
        overlay = shot.verse_overlay.model_dump(mode="json") if shot.verse_overlay else None
        if shot.verse_overlay and beat.quote_reveal and not beat.quote_reveal.spoken_quote:
            if beat_id not in quote_hold_applied_by_beat:
                quote_hold_seconds = float(beat.quote_reveal.desired_hold_seconds)
                quote_hold_applied_by_beat.add(beat_id)
        extra_hold = float(shot.extra_hold_seconds)
        proposed_extra += extra_hold
        shot_total = speech_seconds + pause_seconds + quote_hold_seconds + extra_hold
        total_without_extra += speech_seconds + pause_seconds + quote_hold_seconds
        hydrated_overlay = None
        if overlay and beat.quote_reveal:
            hydrated_overlay = {
                **overlay,
                "source": beat.quote_reveal.hydrated_quote,
                "desired_hold_seconds": beat.quote_reveal.desired_hold_seconds,
                "spoken_quote": beat.quote_reveal.spoken_quote,
                "rendering_plan": {
                    "stage": "m7_assembly",
                    "background_policy": "text_free_background_or_null_asset",
                    "text_layout_engine": "Pillow + HarfBuzz-shaped Devanagari-capable font",
                    "compositor": "FFmpeg overlay composition",
                    "generated_legible_writing_in_art": "forbidden",
                },
            }
        ordered_unit_ids = sorted(shot.unit_ids, key=lambda uid: unit_order[uid])
        narration_text_exact = _reconstruct_shot_text(
            ordered_unit_ids,
            unit_by_id=unit_by_id,
            canonical_segment_texts=canonical_segment_texts,
            separators=separators,
        )
        shots_out.append(
            {
                "shot_id": shot.shot_id,
                "beat_id": beat_id,
                "unit_ids": shot.unit_ids,
                "narration_text_exact": narration_text_exact,
                "visual_role": shot.visual_role,
                "asset_id": shot.asset_id,
                "framing": shot.framing,
                "motion": shot.motion,
                "transition": shot.transition,
                "audio_intent": shot.audio_intent.model_dump(mode="json"),
                "verse_overlay": hydrated_overlay,
                "extra_hold_seconds": extra_hold,
                "hold_reason": shot.hold_reason,
                "timing_estimate": {
                    "speech_seconds": round(speech_seconds, 3),
                    "pause_seconds": round(pause_seconds, 3),
                    "quote_hold_seconds": round(quote_hold_seconds, 3),
                    "extra_hold_seconds": round(extra_hold, 3),
                    "total_seconds": round(shot_total, 3),
                    "relative_start_seconds": round(elapsed, 3),
                    "relative_end_seconds": round(elapsed + shot_total, 3),
                },
            }
        )
        elapsed += shot_total
    canonical_total = float(context.timing.get("total_seconds_estimate") or 0.0)
    duration_with_extra = canonical_total + proposed_extra
    warning_codes = {item.code for item in issues if item.severity == "warning"}
    if duration_with_extra > context.profile.max_short_duration_seconds:
        warning_codes.add("duration_requires_human_review")
        issues.append(
            StoryboardIssue(
                severity="warning",
                code="duration_requires_human_review",
                message=(
                    f"estimated total duration with extra holds is {duration_with_extra:.1f}s "
                    f"which exceeds {context.profile.max_short_duration_seconds}s"
                ),
            )
        )
    if abs(total_without_extra - canonical_total) > 0.5:
        issues.append(
            StoryboardIssue(
                severity="warning",
                code="canonical_duration_mismatch",
                message=(
                    f"reconstructed canonical duration {total_without_extra:.2f}s differs from "
                    f"source canonical {canonical_total:.2f}s"
                ),
            )
        )
        warning_codes.add("canonical_duration_mismatch")
    shot_totals = [float(shot["timing_estimate"]["total_seconds"]) for shot in shots_out]
    nonquote_shot_totals = [
        float(shot["timing_estimate"]["total_seconds"])
        for shot in shots_out
        if shot["visual_role"] != "verse_card"
    ]
    return {
        "schema_version": STORYBOARD_DRAFT_SCHEMA_VERSION,
        "prompt_version": STORYBOARD_PROMPT_VERSION,
        "timing_is_estimated": True,
        "profile": context.profile.model_dump(mode="json"),
        "source": context.source,
        "treatment": draft.treatment.model_dump(mode="json"),
        "assets": [row.model_dump(mode="json") for row in draft.assets],
        "units": [row.model_dump(mode="json") for row in context.units],
        "shots": shots_out,
        "editorial_notes": list(draft.editorial_notes),
        "summary": {
            "canonical_total_seconds_estimate": canonical_total,
            "proposed_extra_hold_seconds": round(proposed_extra, 3),
            "estimated_total_seconds_with_extra_holds": round(duration_with_extra, 3),
            "shot_count": len(draft.shots),
            "actual_shot_durations_seconds": shot_totals,
            "average_shot_duration_seconds": round(sum(shot_totals) / len(shot_totals), 3)
            if shot_totals
            else 0.0,
            "average_nonquote_shot_duration_seconds": round(
                sum(nonquote_shot_totals) / len(nonquote_shot_totals), 3
            )
            if nonquote_shot_totals
            else 0.0,
            "unique_asset_count": len({row.asset_id for row in draft.assets}),
            "warnings": sorted(warning_codes),
        },
    }


def render_storyboard_markdown(storyboard: dict[str, Any], context: StoryboardContext) -> str:
    lines = [
        f"# {context.source.get('script_title') or 'Storyboard'}",
        "",
        f"- Aspect ratio: {storyboard['profile']['aspect_ratio']} "
        f"({storyboard['profile']['width']}x{storyboard['profile']['height']})",
        f"- Canonical estimate: {storyboard['summary']['canonical_total_seconds_estimate']:.1f}s",
        f"- Source script readiness: {context.source.get('script_readiness') or 'unknown'}",
        "- Source open gaps: "
        + (
            ", ".join(context.source.get("script_open_gaps") or [])
            if context.source.get("script_open_gaps")
            else "None"
        ),
        "- Timing note: all values below are estimates; M5/M7 determine final timing.",
        "",
        "## Treatment",
        "",
        f"- Concept: {storyboard['treatment']['concept']}",
        f"- Palette: {storyboard['treatment']['palette']}",
        f"- Lighting: {storyboard['treatment']['lighting']}",
        f"- Continuity: {storyboard['treatment']['continuity']}",
        f"- Mood: {storyboard['treatment']['mood']}",
        f"- Soundscape: {storyboard['treatment']['soundscape']}",
        "",
        "## Assets",
        "",
    ]
    assets = storyboard.get("assets") or []
    if not assets:
        lines.append("_No still assets declared._")
        lines.append("")
    for asset in assets:
        lines.extend(
            [
                f"### {asset['asset_id']}",
                "",
                f"- Continuity note: {asset['continuity_note']}",
                f"- Prompt: {asset['image_prompt']}",
                "",
            ]
        )
    lines.extend(["## Shots", ""])
    for shot in storyboard["shots"]:
        timing = shot["timing_estimate"]
        lines.extend(
            [
                f"### {shot['shot_id']} · {shot['visual_role']} · ~{timing['total_seconds']:.1f}s",
                "",
                f"**Units:** {', '.join(shot['unit_ids'])} / {shot['beat_id']}",
                f"**Spoken text (immutable):** {shot['narration_text_exact']}",
                f"**Asset:** {shot['asset_id'] or 'programmatic card'}",
                f"**Framing:** {shot['framing']}",
                f"**Motion / transition:** {shot['motion']}, {shot['transition']}",
                (
                    f"**Audio:** {shot['audio_intent']['delivery']}; "
                    f"{shot['audio_intent']['ambience']}; {shot['audio_intent']['music']}"
                ),
                (
                    "**Timing estimate:** "
                    f"speech {timing['speech_seconds']:.1f}s, "
                    f"pause {timing['pause_seconds']:.1f}s, "
                    f"quote hold {timing['quote_hold_seconds']:.1f}s, "
                    f"extra hold {timing['extra_hold_seconds']:.1f}s"
                ),
            ]
        )
        overlay = shot.get("verse_overlay")
        if overlay:
            source = overlay.get("source") or {}
            lines.extend(
                [
                    "",
                    "**Verse overlay:**",
                    f"- Evidence: {overlay.get('evidence_id')} ({overlay.get('display_mode')})",
                    f"- Layout: {overlay.get('layout')}",
                    f"- Reading intent: {overlay.get('reading_intent')}",
                    f"- Source: {source.get('work')} {source.get('locus')} · "
                    f"{source.get('translator')} · {source.get('translation_license')}",
                    f"- URL: {source.get('source_url')}",
                    f"- Sanskrit: {source.get('original_text') or ''}",
                    "- English: "
                    f"{source.get('english_excerpt') or source.get('english_translation') or ''}",
                    "- Media-stage composition: Pillow + Devanagari shaping for text raster, "
                    "FFmpeg overlay composition on text-free background.",
                ]
            )
        lines.append("")
    if storyboard.get("editorial_notes"):
        lines.extend(["## Editorial notes", ""])
        for note in storyboard["editorial_notes"]:
            lines.append(f"- {note}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


async def persist_storyboard_result(
    store: ArtifactStore,
    episode_id: str,
    revision: int,
    attempt: int,
    result: StoryboardResult,
    *,
    run_metadata: dict[str, Any] | None = None,
) -> dict[str, str]:
    prefix = ("attempts", f"storyboard-{attempt:02d}")
    written_at = datetime.now(UTC).isoformat(timespec="seconds")
    context_key = revision_key(episode_id, revision, *prefix, "storyboard_context.json")
    storyboard_key = revision_key(episode_id, revision, *prefix, "storyboard.json")
    markdown_key = revision_key(episode_id, revision, *prefix, "storyboard.md")
    report_key = revision_key(episode_id, revision, *prefix, "storyboard_report.json")
    attempts_key = revision_key(episode_id, revision, *prefix, "storyboard_attempts.json")
    await put_json(store, context_key, result.context.model_dump(mode="json"))
    await put_json(store, storyboard_key, result.storyboard)
    await store.put_bytes(
        markdown_key,
        render_storyboard_markdown(result.storyboard, result.context).encode("utf-8"),
        content_type="text/markdown",
    )
    await put_json(store, attempts_key, {"attempts": result.attempt_records})
    summary = result.storyboard.get("summary") or {}
    await put_json(
        store,
        report_key,
        {
            "written_at": written_at,
            "prompt_version": STORYBOARD_PROMPT_VERSION,
            "schema_version": STORYBOARD_DRAFT_SCHEMA_VERSION,
            "attempts": result.attempts,
            "llm_usage": vars(result.usage),
            "provider": result.provider_name,
            "model": result.model_name,
            "issues": [item.model_dump(mode="json") for item in result.issues],
            "source": result.context.source,
            "profile": result.context.profile.model_dump(mode="json"),
            "script_readiness": result.context.source.get("script_readiness"),
            "script_open_gaps": result.context.source.get("script_open_gaps") or [],
            "script_editorial_notes": result.context.source.get("script_editorial_notes") or "",
            "canonical_total_seconds_estimate": result.context.timing.get("total_seconds_estimate"),
            "estimated_total_seconds_with_extra_holds": summary.get(
                "estimated_total_seconds_with_extra_holds"
            ),
            "proposed_extra_hold_seconds": summary.get("proposed_extra_hold_seconds"),
            "unique_asset_count": summary.get("unique_asset_count"),
            "shot_count": summary.get("shot_count"),
            "actual_shot_durations_seconds": summary.get("actual_shot_durations_seconds") or [],
            "average_shot_duration_seconds": summary.get("average_shot_duration_seconds"),
            "average_nonquote_shot_duration_seconds": summary.get(
                "average_nonquote_shot_duration_seconds"
            ),
            "run_metadata": run_metadata or {},
        },
    )
    return {
        "storyboard_context": context_key,
        "storyboard_json": storyboard_key,
        "storyboard_markdown": markdown_key,
        "storyboard_report": report_key,
        "storyboard_attempts": attempts_key,
    }


def _segment_separators(segment_texts: list[str], spoken_text: str) -> dict[int, str]:
    separators: dict[int, str] = {}
    if not segment_texts:
        return separators
    cursor = 0
    for idx, text in enumerate(segment_texts):
        position = spoken_text.find(text, cursor)
        if position < 0:
            raise StoryboardFailed(
                "canonical spoken sequence could not be aligned to derive inter-segment separators"
            )
        if idx > 0:
            separators[idx - 1] = spoken_text[cursor:position]
        cursor = position + len(text)
    return separators


def _reconstruct_shot_text(
    ordered_unit_ids: list[str],
    *,
    unit_by_id: dict[str, StoryboardTimingUnit],
    canonical_segment_texts: list[str],
    separators: dict[int, str],
) -> str:
    parts: list[str] = []
    prev_seg: int | None = None
    for unit_id in ordered_unit_ids:
        unit = unit_by_id[unit_id]
        segment_index = unit.parent_segment_index
        if segment_index >= len(canonical_segment_texts):
            raise StoryboardFailed(
                f"timing unit {unit_id} references unknown canonical segment {segment_index}"
            )
        if prev_seg is not None and segment_index != prev_seg:
            for gap_idx in range(prev_seg, segment_index):
                parts.append(separators.get(gap_idx, ""))
        segment_text = canonical_segment_texts[segment_index]
        slice_text = segment_text[unit.start_char : unit.end_char]
        if slice_text != unit.text:
            raise StoryboardFailed(
                f"timing unit {unit_id} text does not match canonical segment slice"
            )
        parts.append(slice_text)
        prev_seg = segment_index
    return "".join(parts)
