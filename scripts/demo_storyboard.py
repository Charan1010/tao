"""Run M4 storyboard planner from real M3 artifacts or explicit offline fixtures."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "runs"
FIXTURE_DIR = ROOT / "docs" / "Tao_M4" / "fixtures"
sys.path.insert(0, str(ROOT))

from backend.agents.storyboard import (  # noqa: E402
    StoryboardBeatContext,
    StoryboardContext,
    StoryboardFailed,
    StoryboardPlanner,
    persist_storyboard_result,
    prepare_storyboard_context,
)
from backend.core.config import LlmProvider, get_settings  # noqa: E402
from backend.providers.azure_llm import (  # noqa: E402
    LanguageModel,
    ScriptedLanguageModel,
    scripted_json,
)
from backend.providers.llm_factory import build_language_model  # noqa: E402
from backend.storage.interface import put_json, revision_key  # noqa: E402
from backend.storage.local import LocalArtifactStore  # noqa: E402

PAID_PROVIDERS = {"azure", "groq", "gemini", "xai"}


def _fixture_family(name: str) -> Path:
    if name not in {"gita", "katha"}:
        raise ValueError(f"Unknown fixture {name!r}")
    return FIXTURE_DIR / name


def _load_fixture(name: str) -> dict[str, Any]:
    base = _fixture_family(name)
    return {
        "script_bytes": (base / "script.json").read_bytes(),
        "script_context": json.loads((base / "script_context.json").read_text(encoding="utf-8")),
        "script_report": json.loads((base / "script_report.json").read_text(encoding="utf-8")),
        "source": {
            "mode": "fixture",
            "fixture": name,
            "m3_run_id": "51839237702",
            "m3_artifact_name": "fixtures",
            "m3_artifact_path": str(base),
        },
    }


def _configure_model(kind: str, model: str | None, authorize_paid_calls: bool) -> LanguageModel:
    if kind in PAID_PROVIDERS and not authorize_paid_calls:
        raise SystemExit(
            f"{kind} is a paid provider; pass --authorize-paid-calls to run billed requests."
        )
    settings = get_settings()
    if model:
        field = {
            "ollama": "ollama_model",
            "groq": "groq_model",
            "gemini": "gemini_model",
            "xai": "xai_model",
            "azure": "azure_openai_deployment",
        }
        settings = settings.model_copy(update={field[kind]: model})
    return build_language_model(
        settings, provider=LlmProvider(kind), authorize_paid=authorize_paid_calls
    )


def _classify_family(script: dict[str, Any], context: dict[str, Any]) -> str:
    probe = " ".join(
        [
            str(script.get("central_question") or ""),
            str((context.get("episode") or {}).get("question") or ""),
            str((context.get("episode") or {}).get("topic") or ""),
        ]
    ).lower()
    loci = [str(row.get("locus") or "") for row in (context.get("evidence_candidates") or [])]
    if "gita" in probe or any(locus.startswith("bg:") for locus in loci):
        return "gita"
    if (
        "katha" in probe
        or "upanishad" in probe
        or any(locus.startswith("up:katha.") for locus in loci)
    ):
        return "katha"
    return "unknown"


def _discover_m3_revisions(artifact_dir: Path) -> list[Path]:
    paths = sorted(artifact_dir.glob("artifacts/*/revisions/*/attempts/script-01/script.json"))
    if not paths:
        raise SystemExit(
            "No M3 script snapshots found under artifact dir; expected "
            "artifacts/<episode>/revisions/<rev>/attempts/script-01/script.json"
        )
    return [path.parent for path in paths]


def _episode_revision_from_script_attempt_dir(script_attempt_dir: Path) -> tuple[str, int, str]:
    revision_dir = script_attempt_dir.parents[1]
    episode_id = revision_dir.parents[1].name
    revision_token = revision_dir.name
    if len(revision_token) != 4 or not revision_token.isdigit():
        raise SystemExit(f"Invalid revision token in M3 path: {revision_dir}")
    try:
        uuid.UUID(episode_id)
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"Invalid episode id in M3 path: {episode_id!r}") from exc
    return episode_id, int(revision_token), revision_token


def _validate_snapshot_identity(
    *,
    episode_id: str,
    revision_token: str,
    script_context: dict[str, Any],
    script_report: dict[str, Any],
) -> None:
    context_provenance = script_context.get("provenance")
    report_provenance = script_report.get("provenance")
    candidates = []
    if isinstance(context_provenance, dict):
        candidates.append(context_provenance.get("source_episode_id"))
    if isinstance(report_provenance, dict):
        candidates.append(report_provenance.get("source_episode_id"))
    mismatched = [value for value in candidates if value and str(value) != episode_id]
    if mismatched:
        raise SystemExit(
            "M3 snapshot episode mismatch: "
            f"path episode {episode_id} vs provenance values {mismatched}"
        )
    expected_fragment = f"/revisions/{revision_token}"
    revision_paths = []
    if isinstance(context_provenance, dict):
        revision_paths.append(context_provenance.get("source_research_revision_dir"))
    if isinstance(report_provenance, dict):
        revision_paths.append(report_provenance.get("source_research_revision_dir"))
    for candidate in revision_paths:
        if candidate and expected_fragment not in str(candidate).replace("\\", "/"):
            raise SystemExit(
                "M3 snapshot revision mismatch: "
                f"path revision {revision_token} vs provenance path {candidate}"
            )


def _load_snapshot(
    script_attempt_dir: Path, *, m3_run_id: str, artifact_name: str
) -> dict[str, Any]:
    script_path = script_attempt_dir / "script.json"
    context_path = script_attempt_dir / "script_context.json"
    report_path = script_attempt_dir / "script_report.json"
    for path in (script_path, context_path, report_path):
        if not path.exists():
            raise SystemExit(f"Missing required M3 snapshot file: {path}")
    script_bytes = script_path.read_bytes()
    script_doc = json.loads(script_bytes)
    script_context = json.loads(context_path.read_text(encoding="utf-8"))
    script_report = json.loads(report_path.read_text(encoding="utf-8"))
    episode_id, revision, revision_token = _episode_revision_from_script_attempt_dir(
        script_attempt_dir
    )
    _validate_snapshot_identity(
        episode_id=episode_id,
        revision_token=revision_token,
        script_context=script_context,
        script_report=script_report,
    )
    return {
        "family": _classify_family(script_doc, script_context),
        "script_bytes": script_bytes,
        "script_context": script_context,
        "script_report": script_report,
        "episode_id": episode_id,
        "revision": revision,
        "source": {
            "mode": "m3_artifact",
            "m3_run_id": m3_run_id,
            "m3_artifact_name": artifact_name,
            "m3_artifact_path": str(script_attempt_dir),
            "m3_episode_id": episode_id,
            "m3_revision": int(revision_token),
        },
    }


def _select_workloads(
    snapshots: list[dict[str, Any]],
    *,
    episode_selection: str,
) -> list[dict[str, Any]]:
    if episode_selection == "all":
        return snapshots
    need = {"gita", "katha"} if episode_selection == "both" else {episode_selection}
    load_error_rows = [row for row in snapshots if "load_error" in row]
    selected: dict[str, list[dict[str, Any]]] = {family: [] for family in need}
    for row in snapshots:
        family = str(row.get("family") or "unknown")
        if family in need:
            selected[family].append(row)
    missing = sorted(need - set(selected.keys()))
    ambiguous = sorted(family for family in need if len(selected[family]) > 1)
    if ambiguous:
        details = []
        for family in ambiguous:
            ids = [f"{item.get('episode_id')}@{item.get('revision')}" for item in selected[family]]
            details.append(f"{family}: {ids}")
        raise SystemExit(
            "Ambiguous episode selection; multiple snapshots match requested families: "
            + "; ".join(details)
        )
    missing = sorted(family for family in need if not selected[family])
    if missing:
        if load_error_rows:
            ordered = [
                selected[key][0] for key in ("gita", "katha") if key in selected and selected[key]
            ]
            seen = {(row.get("episode_id"), row.get("revision")) for row in ordered}
            for row in load_error_rows:
                marker = (row.get("episode_id"), row.get("revision"))
                if marker in seen:
                    continue
                ordered.append(row)
                seen.add(marker)
            return ordered
        raise SystemExit(
            "Requested episode_selection "
            f"{episode_selection}, but missing episodes: {', '.join(missing)}"
        )
    return [selected[key][0] for key in ("gita", "katha") if key in selected]


def _visual_role(idx: int, total: int, beat: StoryboardBeatContext) -> str:
    if beat.quote_reveal:
        return "verse_card"
    if idx == 0:
        return "human_dilemma"
    if idx == total - 1:
        return "closing"
    intent_family = str(beat.visual_intent.get("family") or "")
    mapping = {
        "human_dilemma": "human_dilemma",
        "scriptural_narrative": "context",
        "verse_card": "verse_card",
        "modern_application": "application",
        "historical_context": "context",
        "quiet_reflection": "reflection",
        "transition": "metaphor",
    }
    return mapping.get(intent_family, "reflection")


def _scripted_storyboard(context: StoryboardContext) -> dict[str, Any]:
    units_by_beat: dict[str, list[str]] = {}
    unit_by_id = {unit.unit_id: unit for unit in context.units}
    for unit in context.units:
        units_by_beat.setdefault(unit.beat_id, []).append(unit.unit_id)
    assets: list[dict[str, Any]] = []
    shots: list[dict[str, Any]] = []
    beat_count = len(context.beats)
    asset_index = 1
    shot_index = 1
    motif_assets: dict[str, str] = {}
    for idx, beat in enumerate(context.beats):
        unit_ids = units_by_beat.get(beat.beat_id) or []
        if not unit_ids:
            continue
        role = _visual_role(idx, beat_count, beat)
        motif = str(beat.visual_intent.get("motif") or "").strip().lower()
        if beat.quote_reveal:
            asset_id = None
            verse_overlay = {
                "evidence_id": beat.quote_reveal.evidence_id,
                "display_mode": beat.quote_reveal.display_mode,
                "layout": "sequential_cards"
                if beat.quote_reveal.display_mode == "sanskrit_then_english"
                else "dark_card",
                "reading_intent": (
                    "Respect source readability; keep exact Sanskrit/English "
                    "payload and attribution."
                ),
            }
            shot_groups = [unit_ids]
        else:
            asset_id = motif_assets.get(motif)
            if asset_id is None:
                asset_id = f"A{asset_index:03d}"
                motif_assets[motif] = asset_id
                assets.append(
                    {
                        "asset_id": asset_id,
                        "image_prompt": (
                            f"Vertical cinematic still, {beat.visual_intent.get('description')}; "
                            "restrained original imagery, text-free surface, "
                            "no logos, no watermark."
                        ),
                        "continuity_note": str(
                            beat.visual_intent.get("motif") or "Maintain continuity."
                        ),
                    }
                )
                asset_index += 1
            verse_overlay = None
            shot_groups = []
            group: list[str] = []
            group_seconds = 0.0
            for unit_id in unit_ids:
                unit = unit_by_id[unit_id]
                projected = group_seconds + unit.speech_seconds_estimate
                if group and projected > 8.0:
                    shot_groups.append(group)
                    group = [unit_id]
                    group_seconds = unit.speech_seconds_estimate
                    continue
                group.append(unit_id)
                group_seconds = projected
                if group_seconds >= 6.5:
                    shot_groups.append(group)
                    group = []
                    group_seconds = 0.0
            if group:
                shot_groups.append(group)
        for group_idx, group in enumerate(shot_groups):
            if not group:
                continue
            shots.append(
                {
                    "shot_id": f"S{shot_index:03d}",
                    "unit_ids": group,
                    "visual_role": role,
                    "asset_id": asset_id,
                    "framing": (
                        "Portrait-safe composition with central subject "
                        "and readable negative space."
                    ),
                    "motion": "static" if group_idx == 0 else "slow_push",
                    "transition": "cut" if idx else "fade_in",
                    "audio_intent": {
                        "delivery": str(
                            beat.audio_intent.get("delivery") or "calm, clear narration"
                        ),
                        "ambience": "Subtle natural ambience; keep speech foreground.",
                        "music": (
                            "Optional sparse original atmospheric bed, very low under narration."
                        ),
                    },
                    "verse_overlay": verse_overlay if group_idx == 0 else None,
                    "extra_hold_seconds": 0.0,
                    "hold_reason": None,
                }
            )
            shot_index += 1
    return {
        "schema_version": "1",
        "aspect_ratio": context.profile.aspect_ratio,
        "treatment": {
            "concept": (
                "Human-scale philosophical reflection with one visual through-line "
                "and composed verse reveals."
            ),
            "palette": "Muted earth, charcoal, restrained indigo and natural greens.",
            "lighting": (
                "Soft natural progression from contemplative low contrast to gentle warmth."
            ),
            "continuity": (
                "Recur to the same motif and setting transitions; avoid unrelated visual jumps."
            ),
            "mood": "Reflective, lucid, calm.",
            "soundscape": (
                "Narration-forward, quiet ambience, optional unobtrusive original texture."
            ),
        },
        "assets": assets,
        "shots": shots,
        "editorial_notes": [
            "Scripted deterministic draft for offline regression; live mode must use "
            "provider output.",
            (
                "Pacing advisory shots budget: "
                f"{(context.source.get('advisory_shot_budget') or {}).get('min_shots', '?')}-"
                f"{(context.source.get('advisory_shot_budget') or {}).get('max_shots', '?')}."
            ),
        ],
    }


def _scripted_model_for(context: StoryboardContext) -> ScriptedLanguageModel:
    return ScriptedLanguageModel([scripted_json(_scripted_storyboard(context))])


async def _persist_failure(
    store: LocalArtifactStore,
    episode_id: str,
    revision: int,
    attempt: int,
    context: StoryboardContext,
    exc: StoryboardFailed,
    *,
    run_metadata: dict[str, Any],
) -> dict[str, str]:
    prefix = ("attempts", f"storyboard-{attempt:02d}")
    context_key = revision_key(episode_id, revision, *prefix, "storyboard_context.json")
    failure_key = revision_key(episode_id, revision, *prefix, "storyboard_failure.json")
    attempts_key = revision_key(episode_id, revision, *prefix, "storyboard_attempts.json")
    await put_json(store, context_key, context.model_dump(mode="json"))
    await put_json(
        store,
        failure_key,
        {
            "error": str(exc),
            "llm_usage": vars(exc.usage),
            "run_metadata": run_metadata,
        },
    )
    await put_json(store, attempts_key, {"attempts": exc.attempt_records})
    return {
        "storyboard_context": context_key,
        "storyboard_failure": failure_key,
        "storyboard_attempts": attempts_key,
    }


async def _persist_preflight_failure(
    store: LocalArtifactStore,
    episode_id: str,
    revision: int,
    attempt: int,
    *,
    message: str,
    run_metadata: dict[str, Any],
    stage: str,
) -> dict[str, str]:
    prefix = ("attempts", f"storyboard-{attempt:02d}")
    failure_key = revision_key(episode_id, revision, *prefix, "storyboard_failure.json")
    attempts_key = revision_key(episode_id, revision, *prefix, "storyboard_attempts.json")
    await put_json(
        store,
        failure_key,
        {
            "error": message,
            "stage": stage,
            "run_metadata": run_metadata,
        },
    )
    await put_json(
        store,
        attempts_key,
        {
            "attempts": [
                {
                    "attempt": attempt,
                    "stage": stage,
                    "error": message,
                }
            ]
        },
    )
    return {
        "storyboard_failure": failure_key,
        "storyboard_attempts": attempts_key,
    }


async def run_one(
    *,
    workload: dict[str, Any],
    llm_kind: str,
    llm: LanguageModel | None,
    out_dir: Path,
    aspect_ratio: str,
    run_mode: str,
) -> int:
    store = LocalArtifactStore(out_dir)
    episode_id = str(workload["episode_id"])
    revision = int(workload["revision"])
    try:
        uuid.UUID(episode_id)
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"Invalid episode_id in workload: {episode_id!r}") from exc
    run_metadata = {
        "mode": run_mode,
        "provider": llm_kind,
        "episode_family": workload.get("family"),
        "aspect_ratio": aspect_ratio,
        "m3_run_id": workload["source"].get("m3_run_id"),
        "m3_artifact_name": workload["source"].get("m3_artifact_name"),
    }
    if "load_error" in workload:
        keys = await _persist_preflight_failure(
            store,
            episode_id,
            revision,
            1,
            message=str(workload["load_error"]),
            run_metadata=run_metadata,
            stage="input_load",
        )
        print(
            f"FAIL mode={run_mode} provider={llm_kind} episode={episode_id} "
            f"aspect={aspect_ratio} error={workload['load_error']}"
        )
        print(f"failure artifacts: {keys}")
        return 1
    started = time.perf_counter()
    try:
        context = prepare_storyboard_context(
            script_json_bytes=workload["script_bytes"],
            script_context=workload["script_context"],
            script_report=workload["script_report"],
            source=workload["source"],
            aspect_ratio=aspect_ratio,  # type: ignore[arg-type]
        )
        model = llm
        if llm_kind == "scripted":
            model = _scripted_model_for(context)
        assert model is not None
        planner = StoryboardPlanner(model)
        result = await planner.create(context)
        elapsed = time.perf_counter() - started
        keys = await persist_storyboard_result(
            store,
            episode_id,
            revision,
            1,
            result,
            run_metadata={**run_metadata, "elapsed_seconds": elapsed},
        )
        print(
            f"PASS mode={run_mode} provider={llm_kind} episode={episode_id} "
            f"aspect={aspect_ratio} attempts={result.attempts} calls={result.usage.calls}"
        )
        print(f"artifacts: {out_dir / 'artifacts' / episode_id / 'revisions' / f'{revision:04d}'}")
        print(f"keys: {keys}")
        return 0
    except StoryboardFailed as exc:
        elapsed = time.perf_counter() - started
        keys = await _persist_failure(
            store,
            episode_id,
            revision,
            1,
            context,
            exc,
            run_metadata={**run_metadata, "elapsed_seconds": elapsed},
        )
        print(
            f"FAIL mode={run_mode} provider={llm_kind} episode={episode_id} "
            f"aspect={aspect_ratio} error={exc}"
        )
        print(f"failure artifacts: {keys}")
        return 1
    except Exception as exc:  # noqa: BLE001
        elapsed = time.perf_counter() - started
        keys = await _persist_preflight_failure(
            store,
            episode_id,
            revision,
            1,
            message=str(exc),
            run_metadata={**run_metadata, "elapsed_seconds": elapsed},
            stage="input_validation_or_provider",
        )
        print(
            f"FAIL mode={run_mode} provider={llm_kind} episode={episode_id} "
            f"aspect={aspect_ratio} error={exc}"
        )
        print(f"failure artifacts: {keys}")
        return 1


async def run(args: argparse.Namespace) -> int:
    out_dir = args.out.resolve()
    llm: LanguageModel | None = None
    run_mode = "offline-scripted" if args.llm == "scripted" else "live-provider"
    if args.llm != "scripted":
        llm = _configure_model(args.llm, args.model, args.authorize_paid_calls)
    workloads: list[dict[str, Any]] = []
    if args.fixture_mode:
        if args.llm != "scripted":
            raise SystemExit("--fixture-mode requires --llm scripted")
        fixtures = ["gita", "katha"] if args.fixture == "both" else [args.fixture]
        for name in fixtures:
            loaded = _load_fixture(name)
            script_doc = json.loads(loaded["script_bytes"])
            loaded["episode_id"] = str(loaded["script_context"]["provenance"]["source_episode_id"])
            loaded["revision"] = 1
            loaded["family"] = _classify_family(script_doc, loaded["script_context"])
            workloads.append(loaded)
        run_mode = "offline-fixture"
    elif args.m3_artifact_dir:
        if not args.m3_run_id:
            raise SystemExit("--m3-run-id is required when using --m3-artifact-dir")
        artifact_dir = args.m3_artifact_dir.resolve()
        if not artifact_dir.exists():
            raise SystemExit(f"M3 artifact directory does not exist: {artifact_dir}")
        artifact_name = args.m3_artifact_name or f"azure-m3-scriptwriter-runs-{args.m3_run_id}"
        snapshots: list[dict[str, Any]] = []
        for script_attempt_dir in _discover_m3_revisions(artifact_dir):
            try:
                snapshots.append(
                    _load_snapshot(
                        script_attempt_dir,
                        m3_run_id=args.m3_run_id,
                        artifact_name=artifact_name,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                try:
                    episode_id, revision, _ = _episode_revision_from_script_attempt_dir(
                        script_attempt_dir
                    )
                except Exception:  # noqa: BLE001
                    continue
                snapshots.append(
                    {
                        "family": "unknown",
                        "episode_id": episode_id,
                        "revision": revision,
                        "source": {
                            "mode": "m3_artifact",
                            "m3_run_id": args.m3_run_id,
                            "m3_artifact_name": artifact_name,
                            "m3_artifact_path": str(script_attempt_dir),
                            "m3_episode_id": episode_id,
                            "m3_revision": revision,
                        },
                        "load_error": str(exc),
                    }
                )
        workloads.extend(_select_workloads(snapshots, episode_selection=args.episode_selection))
    else:
        raise SystemExit("Provide --fixture-mode or --m3-artifact-dir")

    code = 0
    for workload in workloads:
        rc = await run_one(
            workload=workload,
            llm_kind=args.llm,
            llm=llm,
            out_dir=out_dir,
            aspect_ratio=args.aspect_ratio,
            run_mode=run_mode,
        )
        code = code or rc
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", choices=["both", "gita", "katha"], default="both")
    parser.add_argument(
        "--llm",
        choices=["scripted", "azure", "ollama", "groq", "gemini", "xai"],
        default="scripted",
    )
    parser.add_argument("--model", default=None, help="provider model/deployment override")
    parser.add_argument("--authorize-paid-calls", action="store_true")
    parser.add_argument("--fixture-mode", action="store_true")
    parser.add_argument(
        "--m3-artifact-dir",
        type=Path,
        default=None,
        help=(
            "downloaded M3 artifact folder containing "
            "artifacts/<episode>/revisions/*/attempts/script-01"
        ),
    )
    parser.add_argument(
        "--m3-run-id",
        default=None,
        help="explicit M3 artifact run ID (required for live artifact mode)",
    )
    parser.add_argument(
        "--m3-artifact-name",
        default="",
        help="optional explicit M3 artifact name for provenance",
    )
    parser.add_argument(
        "--episode-selection",
        choices=["both", "gita", "katha", "all"],
        default="both",
        help="which episodes to select from M3 artifact mode",
    )
    parser.add_argument("--aspect-ratio", choices=["9:16", "16:9"], default="9:16")
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"where run outputs go (default: {DEFAULT_OUT.relative_to(ROOT)}/, git-ignored)",
    )
    ns = parser.parse_args()
    return asyncio.run(run(ns))


if __name__ == "__main__":
    raise SystemExit(main())
