"""Run deterministic M5 narration direction + SSML + synthetic timeline from fixtures."""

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
FIXTURE_DIR = ROOT / "docs" / "Tao_M5" / "fixtures"
sys.path.insert(0, str(ROOT))

from backend.agents.audio import (  # noqa: E402
    build_audio_direction,
    build_audio_timeline,
    compile_audio_ssml,
    persist_audio_result,
    prepare_audio_context,
)
from backend.storage.local import LocalArtifactStore  # noqa: E402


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
        "storyboard_context": json.loads(
            (base / "storyboard_context.json").read_text(encoding="utf-8")
        ),
        "storyboard": json.loads((base / "storyboard.json").read_text(encoding="utf-8")),
        "storyboard_report": json.loads(
            (base / "storyboard_report.json").read_text(encoding="utf-8")
        ),
        "source": {
            "mode": "fixture",
            "fixture": name,
            "m3_run_id": "51839237702",
            "m4_run_id": "51860709263",
            "m3_artifact_path": str(base),
            "m4_artifact_path": str(base),
        },
    }


def _fixture_names(selection: str) -> list[str]:
    if selection == "both":
        return ["gita", "katha"]
    if selection in {"gita", "katha"}:
        return [selection]
    raise ValueError(f"Unknown fixture selection {selection!r}")


def _synthetic_events(
    storyboard: dict[str, Any], sample_rate: int
) -> tuple[list[dict[str, Any]], int]:
    shots = list(storyboard.get("shots") or [])
    events: list[dict[str, Any]] = []
    total_samples = 0
    for shot in shots:
        timing = shot.get("timing_estimate") or {}
        start = float(timing.get("relative_start_seconds") or 0.0)
        end = float(timing.get("relative_end_seconds") or 0.0)
        start_samples = int(round(start * sample_rate))
        end_samples = int(round(end * sample_rate))
        events.append(
            {
                "mark": f"shot:{shot['shot_id']}:start",
                "audio_offset_ticks": int(round(start_samples / sample_rate * 10_000_000)),
            }
        )
        events.append(
            {
                "mark": f"shot:{shot['shot_id']}:end",
                "audio_offset_ticks": int(round(end_samples / sample_rate * 10_000_000)),
            }
        )
        total_samples = max(total_samples, end_samples)
    return events, total_samples


async def run(args: argparse.Namespace) -> int:
    out = await asyncio.to_thread(lambda: Path(args.out).resolve())
    await asyncio.to_thread(out.mkdir, parents=True, exist_ok=True)
    store = LocalArtifactStore(out)
    run_id = str(uuid.uuid4())
    started = time.perf_counter()
    sample_rate = 24_000
    index_entries: list[dict[str, Any]] = []
    for name in _fixture_names(args.fixture):
        fixture = _load_fixture(name)
        context = prepare_audio_context(
            script_json_bytes=fixture["script_bytes"],
            script_context=fixture["script_context"],
            script_report=fixture["script_report"],
            storyboard_context=fixture["storyboard_context"],
            storyboard=fixture["storyboard"],
            storyboard_report=fixture["storyboard_report"],
            source=fixture["source"],
            voice=args.voice,
        )
        direction = build_audio_direction(context)
        ssml, ssml_warnings = compile_audio_ssml(context=context, direction=direction)
        bookmark_events, total_samples = _synthetic_events(fixture["storyboard"], sample_rate)
        timeline = build_audio_timeline(
            context=context,
            ssml_text=ssml,
            wav_relative_path="attempts/audio-01/narration.wav",
            wav_sha256="0" * 64,
            sample_rate_hz=sample_rate,
            channels=1,
            sample_width_bytes=2,
            total_samples=total_samples,
            bookmark_events=bookmark_events,
            word_events=[],
            mode="offline-fixture",
            synthetic=True,
        )
        episode_id = str(fixture["storyboard_context"]["source"]["m3_episode_id"])
        revision = int(fixture["storyboard_context"]["source"]["m3_revision"])
        keys = await persist_audio_result(
            store,
            episode_id,
            revision,
            1,
            context=context,
            direction=direction,
            ssml_text=ssml,
            timeline=timeline,
            speech_events={"bookmarks": bookmark_events, "words": []},
            run_metadata={
                "mode": "offline-fixture",
                "fixture": name,
                "run_id": run_id,
                "ssml_warnings": ssml_warnings,
            },
        )
        index_entries.append(
            {
                "fixture": name,
                "episode_id": episode_id,
                "revision": revision,
                "timeline_status": timeline["status"],
                "audio_duration_seconds": timeline["audio"]["duration_seconds"],
                "artifact_keys": keys,
            }
        )
    index_path = out / "index.jsonl"

    def _append_index() -> None:
        with index_path.open("a", encoding="utf-8") as handle:
            for row in index_entries:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    await asyncio.to_thread(_append_index)
    elapsed = time.perf_counter() - started
    print(
        json.dumps(
            {"run_id": run_id, "elapsed_seconds": elapsed, "episodes": index_entries},
            indent=2,
        )
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", choices=["gita", "katha", "both"], default="both")
    parser.add_argument("--voice", default="en-IN-NeerjaNeural")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    return parser


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(_parser().parse_args())))
