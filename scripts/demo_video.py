"""Compile pinned M5/M6 artifacts and optionally render them in free local Remotion."""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.agents.cinematic_editor import direct_episode  # noqa: E402
from backend.agents.video_context import PINS, Snapshot, compile_episode, select_episodes  # noqa: E402
from backend.agents.video_qc import verify_video  # noqa: E402
from backend.core.config import LlmProvider, get_settings  # noqa: E402
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json  # noqa: E402
from backend.providers.llm_factory import build_language_model  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--m5-artifact", type=Path, required=True)
    p.add_argument("--m6-artifact", type=Path, required=True)
    p.add_argument(
        "--episode-selection",
        default="all",
        help="all, legacy both/gita/katha, UUID, or UUID/revision",
    )
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--scale", type=float, choices=[0.25, 0.5, 1.0], default=0.5)
    p.add_argument("--concurrency", type=int, choices=range(1, 9), default=3)
    p.add_argument(
        "--editor-mode", choices=["deterministic", "template", "creative"], default="deterministic"
    )
    p.add_argument("--authorize-paid-calls", action="store_true")
    p.add_argument(
        "--editor-fixture-dir",
        type=Path,
        help="Offline only: scripted JSON directions per episode, not live GPT",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--compile-only", action="store_true")
    mode.add_argument("--verify-only", action="store_true")
    for stage, pin in PINS.items():
        p.add_argument(f"--{stage}-run-id", default=pin)
    args = p.parse_args()
    adaptive = args.editor_mode != "deterministic"
    if adaptive and args.verify_only:
        p.error(
            "Adaptive verify-only would request new direction; inspect saved render report instead"
        )
    if adaptive and not (args.authorize_paid_calls ^ bool(args.editor_fixture_dir)):
        p.error("Adaptive requires explicit paid authorization OR offline fixtures")
    if not adaptive and (args.authorize_paid_calls or args.editor_fixture_dir):
        p.error("Deterministic baseline does not use a model")
    pins = {stage: getattr(args, f"{stage}_run_id") for stage in PINS}
    if not all(x.isdigit() for x in pins.values()):
        p.error("Pinned workflow IDs must be numeric")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    plans = []
    with Snapshot(args.m5_artifact) as m5, Snapshot(args.m6_artifact) as m6:
        for selected in select_episodes(m5, m6, args.episode_selection):
            name = selected.output_name
            out = args.out_dir / name
            plan = compile_episode(m5, m6, selected, out, pins)
            if adaptive:
                if args.editor_fixture_dir:
                    payload = json.loads((args.editor_fixture_dir / f"{name}.json").read_text())
                    llm = ScriptedLanguageModel([scripted_json(payload)])
                else:
                    settings = get_settings().model_copy(
                        update={
                            "llm_max_calls": 2,
                            "llm_max_total_tokens": 125_000,
                            "llm_max_output_tokens": 12000,
                        }
                    )
                    llm = build_language_model(
                        settings, provider=LlmProvider.AZURE, authorize_paid=True
                    )
                plan = asyncio.run(direct_episode(llm, m6, plan, out, args.editor_mode))
            plans.append((out, plan))
    for out, plan in plans:
        print(
            f"{plan['episode']}: {plan['duration_frames']} frames; "
            f"publication blocked={plan['publication_blocked']}"
        )
        if args.compile_only:
            continue
        if not args.verify_only:
            subprocess.run(
                [
                    "node",
                    str(ROOT / "renderer/remotion/render.mjs"),
                    str(out.resolve()),
                    str(args.scale),
                    str(args.concurrency),
                ],
                check=True,
            )
        report = verify_video(out, plan, args.scale)
        print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
