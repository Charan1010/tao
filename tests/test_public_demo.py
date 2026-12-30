"""Offline tests of the same FastAPI entrypoint used in the deployed Container App."""

import io
import json
import wave
from hashlib import sha256
from uuid import uuid4
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from backend import job
from backend.api import main, public_demo
from backend.core.config import Settings
from backend.core.models import JobMode
from backend.storage import azure_runtime
from backend.workflows import recorded_replay
from scripts.deploy_azure import PUBLIC_DEMO_PATHS
from tests.test_azure_storage import _cloud_config


@pytest.fixture()
def pack(tmp_path, monkeypatch):
    entries = {}
    meta = {"episodes": {}}
    for name in public_demo.SAMPLE_NAMES:
        stages = {}

        def add(
            stage, role, value, kind="application/json", ext="json", *, sample=name, outputs=stages
        ):
            raw = json.dumps(value).encode() if kind == "application/json" else value
            path = f"{sample}/{stage}/{role}.{ext}"
            entries[path] = raw
            outputs.setdefault(stage, {})[role] = {
                "file": path,
                "sha256": sha256(raw).hexdigest(),
                "size": len(raw),
                "content_type": kind,
            }

        add(
            "M2",
            "plan",
            {"research_questions": [{"id": "rq01", "objective": "Recorded objective"}]},
        )
        add(
            "M2",
            "evidence",
            {"evidence": [{"work": "Gita", "locus": "bg:2.47", "secret": "private"}]},
        )
        add(
            "M2",
            "transcript",
            {
                "private": "never expose this",
                "question_reports": [
                    {
                        "question_id": "rq01",
                        "tool_calls": [{"receipt_id": "R01"}, {"receipt_id": "R02"}],
                    }
                ],
            },
        )
        add(
            "M2",
            "receipt_index",
            {
                "receipts": [
                    {
                        "receipt_id": "R01",
                        "tool_name": "get_entity_network",
                        "arguments": {"private": "never"},
                    },
                    {"receipt_id": "R02", "tool_name": "get_verse"},
                ]
            },
        )
        add(
            "M2",
            "receipt_R01",
            {
                "result": {
                    "structuredContent": {
                        "id": "private/entity-1",
                        "label": "Karma",
                        "connections": [
                            {
                                "other": {"id": "private/entity-2", "label": "Action"},
                                "direction": "outgoing",
                                "predicate": "relates_to",
                                "private": "never expose",
                            }
                        ],
                    }
                }
            },
        )
        add(
            "M2",
            "receipt_R02",
            {
                "result": {
                    "structuredContent": {
                        "locus": "bg:2.47",
                        "english": {
                            "alignment": "verse",
                            "text": "Recorded excerpt",
                            "translator": "Recorded translator",
                            "licence": "Recorded licence",
                        },
                    }
                }
            },
        )
        add(
            "M3",
            "script",
            {
                "title": "Recorded",
                "story_beats": [
                    {"purpose": "Intro", "narration": "A thought", "private": "do not expose"}
                ],
            },
        )
        add(
            "M4",
            "storyboard",
            {
                "shots": [
                    {
                        "asset_id": "A001",
                        "framing": "Close view",
                        "motion": "slow_push",
                        "transition": "cut",
                        "narration_text_exact": "A thought",
                        "private": "never expose this",
                    }
                ]
            },
        )
        wav = io.BytesIO()
        with wave.open(wav, "wb") as recording:
            recording.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            recording.writeframes(b"\x00\x20" * 480)
        add("M5", "narration_master", wav.getvalue(), "audio/wav", "wav")
        add(
            "M6",
            "asset_manifest",
            {
                "assets": [
                    {"asset_id": "A001", "status": "ready_for_review"},
                    {"asset_id": "A002", "status": "needs_review"},
                    {"asset_id": "A003", "status": "ready_for_review"},
                    {"asset_id": "A004", "status": "selected"},
                    {"asset_id": "A005", "status": "ready_for_review"},
                    {"asset_id": "A006", "status": "selected"},
                ]
            },
        )
        add("M6", "asset_A001", b"selected-image", "image/png", "png")
        add("M6", "asset_A002", b"rejected-image", "image/png", "png")
        for i in range(3, 7):
            add("M6", f"asset_A{i:03d}", f"selected-image-{i}".encode(), "image/png", "png")
        add("M7", "video", b"pre-rendered-video", "video/mp4", "mp4")
        meta["episodes"][name] = {
            "question": recorded_replay.QUESTIONS[name],
            "stages": stages,
            "source_episode_id": str(uuid4()),
        }
    manifest = json.dumps(meta).encode()
    path = tmp_path / "pack.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", manifest)
        for key, raw in entries.items():
            archive.writestr(key, raw)
    monkeypatch.setattr(recorded_replay, "PACK", path)
    monkeypatch.setattr(recorded_replay, "PACK_MANIFEST_SHA", sha256(manifest).hexdigest())
    return path


def forbidden(*_a, **_kw):
    pytest.fail("Public demo must never initialize storage, ARM, workers or paid providers")


