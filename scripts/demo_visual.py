"""M6 manual integration: pinned source artifacts, synthetic fixtures, or one paid smoke."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.agents.visual_cinematic import cut_candidates  # noqa: E402
from backend.agents.visual_context import (  # noqa: E402
    M3_FILES,
    M4_FILES,
    M5_FILES,
    VisualContext,
    VisualFailed,
    canonical_bytes,
    prepare_visual_context,
    read_object,
    sha256,
)
from backend.agents.visual_director import baseline_direction  # noqa: E402
from backend.agents.visual_pipeline import VisualLimits, prepare_resume, run_visual_pipeline  # noqa: E402
from backend.agents.visual_style import STYLE_NAMES, style_prompt_errors, with_style  # noqa: E402
from backend.core.config import LlmProvider, get_settings  # noqa: E402
from backend.providers.azure_image import (  # noqa: E402
    AzureFluxImageProvider,
    FixtureImageProvider,
    ImageRequest,
    validate_image,
)
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json  # noqa: E402
from backend.providers.llm_factory import build_language_model  # noqa: E402
from backend.storage.episode_selection import select_episode_rows  # noqa: E402
from backend.storage.local import LocalArtifactStore  # noqa: E402

FIXTURE_M34 = ROOT / "docs" / "Tao_M5" / "fixtures"


def _read_files(directory: Path, names: tuple[str, ...]) -> dict[str, bytes]:
    return {name: (directory / name).read_bytes() for name in names}


def _selected_families(selection: str) -> list[str]:
    if selection in {"both", "all"}:
        return ["gita", "katha"]
    if selection not in {"gita", "katha"}:
        raise VisualFailed("Fixture mode supports all, both, gita or katha only")
    return [selection]


def _safe_read(root: Path, path: Path) -> bytes:
    if not path.resolve().is_relative_to(root.resolve()):
        raise VisualFailed("Artifact path escapes snapshot root")
    return path.read_bytes()


def _discover_storyboards(root: Path, selection: str) -> list[tuple[str, str, Path]]:
    discovered = []
    for path in sorted(root.glob("artifacts/*/revisions/*/attempts/storyboard-01")):
        episode, revision = path.parents[3].name, path.parents[1].name
        if not re.fullmatch(r"[0-9]{4}", revision) or int(revision) == 0:
            raise VisualFailed("Invalid revision in M4 artifact")
        if not path.resolve().is_relative_to(root.resolve()) or not path.is_dir():
            raise VisualFailed("Unsafe storyboard artifact path")
        discovered.append({"episode_id": episode, "revision": int(revision), "path": path})
    try:
        selected = select_episode_rows(discovered, selection)
    except ValueError as exc:
        raise VisualFailed(str(exc)) from exc
    return [(r["episode_id"], f"{r['revision']:04d}", r["path"]) for r in selected]


def fixture_context(family: str) -> VisualContext:
    m34 = read_object((FIXTURE_M34 / "manifest.json").read_bytes())
    metadata = m34["episodes"][family]
    files = _read_files(FIXTURE_M34 / family, (*M3_FILES, *M4_FILES))
    for name, b in files.items():
        if sha256(b) != metadata["files"][name]["sha256"]:
            raise VisualFailed("Pinned fixture M3/M4 hash mismatch")
    # No additional private run data is committed. Build an explicitly synthetic M2
    # envelope from the public, already checked-in M3 curated fixture; live mode
    # requires the original M2 snapshot. M5 is optional and absent in this fixture.
    sc = read_object(files["script_context.json"])
    provenance = sc["provenance"]
    revalidated = set(provenance["revalidated_evidence_ids"])
    raw_evidence = [row for row in sc["evidence_candidates"] if row["evidence_id"] in revalidated]
    files["m2_evidence.json"] = canonical_bytes(
        {
            "fixture_derived": True,
            "evidence": raw_evidence,
            "scriptwriter_handoff": {
                "questions": sc["research_findings"],
                "claim_to_evidence": sc["claim_mappings"],
            },
            "assessments": [],
            "package_assessment": sc["coverage"],
            "notes": ["Synthetic envelope from already public M3 fixture; not a live M2 result."],
            "sufficient": sc["coverage"]["readiness"] == "ready_for_scripting",
        }
    )
    files["m2_research_plan.json"] = canonical_bytes({"fixture_derived": True, **sc["episode"]})
    files["m2_mcp_receipts_index.json"] = canonical_bytes(
        {
            "fixture_derived": True,
            "receipts": [{"receipt_id": i} for i in provenance["source_receipt_ids"]],
        }
    )
    return prepare_visual_context(
        files,
        episode_id=metadata["episode_id"],
        revision=int(metadata["revision"]),
        m2_run_id=provenance["source_run"].rstrip("/").split("/")[-1],
        m3_run_id=m34["m3_run_id"],
        m4_run_id=m34["m4_run_id"],
        fixture=True,
    )


def _snapshot_path(root: Path, episode: str, revision: str, stage: str) -> Path:
    candidates = root / "artifacts" / episode / "revisions" / revision / "attempts"
    return candidates / f"{stage}-01"


def artifact_contexts(args: argparse.Namespace) -> list[VisualContext]:
    if not all((args.m2_snapshot_root, args.m3_snapshot_root, args.m4_snapshot_root)):
        raise VisualFailed("Explicit M2, M3 and M4 snapshot roots required")
    if bool(args.m5_snapshot_root) != bool(args.m5_run_id):
        raise VisualFailed("Optional M5 run and snapshot root must be supplied together")
    contexts = []
    for episode, revision, path in _discover_storyboards(
        args.m4_snapshot_root, args.episode_selection
    ):
        m2 = _snapshot_path(args.m2_snapshot_root, episode, revision, "research")
        m3 = _snapshot_path(args.m3_snapshot_root, episode, revision, "script")
        raw = {
            "m2_evidence.json": _safe_read(args.m2_snapshot_root, m2 / "evidence.json"),
            "m2_mcp_receipts_index.json": _safe_read(
                args.m2_snapshot_root, m2 / "mcp_receipts_index.json"
            ),
            "m2_research_plan.json": _safe_read(
                args.m2_snapshot_root, m2.parents[1] / "research_plan.json"
            ),
            **{name: _safe_read(args.m3_snapshot_root, m3 / name) for name in M3_FILES},
            **{name: _safe_read(args.m4_snapshot_root, path / name) for name in M4_FILES},
        }
        if args.m5_snapshot_root:
            m5 = _snapshot_path(args.m5_snapshot_root, episode, revision, "audio")
            raw.update({name: _safe_read(args.m5_snapshot_root, m5 / name) for name in M5_FILES})
            tl = read_object(raw["audio_timeline.json"])
            if (
                sha256(_safe_read(args.m5_snapshot_root, m5 / "narration.wav"))
                != tl["audio"]["sha256"]
            ):
                raise VisualFailed("M5 WAV hash mismatch")
        contexts.append(
            prepare_visual_context(
                raw,
                episode_id=episode,
                revision=int(revision),
                m2_run_id=args.m2_run_id,
                m3_run_id=args.m3_run_id,
                m4_run_id=args.m4_run_id,
                m5_run_id=args.m5_run_id,
            )
        )
    return contexts


async def run(args: argparse.Namespace) -> int:
    args.out_dir.mkdir(parents=True, exist_ok=True)
    style_mode = getattr(args, "visual_style", "0")
    summary = {
        "input_mode": args.input_mode,
        "director_mode": args.director_mode,
        "visual_style_mode": style_mode,
        "results": [],
    }
    try:
        if style_mode not in STYLE_NAMES or (
            style_mode != "0" and (args.director_mode != "llm" or args.input_mode == "smoke")
        ):
            raise VisualFailed("New visual style requires LLM direction and non-smoke input")
        if args.cinematic_refine and args.input_mode != "artifact":
            raise VisualFailed("Cinematic refinement requires live artifact mode")
        if (args.resume_snapshot_root or args.resume_run_id) and args.input_mode != "artifact":
            raise VisualFailed("Resume is supported only for artifact input")
        if args.input_mode == "fixture":
            if args.llm != "scripted" or args.review_mode != "human" or args.authorize_paid_calls:
                raise VisualFailed("Fixture mode is offline only; use scripted and human review")
            provider = FixtureImageProvider()
            contexts = [fixture_context(f) for f in _selected_families(args.episode_selection)]
        else:
            if not args.authorize_paid_calls:
                raise VisualFailed("Explicit authorization required for live image/model calls")
            settings = get_settings()
            provider = AzureFluxImageProvider(
                url=settings.azure_flux_url or "",
                model=settings.azure_flux_deployment or "FLUX.2-pro",
                api_key=settings.azure_flux_api_key.get_secret_value()
                if settings.azure_flux_api_key
                else "",
                authorize_paid=True,
            )
            if args.input_mode == "smoke":
                result = await provider.generate(
                    ImageRequest(
                        "smoke",
                        "A quiet broad riverbank at dawn, a small tree, painterly natural "
                        "texture, calm warm light, portrait composition, no readable writing.",
                        1152,
                        2048,
                        42,
                    )
                )
                props = validate_image(result.data, expected=(1152, 2048))
                name = "smoke.png" if props["format"] == "PNG" else "smoke.jpg"
                (args.out_dir / name).write_bytes(result.data)
                summary["results"] = [
                    {
                        "status": "ready_for_review",
                        **props,
                        "file": name,
                        "request_id": result.request_id,
                        "model": result.model,
                        "response_shape": result.response_shape,
                        "usage": result.usage,
                    }
                ]
                return 0
            contexts = artifact_contexts(args)
            if args.llm != "azure" and (args.director_mode == "llm" or args.review_mode != "human"):
                raise VisualFailed("Live LLM direction/review requires Azure provider")
        contexts = [with_style(c, style_mode) for c in contexts]
        if bool(args.resume_snapshot_root) != bool(args.resume_run_id):
            raise VisualFailed("Resume run ID and snapshot root must be supplied together")
        if args.resume_run_id and args.input_mode != "artifact":
            raise VisualFailed("Resume is supported only for explicit artifact input")
        # Preflight every selected resume before any paid calls.
        resumes = {}
        if args.resume_snapshot_root:
            previous = LocalArtifactStore(args.resume_snapshot_root)
            for context in contexts:
                existing = await prepare_resume(
                    context, previous, provider, run_id=args.resume_run_id, mode=args.director_mode
                )
                if existing is not None:
                    resumes[(context.episode_id, context.revision)] = existing
        if args.cinematic_refine:
            if args.director_mode != "llm" or args.review_mode == "human":
                raise VisualFailed("Cinematic generation requires LLM direction and review")
            for context in contexts:
                cut_candidates(context)

        # Existing cached candidates do not consume a new image submission.
        if (
            sum(
                len(c.assets) - len(resumes[(c.episode_id, c.revision)].records)
                if (c.episode_id, c.revision) in resumes
                else len(c.assets)
                for c in contexts
            )
            > args.max_images
        ):
            raise VisualFailed("Image budget below the number of selected unique assets")
        store = LocalArtifactStore(args.out_dir)
        remaining = args.max_images
        for i, context in enumerate(contexts):
            if args.input_mode == "fixture":
                plan = baseline_direction(context)
                # A synthetic offline fixture verifies wires, not creative output.
                # Use explicit stand-ins for conflicting legacy M4 rendering text.
                for row in plan["asset_directions"]:
                    if style_prompt_errors(context, row["image_prompt"]):
                        row["image_prompt"] = (
                            "Synthetic fixture for approved asset " + row["asset_id"]
                        )
                llm = ScriptedLanguageModel([scripted_json(plan)])
                review = None
            else:
                settings = get_settings()
                if args.model:
                    settings = settings.model_copy(update={"azure_openai_deployment": args.model})
                # Separate M6 budgets: one episode director, image review and
                # bounded correction, one sequence assessment; no scene rewrites.
                n = len(context.assets)
                settings = settings.model_copy(
                    update={
                        "llm_max_calls": max(settings.llm_max_calls, 2 * n + 12),
                        "llm_max_total_tokens": max(
                            settings.llm_max_total_tokens, 80_000 + 55_000 * n
                        ),
                    }
                )
                llm = (
                    build_language_model(settings, provider=LlmProvider.AZURE, authorize_paid=True)
                    if args.director_mode == "llm"
                    else None
                )
                review = (
                    build_language_model(settings, provider=LlmProvider.AZURE, authorize_paid=True)
                    if args.review_mode != "human"
                    else None
                )
            # Keep enough budget reserved for the rest of the selected episodes.
            reserve = sum(
                len(c.assets) - len(resumes[(c.episode_id, c.revision)].records)
                if (c.episode_id, c.revision) in resumes
                else len(c.assets)
                for c in contexts[i + 1 :]
            )
            if args.cinematic_refine and args.review_mode == "llm_repair":
                current_base = len(context.assets) - (
                    len(resumes[(context.episode_id, context.revision)].records)
                    if (context.episode_id, context.revision) in resumes
                    else 0
                )
                # Later episodes keep up to two optional repairs each after
                # all their mandatory base stills are reserved.
                reserve += min(
                    max(0, remaining - reserve - current_base), 2 * len(contexts[i + 1 :])
                )
            limit = max(0, remaining - reserve)
            result = await run_visual_pipeline(
                context,
                store,
                director=llm,
                mode=args.director_mode,
                provider=provider,
                review_model=review,
                limits=VisualLimits(
                    max_images=limit, max_repairs=2 if args.review_mode == "llm_repair" else 0
                ),
                attempt=args.attempt,
                resume=resumes.get((context.episode_id, context.revision)),
                cinematic_refine=args.cinematic_refine,
            )
            remaining -= result.report.get("attempted_images", 0)
            summary["results"].append(result.report)
            print(
                f"M6 {context.episode_id}/{context.revision:04d}: {result.report['status']}; "
                f"ready={result.report.get('ready_count', 0)}/{len(context.assets)}, "
                f"new={result.report.get('new_images', 0)}, "
                f"cache={result.report.get('cache_hits', 0)}"
            )
            for row in result.manifest.get("assets", []):
                if row["status"] != "ready_for_review":
                    review = row.get("review", {})
                    print(
                        f"  {row['asset_id']}: {row['status']}; "
                        f"{row.get('error') or review.get('status') or row.get('missing_refs')}"
                    )
                    for entry in review.get("review_attempts", []):
                        for err in entry.get("validation_errors", []):
                            print(
                                "    review field:",
                                ".".join(map(str, err.get("loc", []))),
                                err.get("type"),
                            )

        return (
            0
            if all(
                r["status"] in {"ready_for_review", "ready_with_warnings"}
                for r in summary["results"]
            )
            else 1
        )
    except Exception as exc:  # noqa: BLE001
        # Known failures contain sanitized operational messages. Unknown exceptions may
        # contain transport URLs/credentials, so record only exception class.
        from backend.providers.azure_image import ImageFailed

        error = (
            str(exc)
            if isinstance(exc, (VisualFailed, ImageFailed, FileNotFoundError))
            else type(exc).__name__
        )
        summary["error"] = error
        if isinstance(exc, ImageFailed):
            summary["request_id"] = exc.request_id
            summary["uncertain"] = exc.uncertain
        print("M6 failed:", error, file=sys.stderr)
        return 1
    finally:
        (args.out_dir / "m6_visual_run_summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input-mode", choices=["fixture", "artifact", "smoke"], default="fixture")
    p.add_argument(
        "--episode-selection",
        default="all",
        help="all, legacy both/gita/katha, or canonical UUID[/revision]",
    )
    p.add_argument("--director-mode", choices=["deterministic", "llm"], default="llm")
    p.add_argument("--llm", choices=["scripted", "azure"], default="scripted")
    p.add_argument("--model")
    p.add_argument("--review-mode", choices=["human", "llm", "llm_repair"], default="human")
    p.add_argument("--max-images", type=int, choices=range(1, 61), default=13)
    p.add_argument("--attempt", type=int, default=1)
    for stage in ["m2", "m3", "m4", "m5"]:
        p.add_argument(f"--{stage}-snapshot-root", type=Path)
        p.add_argument(f"--{stage}-run-id")
    p.add_argument("--cinematic-refine", action="store_true")
    p.add_argument(
        "--visual-style",
        choices=STYLE_NAMES,
        default="0",
        help=(
            "0 current; 1 rich golden silhouette; 2 minimal atmospheric silhouette; "
            "3 soft animated illustration"
        ),
    )
    p.add_argument("--resume-snapshot-root", type=Path)
    p.add_argument("--resume-run-id")
    p.add_argument("--authorize-paid-calls", action="store_true")
    p.add_argument("--out-dir", type=Path, default=ROOT / "runs")
    return asyncio.run(run(p.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
