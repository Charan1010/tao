"""Run M5 narration/timing from fixture inputs or explicit M3+M4 artifact snapshots."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "runs"
FIXTURE_DIR = ROOT / "docs" / "Tao_M5" / "fixtures"
sys.path.insert(0, str(ROOT))

from backend.agents.audio import (  # noqa: E402
    AudioFailed,
    persist_audio_failure,
    persist_audio_result,
    run_audio_pipeline,
)
from backend.providers.azure_speech import (  # noqa: E402
    AzureSpeechSynthesizer,
    FakeSpeechSynthesizer,
)
from backend.storage.interface import sha256_hex  # noqa: E402
from backend.storage.local import LocalArtifactStore  # noqa: E402


def _read_json(path: Path) -> dict[str, Any]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise SystemExit(f"Expected JSON object in {path}")
    return loaded


def _fixture_payload(name: str) -> dict[str, Any]:
    if name not in {"gita", "katha"}:
        raise SystemExit(f"Unknown fixture {name!r}")
    manifest = _read_json(FIXTURE_DIR / "manifest.json")
    episodes = manifest.get("episodes") or {}
    if name not in episodes:
        raise SystemExit(f"Fixture {name} missing from manifest")
    info = episodes[name]
    return {
        "family": name,
        "episode_id": str(info["episode_id"]),
        "revision": int(str(info["revision"])),
        "base_dir": FIXTURE_DIR / name,
        "source": {
            "mode": "fixture",
            "m3_run_id": manifest.get("m3_run_id"),
            "m4_run_id": manifest.get("m4_run_id"),
            "manifest_sha256": sha256_hex((FIXTURE_DIR / "manifest.json").read_bytes()),
        },
        "manifest_files": info.get("files") or {},
    }


def _classify_family(storyboard_context: dict[str, Any]) -> str:
    source = storyboard_context.get("source") or {}
    probe = " ".join(
        [
            str(source.get("script_central_question") or ""),
            str(source.get("script_title") or ""),
        ]
    ).lower()
    if "gita" in probe or "battle" in probe:
        return "gita"
    if "katha" in probe or "upanishad" in probe or "nachiketa" in probe:
        return "katha"
    return "unknown"


def _classify_family_from_script(script: dict[str, Any]) -> str:
    probe = " ".join(
        [
            str(script.get("central_question") or ""),
            str(script.get("title") or ""),
        ]
    ).lower()
    if "gita" in probe or "battle" in probe:
        return "gita"
    if "katha" in probe or "upanishad" in probe or "nachiketa" in probe:
        return "katha"
    return "unknown"


def _load_artifact_snapshot(
    storyboard_attempt_dir: Path,
    *,
    m4_run_id: str,
    m3_snapshot_root: Path | None,
) -> dict[str, Any]:
    storyboard_files = [
        "storyboard.json",
        "storyboard_context.json",
        "storyboard_report.json",
    ]
    for name in storyboard_files:
        path = storyboard_attempt_dir / name
        if not path.exists():
            raise SystemExit(f"Missing required file in M4 attempt directory: {path}")
    storyboard_context = _read_json(storyboard_attempt_dir / "storyboard_context.json")
    episode_id = storyboard_attempt_dir.parents[3].name
    revision_token = storyboard_attempt_dir.parents[1].name
    if len(revision_token) != 4 or not revision_token.isdigit():
        raise SystemExit(f"Invalid revision token in artifact path: {storyboard_attempt_dir}")
    try:
        uuid.UUID(episode_id)
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"Invalid episode id from artifact path: {episode_id}") from exc
    source = storyboard_context.get("source") or {}
    expected_m3_run = source.get("m3_run_id")
    expected_m3_episode = source.get("m3_episode_id")
    expected_m3_revision = source.get("m3_revision")
    if expected_m3_episode and str(expected_m3_episode) != episode_id:
        raise SystemExit("M4 source episode id does not match artifact path episode id")
    if expected_m3_revision is not None and int(expected_m3_revision) != int(revision_token):
        raise SystemExit("M4 source revision does not match artifact path revision")
    script_attempt_dir = storyboard_attempt_dir
    script_files = ("script.json", "script_context.json", "script_report.json")
    if not all((script_attempt_dir / name).exists() for name in script_files):
        if m3_snapshot_root is None:
            raise SystemExit(
                "Missing M3 script files under storyboard snapshot. "
                "Provide --m3-snapshot-root containing artifacts/*/revisions/*/attempts/script-01."
            )
        script_attempt_dir = (
            m3_snapshot_root
            / "artifacts"
            / episode_id
            / "revisions"
            / revision_token
            / "attempts"
            / "script-01"
        )
        missing = [name for name in script_files if not (script_attempt_dir / name).exists()]
        if missing:
            raise SystemExit(
                "Missing required file(s) in M3 attempt directory "
                f"{script_attempt_dir}: {', '.join(missing)}"
            )
    family = _classify_family(storyboard_context)
    if family == "unknown":
        family = _classify_family_from_script(_read_json(script_attempt_dir / "script.json"))
    return {
        "family": family,
        "episode_id": episode_id,
        "revision": int(revision_token),
        "base_dir": storyboard_attempt_dir,
        "storyboard_dir": storyboard_attempt_dir,
        "script_dir": script_attempt_dir,
        "source": {
            "mode": "m4_artifact",
            "m4_run_id": m4_run_id,
            "m3_run_id": expected_m3_run,
            "m3_episode_id": expected_m3_episode,
            "m3_revision": expected_m3_revision,
            "m4_artifact_path": str(storyboard_attempt_dir),
        },
    }


def _select_rows(rows: list[dict[str, Any]], episode_selection: str) -> list[dict[str, Any]]:
    if episode_selection == "all":
        return rows
    need = {"gita", "katha"} if episode_selection == "both" else {episode_selection}
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row.get("family") or "unknown"), []).append(row)
    missing = [family for family in need if not grouped.get(family)]
    if missing:
        raise SystemExit(
            "Missing requested episode families: "
            f"{', '.join(sorted(missing))}; available={sorted(grouped)}"
        )
    ambiguous = [family for family in need if len(grouped.get(family, [])) > 1]
    if ambiguous:
        raise SystemExit("Ambiguous episode family selection: " + ", ".join(sorted(ambiguous)))
    return [grouped[key][0] for key in ("gita", "katha") if key in need]


def _discover_storyboard_attempts(artifact_dir: Path) -> list[Path]:
    hits = sorted(
        artifact_dir.glob("artifacts/*/revisions/*/attempts/storyboard-01"),
        key=lambda path: str(path),
    )
    if not hits:
        raise SystemExit(
            "No storyboard snapshots found under artifact dir; expected "
            "artifacts/<episode>/revisions/<rev>/attempts/storyboard-01/"
        )
    return hits


def _verify_manifest_hashes(row: dict[str, Any]) -> None:
    manifest_files = row.get("manifest_files")
    if not isinstance(manifest_files, dict):
        return
    base_dir = Path(row["base_dir"])
    for name, metadata in manifest_files.items():
        expected = str((metadata or {}).get("sha256") or "")
        if not expected:
            continue
        actual = sha256_hex((base_dir / name).read_bytes())
        if actual != expected:
            raise SystemExit(f"Fixture hash mismatch for {base_dir / name}")


async def _run_single(
    *,
    store: LocalArtifactStore,
    row: dict[str, Any],
    attempt: int,
    voice: str,
    live: bool,
    director_mode: str,
) -> dict[str, Any]:
    base = Path(row["base_dir"])
    storyboard_dir = Path(row.get("storyboard_dir") or base)
    script_dir = Path(row.get("script_dir") or base)
    _ensure_path_exists(base)
    _ensure_path_exists(storyboard_dir)
    _ensure_path_exists(script_dir)
    _verify_manifest_hashes(row)

    synth = (
        AzureSpeechSynthesizer(
            subscription_key=os.environ["AZURE_SPEECH_KEY"],
            region=os.environ["AZURE_SPEECH_REGION"],
            voice=voice,
        )
        if live
        else FakeSpeechSynthesizer(voice=voice)
    )
    started = time.perf_counter()
    run_metadata = {
        "source": row.get("source") or {},
        "director_mode_requested": director_mode,
        "director_mode_applied": "deterministic",
    }
    try:
        result = await run_audio_pipeline(
            episode_id=str(row["episode_id"]),
            revision=int(row["revision"]),
            script_json_path=script_dir / "script.json",
            script_context_path=script_dir / "script_context.json",
            script_report_path=script_dir / "script_report.json",
            storyboard_json_path=storyboard_dir / "storyboard.json",
            storyboard_context_path=storyboard_dir / "storyboard_context.json",
            storyboard_report_path=storyboard_dir / "storyboard_report.json",
            synthesizer=synth,
            voice=voice,
        )
    except AudioFailed as exc:
        failure_keys = await persist_audio_failure(
            store,
            episode_id=str(row["episode_id"]),
            revision=int(row["revision"]),
            attempt=attempt,
            partial_result=exc.partial_result,
            error_message=str(exc),
            diagnostics=exc.diagnostics,
            run_metadata=run_metadata,
        )
        return {
            "status": "failed",
            "episode_id": row["episode_id"],
            "revision": row["revision"],
            "family": row.get("family"),
            "error": str(exc),
            "diagnostics": exc.diagnostics,
            "artifact_keys": failure_keys,
        }
    keys = await persist_audio_result(
        store,
        episode_id=str(row["episode_id"]),
        revision=int(row["revision"]),
        attempt=attempt,
        result=result,
        run_metadata=run_metadata,
    )
    elapsed = time.perf_counter() - started
    warnings = list(result["direction"].get("warnings") or [])
    if director_mode == "llm":
        warnings.append(
            "director_mode=llm requested; deterministic direction applied in this implementation."
        )
    return {
        "status": "ready",
        "episode_id": row["episode_id"],
        "revision": row["revision"],
        "family": row.get("family"),
        "duration_seconds": result["timeline"]["audio"]["duration_seconds"],
        "elapsed_seconds": round(elapsed, 3),
        "artifact_keys": keys,
        "warnings": warnings,
        "director_mode_requested": director_mode,
        "director_mode_applied": "deterministic",
    }


async def main_async(args: argparse.Namespace) -> int:
    if args.live and not args.authorize_paid_calls:
        raise SystemExit("Live Azure Speech mode requires --authorize-paid-calls")
    if args.live:
        for key in ("AZURE_SPEECH_KEY", "AZURE_SPEECH_REGION"):
            if not os.environ.get(key):
                raise SystemExit(f"Missing required environment variable: {key}")

    out_root = _resolve_path(args.out_dir)
    store = LocalArtifactStore(out_root)
    if args.input_mode == "fixture":
        rows = [_fixture_payload("gita"), _fixture_payload("katha")]
    else:
        root = _resolve_path(args.snapshot_root)
        m3_root = _resolve_path(args.m3_snapshot_root) if args.m3_snapshot_root else None
        rows = [
            _load_artifact_snapshot(path, m4_run_id=args.m4_run_id, m3_snapshot_root=m3_root)
            for path in _discover_storyboard_attempts(root)
        ]
    rows = _select_rows(rows, args.episode_selection)
    run_results: list[dict[str, Any]] = []
    for row in rows:
        run_results.append(
            await _run_single(
                store=store,
                row=row,
                attempt=1,
                voice=args.voice,
                live=args.live,
                director_mode=args.director_mode,
            )
        )
    run_doc = {
        "run_id": f"m5-{int(time.time())}",
        "input_mode": args.input_mode,
        "voice": args.voice,
        "live": bool(args.live),
        "results": run_results,
        "director_mode_requested": args.director_mode,
    }
    summary_path = out_root / "m5_audio_run_summary.json"
    summary_path.write_text(json.dumps(run_doc, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(run_doc, indent=2))
    return 0 if all(row["status"] == "ready" for row in run_results) else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT))
    parser.add_argument(
        "--input-mode",
        choices=["fixture", "artifact"],
        default="fixture",
        help="fixture: use docs/Tao_M5 fixtures; artifact: load explicit storyboard snapshots.",
    )
    parser.add_argument(
        "--snapshot-root",
        default=str(DEFAULT_OUT),
        help=(
            "Root containing artifacts/*/revisions/*/attempts/storyboard-01 "
            "when --input-mode artifact."
        ),
    )
    parser.add_argument("--m4-run-id", default="unknown")
    parser.add_argument(
        "--m3-snapshot-root",
        default="",
        help=(
            "Optional root containing artifacts/*/revisions/*/attempts/script-01 when "
            "M3 script files are not colocated with storyboard snapshots."
        ),
    )
    parser.add_argument(
        "--episode-selection",
        choices=["gita", "katha", "both", "all"],
        default="both",
    )
    parser.add_argument(
        "--director-mode",
        choices=["deterministic", "llm"],
        default="deterministic",
        help="Current implementation applies deterministic direction for both modes.",
    )
    parser.add_argument(
        "--voice",
        default=os.environ.get("AZURE_SPEECH_VOICE", "en-IN-NeerjaNeural"),
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Use Azure Speech instead of offline fake.",
    )
    parser.add_argument("--authorize-paid-calls", action="store_true")
    return parser


def _resolve_path(raw_path: str) -> Path:
    return Path(raw_path).resolve()


def _ensure_path_exists(path: Path) -> None:
    if not path.exists():
        raise SystemExit(f"Snapshot base directory does not exist: {path}")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_async(_parser().parse_args())))
