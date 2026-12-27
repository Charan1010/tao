"""Compile pinned M5/M6 artifacts and optionally render them in free local Remotion."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.agents.video_context import EPISODES, PINS, Snapshot, compile_episode  # noqa: E402
from backend.agents.video_qc import verify_video  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--m5-artifact", type=Path, required=True)
    p.add_argument("--m6-artifact", type=Path, required=True)
    p.add_argument("--episode-selection", choices=["both", *EPISODES], default="both")
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--scale", type=float, choices=[0.25, 0.5, 1.0], default=0.5)
    p.add_argument("--concurrency", type=int, choices=range(1, 9), default=3)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--compile-only", action="store_true")
    mode.add_argument("--verify-only", action="store_true")
    for stage, pin in PINS.items():
        p.add_argument(f"--{stage}-run-id", default=pin)
    args = p.parse_args()
    pins = {stage: getattr(args, f"{stage}_run_id") for stage in PINS}
    if not all(x.isdigit() for x in pins.values()):
        p.error("Pinned workflow IDs must be numeric")
    names = list(EPISODES) if args.episode_selection == "both" else [args.episode_selection]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    plans = []
    with Snapshot(args.m5_artifact) as m5, Snapshot(args.m6_artifact) as m6:
        for name in names:
            out = args.out_dir / name
            plans.append((out, compile_episode(m5, m6, name, out, pins)))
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
