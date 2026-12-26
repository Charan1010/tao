from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from scripts.demo_audio import run


async def test_demo_audio_offline_fixture_generates_artifacts(tmp_path: Path):
    args = SimpleNamespace(
        fixture="gita",
        voice="en-IN-NeerjaNeural",
        out=tmp_path / "runs",
    )
    rc = await run(args)
    assert rc == 0
    index = (args.out / "index.jsonl").read_text(encoding="utf-8")
    assert "gita" in index
    assert "timeline_status" in index
