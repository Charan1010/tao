"""Full local studio HTTP -> two independent jobs -> verified demo film.

Unbilled recorded Yoga sample only; real app, real child processes and Remotion.
Run in the renderer CI environment with installed Chromium and ffmpeg.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.api.main import create_app
from backend.core.config import Settings
from backend.workflows.offline_replay import QUESTIONS


def poll(client: TestClient, eid: str, desired: str, timeout: float) -> dict:
    end = time.monotonic() + timeout
    result = {}
    while time.monotonic() < end:
        response = client.get(f"/api/episodes/{eid}")
        response.raise_for_status()
        result = response.json()
        if result["status"] == desired:
            return result
        if result["status"] in {"failed", "needs_review"}:
            raise RuntimeError(
                f"Expected {desired}; got {result['status']}: {result['safe_error']}"
            )
        time.sleep(0.5)
    raise TimeoutError(f"Poll did not reach {desired}; current={result.get('status')}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()
    config = Settings(_env_file=None, studio_data_dir=args.out_dir.resolve())
    with TestClient(create_app(config), client=("127.0.0.1", 50000)) as client:
        inputs = {
            "question": QUESTIONS["yoga"],
            "mode": "demo",
            "target_seconds": 15,
            "preview_scale": 0.25,
        }
        key = uuid4().hex
        response = client.post("/api/episodes", json=inputs, headers={"Idempotency-Key": key})
        response.raise_for_status()
        assert response.status_code == 202
        draft_id = response.json()["active_run_id"]
        eid = response.json()["episode_id"]
        # Retrying same request does not trigger another draft execution.
        assert (
            client.post("/api/episodes", json=inputs, headers={"Idempotency-Key": key}).json()[
                "active_run_id"
            ]
            == draft_id
        )
        draft = poll(client, eid, "awaiting_approval", 120)
        assert draft["approval"] and not draft["approved"]
        assert all(s["status"] == "complete" for s in draft["stages"][:4])
        approve = client.post(f"/api/episodes/{eid}/approve", json=draft["approval"])
        approve.raise_for_status()
        assert approve.status_code == 202 and approve.json()["active_run_id"] != draft_id
        assert (
            client.post(f"/api/episodes/{eid}/approve", json=draft["approval"]).status_code == 409
        )
        final = poll(client, eid, "complete", 600)
        assert all(s["status"] == "complete" for s in final["stages"])
        assert final["approved"] and final["publication"] == "private_review_only"
        events = client.get(f"/api/episodes/{eid}/events").json()["events"]
        assert [e["stage"] for e in events if e["kind"] == "stage_started"] == [
            f"M{i}" for i in range(8)
        ]
        receipt_events = [e for e in events if e["kind"] == "source_receipt"]
        assert any(e["payload"]["edges"] for e in receipt_events)
        assert any(e["kind"] == "speech_generated" for e in events)
        assert any(e["kind"] == "image_candidate" for e in events)
        assert {e["run_id"] for e in events} == {draft_id, approve.json()["active_run_id"]}
        m5 = final["stages"][5]
        envelope = next(a for a in m5["artifacts"] if a["role"] == "waveform")
        wave_doc = client.get(envelope["url"]).json()
        assert len(wave_doc["peaks"]) == 180 and max(wave_doc["peaks"]) == 0
        assert wave_doc["source_sha256"] == next(
            a["sha256"] for a in m5["artifacts"] if a["role"] == "narration_master"
        )
        m7 = final["stages"][-1]
        video = next(a for a in m7["artifacts"] if a["role"] == "video")
        report = next(a for a in m7["artifacts"] if a["role"] == "render_report")
        qc = client.get(report["url"]).json()
        assert qc["demo"] and qc["publication_blocked"] and qc["audio_sync"]["silent_source"]
        assert qc["sha256"] == video["sha256"]
        range_result = client.get(video["url"], headers={"Range": "bytes=0-31"})
        assert range_result.status_code == 206
        assert len(range_result.content) == 32
        assert len(list((args.out_dir / "jobs" / eid).glob("*.log"))) == 2
        print("M8 HTTP DEMO VERIFIED", eid, qc["frames"], json.dumps(qc))


if __name__ == "__main__":
    main()
