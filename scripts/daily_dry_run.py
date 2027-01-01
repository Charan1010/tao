"""Phase 1 private local CLI: dry-run topic reservation, no live or publishing flags."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
from pathlib import Path

from backend.storage.daily import LocalDailyStore
from backend.workflows.daily import DailyDryRun, RotatingTopicSelector


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--policy-id", default="tao-offline")
    parser.add_argument(
        "--now",
        type=datetime.fromisoformat,
        default=None,
        help="Optional timezone-aware ISO timestamp for deterministic testing.",
    )
    args = parser.parse_args()
    result = asyncio.run(
        DailyDryRun(LocalDailyStore(args.state_dir), RotatingTopicSelector()).run(
            args.policy_id, now=args.now
        )
    )
    print(result.snapshot.state.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
