"""Build a deterministic pack from pinned, owner-reviewed M2–M7 artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

RUNS = {
    2: ("51771934367", "azure-live-runs-51771934367"),
    3: ("51839237702", "azure-m3-scriptwriter-runs-51839237702"),
    4: ("51860709263", "azure-m4-storyboard-runs-51860709263"),
    5: ("52225453608", "azure-m5-audio-runs-52225453608"),
    6: ("52227443566", "m6-artifact-visual-runs-52227443566"),
    7: ("52230683696", "m7-remotion-review-52230683696"),
}
EPISODES = {
    "gita": "2a002002-f531-454a-9e23-5c430c187efa",
    "katha": "32c49301-caa4-4a89-a1fb-1494fb999312",
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build(source: Path, output: Path) -> str:
    def read(stage: int, name: str) -> bytes:
        archive = source / f"m{stage}.zip"
        if archive.exists():
            with ZipFile(archive) as z:
                return z.read(name)
        return (source / f"m{stage}" / name).read_bytes()

    files: dict[str, bytes] = {}
    meta = {"runs": {str(k): v[0] for k, v in RUNS.items()}, "episodes": {}}
    for name, episode in EPISODES.items():
        root = f"artifacts/{episode}/revisions/0001/"
        stages: dict[str, dict] = {}

        def add(
            stage: int,
            role: str,
            path: str,
            *,
            media="application/json",
            digest=None,
            sample=name,
            outputs=stages,
        ):
            raw = read(stage, path)
            if digest is not None and sha(raw) != digest:
                raise ValueError(f"{sample} {role}: recorded bytes do not match their manifest")
            ext = {
                "application/json": ".json",
                "audio/wav": ".wav",
                "image/png": ".png",
                "image/jpeg": ".jpg",
                "video/mp4": ".mp4",
                "text/markdown": ".md",
            }.get(media, ".bin")
            key = f"{sample}/M{stage}/{role}{ext}"
            files[key] = raw
            outputs.setdefault(f"M{stage}", {})[role] = {
                "file": key,
                "sha256": sha(raw),
                "content_type": media,
                "size": len(raw),
            }
            return json.loads(raw) if media == "application/json" else None

        plan = add(2, "plan", root + "research_plan.json")
        add(2, "catalog", root + "catalog_snapshot.json")
        evidence = add(2, "evidence", root + "attempts/research-01/evidence.json")
        receipt_index = add(
            2, "receipt_index", root + "attempts/research-01/mcp_receipts_index.json"
        )
        add(2, "transcript", root + "attempts/research-01/transcript.json")
        add(2, "run", root + "run.json")
        for row in receipt_index["receipts"]:
            add(
                2,
                "receipt_" + row["receipt_id"],
                "artifacts/" + row["result_blob"],
                digest=row["content_sha256"],
            )
        for role, filename in {
            "script": "script.json",
            "review": "script_report.json",
            "context": "script_context.json",
        }.items():
            add(3, role, root + "attempts/script-01/" + filename)
        add(4, "storyboard", root + "attempts/storyboard-01/storyboard.json")
        audio = add(5, "measured_timeline", root + "attempts/audio-01/audio_timeline.json")
        add(
            5,
            "narration_master",
            root + audio["audio"]["relative_path"],
            media="audio/wav",
            digest=audio["audio"]["sha256"],
        )
        add(5, "report", root + "attempts/audio-01/audio_report.json")
        assets = add(6, "asset_manifest", root + "attempts/visual-01/asset_manifest.json")
        add(6, "shot_manifest", root + "attempts/visual-01/shot_visual_manifest.json")
        for asset in assets["assets"]:
            add(
                6,
                "asset_" + asset["asset_id"],
                "artifacts/" + asset["file"],
                media=asset["mime"],
                digest=asset["sha256"],
            )
        report = add(7, "render_report", name + "/render_report.json")
        add(7, "video", name + "/review.mp4", media="video/mp4", digest=report["sha256"])
        if report["source_audio_sha256"] != audio["audio"]["sha256"]:
            raise ValueError("Rendered reel audio differs from recorded narration")
        meta["episodes"][name] = {
            "source_episode_id": episode,
            "question": plan["topic"],
            "duration_seconds": report["duration_seconds"],
            "stages": stages,
            "research_sufficient": evidence.get("sufficient"),
        }
    files["manifest.json"] = json.dumps(meta, sort_keys=True, separators=(",", ":")).encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w") as archive:
        for path, raw in sorted(files.items()):
            info = ZipInfo(path, (2026, 12, 28, 0, 0, 0))
            archive.writestr(info, raw, compress_type=ZIP_DEFLATED, compresslevel=1)
    return sha(files["manifest.json"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(build(args.source, args.output))
