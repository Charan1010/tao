"""Compile the episode-wide M7 cinematographer's read-only multimodal context.

Only verified selected image bytes from the deterministic M7 compiler are
attached. Creative decisions remain with the cinematographer; this module
merely joins immutable upstream records to the measured rendering timeline.
"""

from __future__ import annotations

import base64
import io
from pathlib import Path

from PIL import Image
from pydantic import ValidationError

from backend.agents.video_context import Snapshot, VideoFailed, digest, sequence_for_m7
from backend.agents.visual_cinematic import Geometry, Transition


def _fields(row: dict, *keys: str) -> dict:
    return {key: row[key] for key in keys if key in row}


def _by_id(rows: list[dict], key: str) -> dict:
    return {row[key]: row for row in rows}


def _image_parts(out: Path, cue: dict, info: dict) -> list[dict]:
    public = (out / "public").resolve()
    path = (public / cue["media"]).resolve()
    if not path.is_relative_to(public):
        raise VideoFailed("M7 editor image escaped verified media directory")
    raw = path.read_bytes()
    if digest(raw) != cue["asset_sha256"] or digest(raw) != info["sha256"]:
        raise VideoFailed("M7 editor cannot attach changed selected image")
    with Image.open(io.BytesIO(raw)) as image:
        image.thumbnail((432, 768))
        buf = io.BytesIO()
        image.convert("RGB").save(buf, format="JPEG", quality=80)
    return [
        {
            "type": "text",
            "text": (
                f"Actual selected image {cue['asset_id']}; "
                f"original {info['width']}x{info['height']}. "
                "Inspect composition, silhouettes, real objects, lighting and mood. "
                "This is a reduced view of the exact verified image, not a new asset."
            ),
        },
        {
            "type": "image_url",
            "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(),
                "detail": "high",
            },
        },
    ]