def test_public_routes_only_and_no_azure_clients(tmp_path, monkeypatch, pack):
    monkeypatch.setattr(azure_runtime, "azure_storage_runtime", forbidden)
    monkeypatch.setattr(main, "LocalStateStore", forbidden)
    monkeypatch.setattr(main, "LocalJobStarter", forbidden)
    settings = _cloud_config(tmp_path, studio_mode="live", studio_public_demo_only=True)
    app = main.create_app(settings)
    assert set(public_demo.PUBLIC_PATHS) == PUBLIC_DEMO_PATHS
    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200 and "PUBLIC DEMO" in root.text
        assert "/public-demo/script.js" in root.text
        assert client.get("/public-demo/script.js").status_code == 200
        config = client.get("/public-demo/config").json()
        assert config["mode"] == "public-demo" and config["read_only"]
        assert {row["id"] for row in config["samples"]} == {"gita", "katha"}
        data = client.get("/public-demo/data?sample=gita")
        assert data.status_code == 200
        assert data.json()["sources"] == [{"work": "Gita", "locus": "bg:2.47"}]
        assert data.json()["images"] == [f"image-{i}" for i in range(1, 6)]
        assert (
            client.get("/public-demo/media?sample=gita&role=image-5").content == b"selected-image-6"
        )
        projected = data.json()
        assert projected["research"] == [
            {
                "events": [
                    {
                        "tool": "get_entity_network",
                        "nodes": [
                            {"id": "n1", "label": "Karma", "kind": "entity"},
                            {"id": "n2", "label": "Action", "kind": "entity"},
                        ],
                        "edges": [{"source": "n1", "target": "n2", "predicate": "relates_to"}],
                    },
                    {
                        "tool": "get_verse",
                        "nodes": [{"id": "n3", "label": "bg:2.47", "kind": "verse"}],
                        "edges": [],
                        "verse": {
                            "locus": "bg:2.47",
                            "text": "Recorded excerpt",
                            "language": "English",
                            "attribution": "Recorded translator",
                            "licence": "Recorded licence",
                        },
                    },
                ]
            }
        ]
        assert projected["shots"] == [
            {
                "framing": "Close view",
                "motion": "slow_push",
                "transition": "cut",
                "narration": "A thought",
                "verse_locus": "",
                "verse_card": False,
                "image": "image-1",
                "quotes": [],
            }
        ]
        assert len(projected["waveform"]) == 180 and all(p == 0.25 for p in projected["waveform"])
        assert (
            client.get("/public-demo/data?sample=katha").json()["research"] == projected["research"]
        )
        assert "receipt_id" not in data.text and "result_blob" not in data.text
        assert "private" not in data.text and "source_episode_id" not in data.text
        video = client.get("/public-demo/media?sample=gita&role=reel")
        assert video.content == b"pre-rendered-video"
        partial = client.get(
            "/public-demo/media?sample=gita&role=reel", headers={"Range": "bytes=0-2"}
        )
        assert partial.status_code == 206 and partial.content == b"pre"
        assert client.head("/public-demo/media?sample=gita&role=reel").content == b""
        assert (
            client.get(
                "/public-demo/media?sample=gita&role=reel", headers={"Range": "bytes=1-3,5-7"}
            ).status_code
            == 416
        )
        for url in (
            "/public-demo/data?sample=advaita",
            "/public-demo/data?sample=gita&episode_id=secret",
            "/public-demo/data?sample=gita&sample=katha",
            "/public-demo/media?sample=gita&role=transcript",
            "/public-demo/media?sample=gita&role=image-6",
            "/public-demo/media?sample=../../&role=reel",
            "/public-demo/media?sample=gita&role=../../secret",
            "/public-demo/media?sample=gita&role=reel&blob=/private",
            "/api/episodes",
            f"/api/episodes/{uuid4()}",
            f"/api/episodes/{uuid4()}/events",
            f"/api/episodes/{uuid4()}/revisions/1/stages/M7/artifacts/video",
            "/api/config",
            "/api/health",
            "/openapi.json",
        ):
            assert (
                client.get(
                    url, headers={"x-ms-client-principal": "forged", "x-forwarded-for": "127.0.0.1"}
                ).status_code
                == 404
            )
        for method in ("post", "put", "patch", "delete"):
            for path in (
                "/api/episodes",
                f"/api/episodes/{uuid4()}/approve",
                "/public-demo/config",
            ):
                assert (
                    client.request(
                        method, path, json={"mode": "live", "question": "custom"}
                    ).status_code
                    == 405
                )


def test_missing_or_corrupt_archive_and_emergency_lock_fail_closed(tmp_path, monkeypatch, pack):
    settings = Settings(_env_file=None, studio_public_demo_only=True)
    with TestClient(
        main.create_app(settings.model_copy(update={"studio_serving_enabled": False}))
    ) as client:
        assert client.get("/").status_code == 503
        assert client.get("/public-demo/media?sample=gita&role=reel").status_code == 503
    monkeypatch.setattr(recorded_replay, "PACK", tmp_path / "absent.zip")
    with TestClient(main.create_app(settings)) as client:
        assert client.get("/public-demo/config").status_code == 503
    monkeypatch.setattr(recorded_replay, "PACK", pack)
    monkeypatch.setattr(recorded_replay, "PACK_MANIFEST_SHA", "0" * 64)
    with TestClient(main.create_app(settings)) as client:
        assert client.get("/public-demo/config").status_code == 503


async def test_worker_public_flag_is_a_kill_switch(monkeypatch):
    monkeypatch.setattr(
        job, "get_settings", lambda: Settings(_env_file=None, studio_public_demo_only=True)
    )
    monkeypatch.setattr(azure_runtime, "azure_storage_runtime", forbidden)
    monkeypatch.setattr(job, "LocalStateStore", forbidden)
    assert job.main([]) == job.EXIT_CONFIG
    args = job.RunArgs(str(uuid4()), JobMode.DRAFT, 1, str(uuid4()))
    assert await job.job_main(args) == job.EXIT_CONFIG
