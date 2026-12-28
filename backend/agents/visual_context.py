"""M6: join immutable research, script, storyboard and optional measured narration."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from backend.agents.audio import prepare_audio_context

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs" / "Tao_M6"
M3_FILES = ("script.json", "script_context.json", "script_report.json")
M4_FILES = ("storyboard.json", "storyboard_context.json", "storyboard_report.json")
M2_FILES = ("m2_evidence.json", "m2_research_plan.json", "m2_mcp_receipts_index.json")
M5_FILES = ("audio_timeline.json", "audio_direction.json")


class VisualFailed(RuntimeError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n").encode()


def read_object(data: bytes) -> dict[str, Any]:
    value = json.loads(data)
    if not isinstance(value, dict):
        raise VisualFailed("Expected JSON object")
    return value


def by_id(rows: list[dict], key: str) -> dict[str, dict]:
    result: dict[str, dict] = {}
    for row in rows:
        i = row.get(key)
        if not isinstance(i, str) or not i or i in result:
            raise VisualFailed(f"Invalid or duplicate {key}")
        result[i] = row
    return result


@dataclass(frozen=True)
class VisualContext:
    payload: dict[str, Any]
    raw_files: dict[str, bytes]

    @property
    def episode_id(self) -> str:
        return self.payload["source"]["episode_id"]

    @property
    def revision(self) -> int:
        return self.payload["source"]["revision"]

    @property
    def assets(self) -> list[dict]:
        return self.payload["assets"]

    @property
    def shots(self) -> list[dict]:
        return self.payload["ordered_shots"]


def prepare_visual_context(
    files: dict[str, bytes],
    *,
    episode_id: str,
    revision: int,
    m2_run_id: str,
    m3_run_id: str,
    m4_run_id: str,
    m5_run_id: str | None = None,
    fixture: bool = False,
    source_id_kind: Literal["github_actions", "application"] = "github_actions",
) -> VisualContext:
    UUID(episode_id)

    def valid_run_id(value: str) -> bool:
        if source_id_kind == "github_actions":
            return str(value).isdigit()
        if source_id_kind != "application":
            return False
        try:
            return str(UUID(value)) == value
        except (ValueError, TypeError, AttributeError):
            return False

    if revision < 1 or not all(valid_run_id(x) for x in (m2_run_id, m3_run_id, m4_run_id)):
        raise VisualFailed("Explicit episode/revision and valid source run IDs required")
    if bool(m5_run_id) != all(name in files for name in M5_FILES):
        raise VisualFailed("Optional M5 requires both direction and timeline plus pinned run ID")
    if m5_run_id and not valid_run_id(m5_run_id):
        raise VisualFailed("Invalid M5 run ID")
    required = (*M2_FILES, *M3_FILES, *M4_FILES)
    if any(name not in files for name in required):
        raise VisualFailed("Incomplete M2/M3/M4 source snapshot")
    data = {k: read_object(v) for k, v in files.items()}
    hashes = {k: sha256(v) for k, v in files.items()}
    m2, plan, receipts = (data[n] for n in M2_FILES)
    if m2.get("fixture_derived") and not fixture:
        raise VisualFailed("Synthetic M2 is allowed only in fixture mode")
    script, sc, sr = (data[n] for n in M3_FILES)
    sb, bc, br = (data[n] for n in M4_FILES)
    prov = sc.get("provenance") or {}
    if prov.get("source_episode_id") != episode_id:
        raise VisualFailed("M2/M3 episode mismatch")
    if str(prov.get("source_run", "")).rstrip("/").split("/")[-1] != m2_run_id:
        raise VisualFailed("M2 run does not match M3 provenance")
    source = bc.get("source") or {}
    if source_id_kind == "application" and (
        source.get("source_id_kind") != "application"
        or source.get("approved_script_sha256") != hashes["script.json"]
    ):
        raise VisualFailed("Application source does not identify the exact approved script")
    if (
        source.get("m3_episode_id") != episode_id
        or source.get("m3_revision") != revision
        or str(source.get("m3_run_id")) != m3_run_id
        or sb.get("source") != source
        or br.get("source") != source
    ):
        raise VisualFailed("M3/M4 source identity mismatch")
    if script.get("readiness") != "draft_for_review":
        raise VisualFailed("Source research/script not ready for visual planning")
    if any(i.get("severity") == "fatal" for r in (sr, br) for i in r.get("issues", [])):
        raise VisualFailed("Upstream report contains fatal issues")
    # Reuse the exact M5 canonical-text and source checks without any speech/model call.
    ac = prepare_audio_context(
        script_json_bytes=files["script.json"],
        script_context=sc,
        script_report=sr,
        storyboard_context=bc,
        storyboard=sb,
        storyboard_report=br,
        source={"episode_id": episode_id, "revision": revision, "m4_run_id": m4_run_id},
        source_file_hashes={
            "script_json_sha256": hashes["script.json"],
            "script_context_sha256": hashes["script_context.json"],
            "script_report_sha256": hashes["script_report.json"],
            "storyboard_sha256": hashes["storyboard.json"],
            "storyboard_context_sha256": hashes["storyboard_context.json"],
            "storyboard_report_sha256": hashes["storyboard_report.json"],
        },
    )
    beats = by_id(script["story_beats"], "beat_id")
    units = by_id(bc["units"], "unit_id")
    shots = sb["shots"]
    shot_map = by_id(shots, "shot_id")
    assets = by_id(sb["assets"], "asset_id")
    ordered_unit_ids = [uid for row in shots for uid in row["unit_ids"]]
    if ordered_unit_ids != list(units):
        raise VisualFailed("Storyboard units missing, duplicated or out of order")
    for s in shots:
        if s["asset_id"] is None:
            if s["visual_role"] != "verse_card" or not s.get("verse_overlay"):
                raise VisualFailed("Null asset is allowed only for verified verse cards")
        elif s["asset_id"] not in assets:
            raise VisualFailed("Shot references unknown asset")
    # Source-qualified evidence IDs; same underlying records share a canonical identity.
    raw_m2 = by_id(m2["evidence"], "evidence_id")
    curated = by_id(sc["evidence_candidates"], "evidence_id")
    receipts_seen = {r["receipt_id"] for r in raw_m2.values()}
    receipt_rows = receipts.get("receipts") or receipts.get("entries") or []
    if isinstance(receipt_rows, list):
        receipts_seen.update(r.get("receipt_id") for r in receipt_rows if isinstance(r, dict))
    # Promoted M3 evidence may be drawn from a verified supplementary receipt.
    expected_receipts = set(prov.get("source_receipt_ids") or [])
    if not receipts_seen.issubset(expected_receipts):
        raise VisualFailed("M2 evidence receipt not in pinned M3 provenance")
    evidence_registry = {f"M2:{k}": v for k, v in raw_m2.items()}
    aliases = {}
    for k, v in curated.items():
        alias = next(
            (
                f"M2:{i}"
                for i, r in raw_m2.items()
                if r.get("locus") == v.get("locus") and r.get("receipt_id") == v.get("receipt_id")
            ),
            None,
        )
        # Keep differences between curated and raw source, not duplicate equal values.
        full_id = f"M3:{k}"
        if alias:
            aliases[full_id] = alias
            evidence_registry[full_id] = {
                "source_ref": alias,
                **{n: x for n, x in v.items() if evidence_registry[alias].get(n) != x},
            }
        else:
            evidence_registry[full_id] = v
    for beat in beats.values():
        ids = list(beat.get("support_evidence_ids") or [])
        for claim in beat.get("claims") or []:
            ids.extend(claim.get("support_evidence_ids") or [])
        if set(ids) - set(curated):
            raise VisualFailed("Unknown beat evidence ID")
    optional_audio = None
    if m5_run_id:
        tl, direction = (data[n] for n in M5_FILES)
        ts = tl["source"]
        if (
            ts["episode_id"] != episode_id
            or ts["revision"] != revision
            or str(ts.get("m3_run_id")) != m3_run_id
            or (ts.get("m4_run_id") is not None and str(ts["m4_run_id"]) != m4_run_id)
            or tl["status"] != "ready"
            or (tl["synthetic"] and not fixture)
            or ts["source_hashes"] != ac.source_hashes
            or direction["source_hashes"] != ac.source_hashes
        ):
            raise VisualFailed("M5 source mismatch or invalid measured timeline")
        audio_shots = tl["shots"]
        if [(s["shot_id"], s["asset_id"]) for s in audio_shots] != [
            (s["shot_id"], s["asset_id"]) for s in shots
        ]:
            raise VisualFailed("M5 shot/asset mismatch")
        if (
            not audio_shots
            or audio_shots[0]["start_sample"] != 0
            or audio_shots[-1]["end_sample"] != tl["audio"]["total_samples"]
            or any(s["start_sample"] >= s["end_sample"] for s in audio_shots)
            or any(
                a["end_sample"] != b["start_sample"]
                for a, b in zip(audio_shots, audio_shots[1:], strict=False)
            )
        ):
            raise VisualFailed("M5 timeline is not contiguous")
        optional_audio = {
            "timing_kind": "synthetic_fixture" if tl["synthetic"] else "measured",
            "audio": tl["audio"],
            "shots": audio_shots,
            "directions": [
                {k: v for k, v in row.items() if k != "text"}
                for row in direction["performance_spans"]
            ],
            "warnings": tl["warnings"],
        }
    # Each asset is once; shot and beat context joined through IDs.
    asset_rows = []
    for aid, asset in assets.items():
        use = [s for s in shots if s["asset_id"] == aid]
        if not use:
            continue
        asset_rows.append(
            {
                **asset,
                "shot_ids": [s["shot_id"] for s in use],
                "beat_ids": list(dict.fromkeys(s["beat_id"] for s in use)),
                "neighbor_shot_ids": list(
                    dict.fromkeys(
                        shots[j]["shot_id"]
                        for i, s in enumerate(shots)
                        if s["asset_id"] == aid
                        for j in (i - 1, i + 1)
                        if 0 <= j < len(shots)
                    )
                ),
            }
        )
    if len(asset_rows) > 48:
        raise VisualFailed("Asset count exceeds M4 contract")
    payload = {
        "schema_version": "1",
        "source": {
            "episode_id": episode_id,
            "revision": revision,
            "m2_run_id": m2_run_id,
            "m3_run_id": m3_run_id,
            "m4_run_id": m4_run_id,
            "m5_run_id": m5_run_id,
            **({"source_id_kind": "application"} if source_id_kind == "application" else {}),
            "fixture": fixture,
            "sha256": hashes,
        },
        "episode": {
            **{
                k: v
                for k, v in script.items()
                if k not in {"story_beats", "canonical_spoken_sequence"}
            },
            "research_episode": sc["episode"],
        },
        "research": {
            "plan": plan,
            "m2_handoff": m2["scriptwriter_handoff"],
            "m2_assessments": m2["assessments"],
            "m2_package_assessment": m2["package_assessment"],
            "m2_notes": m2["notes"],
            "m2_sufficient": m2["sufficient"],
            "evidence_registry": evidence_registry,
            "evidence_aliases": aliases,
            **{
                k: sc[k]
                for k in (
                    "research_findings",
                    "claim_mappings",
                    "graph_context",
                    "supplementary_context",
                    "coverage",
                    "provenance",
                )
            },
        },
        "beats": beats,
        "units": units,
        "canonical_segments": script["canonical_spoken_sequence"]["segments"],
        "profile": sb["profile"],
        "treatment": sb["treatment"],
        "ordered_shots": shots,
        "assets": asset_rows,
        "storyboard_editorial_notes": sb["editorial_notes"],
        "upstream_issues": {"script": sr["issues"], "storyboard": br["issues"]},
        "optional_audio": optional_audio,
        "warnings": (
            ["M2 partial research; preserve M3 accepted script and open gaps"]
            if not m2.get("sufficient")
            else []
        )
        + [
            f"Unused declared asset {i}"
            for i in assets
            if not any(s["asset_id"] == i for s in shot_map.values())
        ],
        "capabilities": {
            "model_family": "FLUX.2-pro",
            "media": "still",
            "max_references": 2,
            "generation_presets": ["standard"],
            "generated_legible_text": False,
            "timing_owned_by_m5_m7": True,
        },
    }
    return VisualContext(payload, files)