def build_editor_context(m6: Snapshot, plan: dict, out: Path) -> tuple[dict, list[dict]]:
    """Return a compact, ID-linked JSON context and actual selected picture parts.

    The caller must first call compile_episode on the M5/M6 snapshots. That
    validates exact source hashes, shot ordering, samples and selected images.
    No raw model prompts, credentials, filesystem paths or provider responses
    are interpreted as instructions or passed to the model here.
    """
    prefix = f"artifacts/{plan['episode_id']}/revisions/{plan['revision']:04d}/attempts/visual-01/"
    original = m6.json(prefix + "visual_context.json")
    source = original["source"]
    if (
        source["episode_id"] != plan["episode_id"]
        or source["revision"] != plan["revision"]
        or source["sha256"] != plan["source_sha256"]
    ):
        raise VideoFailed("M7 editor context source differs from the verified plan")

    timeline = m6.json(prefix + "source/audio_timeline.json")
    direction = m6.json(prefix + "source/audio_direction.json")
    visual = m6.json(prefix + "visual_direction_applied.json")
    sequence = sequence_for_m7(
        m6,
        prefix,
        timeline,
        m6.json(prefix + "visual_report.json"),
        m6.json(prefix + "shot_visual_manifest.json"),
        m6.json(prefix + "source/storyboard.json"),
    )
    manifest = m6.json(prefix + "asset_manifest.json")
    if sequence["source"] != source or manifest["source"] != source:
        raise VideoFailed("M7 editor source envelopes differ")

    shots = _by_id(original["ordered_shots"], "shot_id")
    audio_shots = _by_id(timeline["shots"], "shot_id")
    span_timings = _by_id(timeline["spans"], "span_id")
    performance = {}
    for span in direction["performance_spans"]:
        timing = span_timings.get(span["span_id"], {})
        performance[span["span_id"]] = {
            **_fields(
                span,
                "shot_id",
                "beat_id",
                "unit_ids",
                "text",
                "intent",
                "style",
                "styledegree",
                "effective_rate_pct",
                "pitch_st",
                "range_pct",
                "contour",
                "volume_pct",
                "additional_pause_after_ms",
                "is_phrase_fragment",
                "sentence_group_id",
            ),
            **_fields(timing, "start_sample", "end_sample"),
        }

    # Include measured words once, keyed by parent shot. This is the exact
    # event clock; canonical captions are already owned by the compiler.
    words: dict[str, list] = {}
    for event in timeline["words"]:
        if (
            event.get("boundary_type", "").endswith(".Word")
            and isinstance(event.get("start_sample"), int)
            and isinstance(event.get("end_sample"), int)
            and event["end_sample"] > event["start_sample"]
            and event.get("shot_id") in shots
        ):
            words.setdefault(event["shot_id"], []).append(
                [event["text"], event["start_sample"], event["end_sample"]]
            )

    # Geometry is advisory about the exact selected pixels, not future frames;
    # discard stale or invalid rows rather than inventing safe crop margins.
    ids = {cue["asset_id"] for cue in plan["cues"] if cue["asset_id"] is not None}
    assessment = sequence.get("assessment") or {}
    invalidated = set(sequence.get("geometry_invalidated_asset_ids", []))
    geometry = {}
    for row in assessment.get("geometry", []):
        if row.get("asset_id") not in ids or row["asset_id"] in invalidated:
            continue
        try:
            model = Geometry.model_validate(row)
        except ValidationError:
            continue
        if model.confidence in {"medium", "high"}:
            geometry[model.asset_id] = model.model_dump()

    ordered = plan["cues"]
    m6_cues = _by_id(sequence["visual_cues"], "cue_id")
    pairs = {(a["cue_id"], b["cue_id"]) for a, b in zip(ordered, ordered[1:], strict=False)}
    bad_transitions = set(sequence.get("transition_guidance_invalidated_cue_ids", []))
    transitions = []
    for row in assessment.get("transitions", []):
        try:
            edge = Transition.model_validate(row)
        except ValidationError:
            continue
        pair = edge.from_cue_id, edge.to_cue_id
        if pair in pairs and not bad_transitions.intersection(pair):
            transitions.append(edge.model_dump())

    rows = _by_id(manifest["assets"], "asset_id")
    if any(asset.startswith("I") for asset in ids):
        inserts = m6.json(prefix + "insert_manifest.json")
        if inserts["source"] != source:
            raise VideoFailed("M7 editor insert source differs")
        rows.update(_by_id(inserts["inserts"], "asset_id"))

    creative = _by_id(visual["asset_directions"], "asset_id")
    assets = {}
    media_parts = []
    for cue in ordered:
        asset_id = cue["asset_id"]
        if asset_id is None or asset_id in assets:
            continue
        info = rows[asset_id]
        review = info.get("review") or {}
        assets[asset_id] = {
            **_fields(info, "width", "height", "sha256", "status"),
            "insert_intent": (
                _fields(info, "parent_shot_id", "source_span_id", "reason", "framing", "motion")
                if asset_id.startswith("I")
                else None
            ),
            "direction": _fields(
                creative.get(asset_id, {}),
                "purpose",
                "subject_action",
                "setting",
                "palette",
                "lighting",
                "depth_texture",
                "medium",
                "composition",
                "continuity_ids",
                "evidence_ids",
                "rationale",
                "risk_flags",
            ),
            # Keep scores and editorially relevant observations. Image
            # regeneration suggestions are not executable in M7; complete
            # original QA remains in M6 and warnings remain a publication gate.
            "review": {
                **_fields(
                    review,
                    "summary",
                    "requires_human_review",
                    "semantic_fit",
                    "continuity",
                    "aesthetics",
                    "framing",
                    "emotional_storytelling",
                    "source_integrity",
                ),
                "issues": [
                    _fields(issue, "code", "severity", "observation")
                    for issue in review.get("issues", [])
                    if (
                        info["status"] != "ready_for_review"
                        or issue.get("severity") != "minor"
                        or issue.get("code") != "anatomy"
                    )
                ],
                "minor_anatomy_observation_count": sum(
                    issue.get("severity") == "minor" and issue.get("code") == "anatomy"
                    for issue in review.get("issues", [])
                ),
            },
        }
        media_parts.extend(_image_parts(out, cue, info))

    # Resolve beat and unit IDs once. Narrative lines also occur in segments
    # and M5 spans; the exact M4 shot text is the canonical display authority.
    beats = {
        key: _fields(
            row,
            "function",
            "purpose",
            "narration_kind",
            "claims",
            "support_evidence_ids",
            "visual_intent",
            "audio_intent",
        )
        for key, row in original["beats"].items()
    }
    units = {
        row["unit_id"]: {
            **_fields(
                original["units"].get(row["unit_id"], {}),
                "beat_id",
                "kind",
                "start_char",
                "end_char",
                "parent_segment_index",
            ),
            **_fields(row, "shot_id", "timing_source", "start_sample", "end_sample"),
        }
        for row in timeline["units"]
    }
    shot_map = {
        key: {
            **_fields(
                row,
                "beat_id",
                "asset_id",
                "unit_ids",
                "visual_role",
                "narration_text_exact",
                "framing",
                "motion",
                "transition",
                "audio_intent",
                "hold_reason",
            ),
            "verse_intent": (
                _fields(
                    row["verse_overlay"],
                    "evidence_id",
                    "display_mode",
                    "layout",
                    "reading_intent",
                )
                if row.get("verse_overlay")
                else None
            ),
            "measured": _fields(
                audio_shots[key],
                "start_sample",
                "end_sample",
                "speech_end_sample",
            ),
            "performance_span_ids": [
                span_id for span_id, span in performance.items() if span["shot_id"] == key
            ],
        }
        for key, row in shots.items()
    }
    cues = [
        {
            **_fields(
                cue,
                "cue_id",
                "parent_shot_id",
                "asset_id",
                "asset_status",
                "start_frame",
                "end_frame",
                "start_sample",
                "end_sample",
                "verse_group",
            ),
            "m6_direction": _fields(
                m6_cues[cue["cue_id"]], "motion", "transition", "insert_intent", "source_span_id"
            ),
            "previous_cue_id": ordered[index - 1]["cue_id"] if index else None,
            "next_cue_id": ordered[index + 1]["cue_id"] if index + 1 < len(ordered) else None,
        }
        for index, cue in enumerate(ordered)
    ]
    research = original["research"]
    handoff = research["m2_handoff"]
    context = {
        "schema_version": "m7-cinematographer-context-v1",
        "episode": original["episode"],
        "pinned_runs": plan["pinned_runs"],
        "clock": _fields(
            plan,
            "fps",
            "width",
            "height",
            "sample_rate_hz",
            "total_samples",
            "duration_frames",
        ),
        "research": {
            "plan": research["plan"],
            "evidence_registry": research["evidence_registry"],
            "evidence_aliases": research["evidence_aliases"],
            "claim_mappings": research["claim_mappings"],
            "research_findings": research["research_findings"],
            "graph_context": research["graph_context"],
            "supplementary_context": research["supplementary_context"],
            "coverage": research["coverage"],
            "m2_handoff": _fields(
                handoff,
                "claim_to_evidence",
                "verified_evidence_ids",
                "essential_missing_claims",
                "nonessential_gaps",
                "readiness",
            ),
            "m2_questions": [
                _fields(q, "question_id", "status", "remaining_gaps", "supports")
                for q in research["m2_assessments"]
            ],
        },
        "beats": beats,
        "units": units,
        "treatment": original["treatment"],
        "storyboard_editorial_notes": original["storyboard_editorial_notes"],
        "shots": shot_map,
        "cues": cues,
        "performance_spans": performance,
        "measured_words": {
            "columns": ["spoken_text", "start_sample", "end_sample"],
            "by_shot": words,
        },
        "verse_groups": plan["verse_groups"],
        "visual_style": plan["visual_style"],
        "episode_look": visual["episode_look"],
        "assets": assets,
        "geometry": geometry,
        "transitions": transitions,
        "sequence_status": sequence.get("status"),
        "quality_warnings": plan["quality_warnings"],
        "audio_warnings": plan["audio_warnings"],
        "upstream_issues": original["upstream_issues"],
        "publication_blocked": plan["publication_blocked"],
    }
    return context, media_parts
