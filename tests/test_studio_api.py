"""Exercise the actual HTTP boundary, local child job, approval and artifact authorization."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.api.execution import LaunchReceipt, LocalJobStarter
from backend.api.main import create_app
from backend.core.config import Settings
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore
from backend.workflows.contracts import EpisodeInput, OwnerIdentity
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.offline_replay import QUESTIONS
from tests.test_workflow_state import run_draft


def settings(tmp_path, **overrides):
    return Settings(_env_file=None, studio_data_dir=tmp_path, **overrides)


class RecordedStarter:
    def __init__(self, outcome="accepted"):
        self.calls = []
        self.outcome = outcome
        self.exit_code = None

    async def start(self, state):
        self.calls.append((state.episode_id, state.active_run_id, state.active_run.mode))
        return LaunchReceipt(
            self.outcome,
            f"test:{state.active_run_id}" if self.outcome == "accepted" else None,
        )

    async def resolve_execution(self, state):
        return None

    async def observed_exit_code(self, state):
        return self.exit_code


def create_body(corpus="yoga"):
    return {"question": QUESTIONS[corpus], "mode": "demo", "target_seconds": 15}


def post_episode(client, *, key="one-question", body=None):
    return client.post(
        "/api/episodes", json=body or create_body(), headers={"Idempotency-Key": key}
    )


def loopback_client(app):
    return TestClient(app, client=("127.0.0.1", 50000))


def test_actual_http_to_independent_draft_subprocess(tmp_path):
    config = settings(tmp_path)
    starter = LocalJobStarter(config)
    with loopback_client(create_app(config, job_starter=starter)) as client:
        start = post_episode(client)
        assert start.status_code == 202, start.text
        result = start.json()
        eid = result["episode_id"]
        assert result["active_run_id"]
        assert post_episode(client).json()["episode_id"] == eid
        assert len(list((tmp_path / "jobs" / eid).glob("*.log"))) == 1
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            state = client.get(f"/api/episodes/{eid}").json()
            if state["status"] in {"awaiting_approval", "needs_review", "failed"}:
                break
            time.sleep(0.15)
        assert state["status"] == "awaiting_approval", state.get("safe_error")
        assert state["run"]["dispatch_recorded"]
        assert len(state["stages"]) == 8 and state["stages"][3]["status"] == "complete"
        script = next(a for a in state["stages"][3]["artifacts"] if a["role"] == "script")
        response = client.get(script["url"])
        assert response.status_code == 200
        assert response.json()["central_question"] == QUESTIONS["yoga"]
        assert hashlib.sha256(response.content).hexdigest() == state["approval"]["script_sha256"]
        partial = client.get(script["url"], headers={"Range": "bytes=0-19"})
        assert partial.status_code == 206
        assert partial.content == response.content[:20]
        assert client.get(script["url"].replace("/script", "/attempts")).status_code == 404
        assert (
            client.get(script["url"].replace("/revisions/1/", "/revisions/7/")).status_code == 404
        )
        assert client.get("/api/episodes").json()[0]["episode_id"] == eid
        collected = client.get(f"/api/episodes/{eid}/events").json()
        rows = collected["events"]
        assert [e["stage"] for e in rows if e["kind"] == "stage_started"] == [
            "M0",
            "M1",
            "M2",
            "M3",
        ]
        assert any(e["payload"].get("edges") for e in rows)
        assert (
            client.get(f"/api/episodes/{eid}/events?after={collected['cursor']}").json()["events"]
            == []
        )
        assert client.get(f"/api/episodes/{uuid4()}/events").status_code == 404
        assert client.get(f"/api/episodes/{eid}/events?limit=101").status_code == 422


def test_duplicate_create_and_approval_do_not_launch_twice(tmp_path):
    config = settings(tmp_path)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    starter = RecordedStarter()
    with loopback_client(create_app(config, coordinator=c, job_starter=starter)) as client:
        with ThreadPoolExecutor(max_workers=4) as pool:
            rs = list(pool.map(lambda _: post_episode(client), range(4)))
        assert all(r.status_code == 202 for r in rs)
        ids = {(r.json()["episode_id"], r.json()["active_run_id"]) for r in rs}
        assert len(ids) == 1 and len(starter.calls) == 1
        eid = starter.calls[0][0]
        assert post_episode(client, body=create_body("vedas")).status_code == 409
        assert (
            post_episode(
                client, key="bad-topic", body={"question": "Invent a different topic"}
            ).status_code
            == 422
        )
        # Test-only state-machine fixture to reach approval without media calls.
        draft = asyncio.run(run_draft(c, asyncio.run(c.state.read(eid)).state))
        view = client.get(f"/api/episodes/{eid}").json()
        assert view["approval"]["script_sha256"] == draft.candidate_script.sha256
        wrong = client.post(
            f"/api/episodes/{eid}/approve",
            json={
                "revision": 1,
                "script_sha256": "a" * 64,
            },
        )
        assert wrong.status_code == 409 and len(starter.calls) == 1
        body = view["approval"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            approvals = list(
                pool.map(lambda _: client.post(f"/api/episodes/{eid}/approve", json=body), range(4))
            )
        assert sorted(r.status_code for r in approvals) == [202, 409, 409, 409]
        assert len(starter.calls) == 2
        assert starter.calls[0][0] == starter.calls[1][0] == eid
        assert starter.calls[0][1] != starter.calls[1][1]


def test_launch_acceptance_does_not_block_independent_http(tmp_path):
    class Delayed(RecordedStarter):
        entered = threading.Event()
        release = threading.Event()

        async def start(self, state):
            self.entered.set()
            await asyncio.to_thread(self.release.wait, 10)
            return await super().start(state)

    starter = Delayed()
    with loopback_client(create_app(settings(tmp_path), job_starter=starter)) as client:
        with ThreadPoolExecutor(max_workers=1) as pool:
            waiting = pool.submit(post_episode, client)
            assert starter.entered.wait(5)
            assert not waiting.done()
            try:
                assert client.get("/api/health").status_code == 200
                assert len(client.get("/api/episodes").json()) == 1
            finally:
                starter.release.set()
            assert waiting.result(timeout=5).status_code == 202


def test_unknown_launch_never_retries_blindly_and_confirmed_exit_reconciles(tmp_path):
    starter = RecordedStarter("unknown")
    with loopback_client(create_app(settings(tmp_path), job_starter=starter)) as client:
        start = post_episode(client).json()
        eid = start["episode_id"]
        assert start["status"] == "start_unknown"
        assert post_episode(client).json()["active_run_id"] == start["active_run_id"]
        assert len(starter.calls) == 1
        assert client.get(f"/api/episodes/{eid}").json()["status"] == "start_unknown"
        starter.exit_code = 1  # only a confirmed exit may settle an unknown launch
        assert client.get(f"/api/episodes/{eid}").json()["status"] == "failed"
        assert len(starter.calls) == 1


def _principal(tenant, object_id):
    return base64.b64encode(
        json.dumps(
            {
                "auth_typ": "aad",
                "claims": [
                    {"typ": "tid", "val": str(tenant)},
                    {"typ": "oid", "val": str(object_id)},
                ],
            }
        ).encode()
    ).decode()


def test_entra_owner_required_and_local_remote_denied(tmp_path):
    tenant, owner_id = uuid4(), uuid4()
    config = settings(
        tmp_path,
        studio_auth="entra",
        studio_owner_tenant_id=tenant,
        studio_owner_object_id=owner_id,
    )
    starter = RecordedStarter()
    with TestClient(create_app(config, job_starter=starter)) as client:
        assert client.get("/api/episodes").status_code == 401
        assert (
            client.get(
                "/api/episodes", headers={"x-ms-client-principal": _principal(tenant, uuid4())}
            ).status_code
            == 403
        )
        assert (
            client.get("/api/episodes", headers={"x-ms-client-principal": "garbage"}).status_code
            == 401
        )
        headers = {"x-ms-client-principal": _principal(tenant, owner_id)}
        assert client.get("/api/episodes", headers=headers).status_code == 200
        assert (
            client.post(
                "/api/episodes",
                json=create_body(),
                headers={
                    **headers,
                    "Idempotency-Key": "cross-site",
                    "Origin": "https://other.invalid",
                },
            ).status_code
            == 403
        )
        assert not starter.calls
    with TestClient(create_app(settings(tmp_path), job_starter=starter)) as remote_client:
        assert remote_client.get("/api/episodes").status_code == 403


def test_owned_artifacts_cannot_be_read_via_guessed_uuid(tmp_path):
    config = settings(tmp_path)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    other = OwnerIdentity(tenant_id=uuid4(), object_id=uuid4())
    created = asyncio.run(
        c.create_episode(other, EpisodeInput(question=QUESTIONS["yoga"]), idempotency_key="private")
    )
    with loopback_client(
        create_app(config, coordinator=c, job_starter=RecordedStarter())
    ) as client:
        eid = created.state.episode_id
        assert client.get(f"/api/episodes/{eid}").status_code == 404
        assert (
            client.get(f"/api/episodes/{eid}/revisions/1/stages/M3/artifacts/script").status_code
            == 404
        )
        assert client.get("/api/episodes").json() == []


def test_studio_shell_same_origin_and_fixed_assets(tmp_path):
    app = create_app(settings(tmp_path), job_starter=RecordedStarter())
    with loopback_client(app) as client:
        root = client.get("/")
        # Python-only installations don't build the optional UI; the UI CI job does.
        assert root.status_code in {200, 503}
        if root.status_code == 200:
            assert "frame-ancestors 'none'" in root.headers["content-security-policy"]
            assert 'src="/studio-assets/studio.js"' in root.text
            assert client.get("/studio-assets/studio.js").status_code == 200
        soundtrack = client.get("/studio-assets/still-water-loop.mp3")
        assert soundtrack.status_code == 200
        assert soundtrack.headers["content-type"].startswith("audio/mpeg")
        assert len(soundtrack.content) > 1000
        assert client.get("/studio-assets/package.json").status_code == 404
    with TestClient(app, client=("192.0.2.1", 50000)) as client:
        assert client.get("/").status_code == 403
        assert client.get("/studio-assets/studio.js").status_code == 403


def test_studio_shell_sends_same_origin_referrer_policy(tmp_path, monkeypatch):
    from backend.api import main as api

    dist = tmp_path / "frontend" / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<html>Studio</html>", encoding="utf-8")
    (assets / "studio.js").write_text(";", encoding="utf-8")
    monkeypatch.setattr(api, "FilePath", lambda _: tmp_path / "backend" / "api" / "main.py")
    with loopback_client(create_app(settings(tmp_path), job_starter=RecordedStarter())) as client:
        for path in ("/", "/studio-assets/studio.js"):
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers["referrer-policy"] == "same-origin"
            assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_cloud_api_locks_bootstrap_and_does_not_require_provider_keys(tmp_path):
    from backend.api.studio import LocalArtifactDelivery
    from tests.test_azure_storage import _cloud_config

    config = _cloud_config(tmp_path, studio_mode="live")
    identity = _principal(config.studio_owner_tenant_id, config.studio_owner_object_id)
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    starter = RecordedStarter()
    for enabled in (False, True):
        cfg = config.model_copy(update={"studio_serving_enabled": enabled})
        app = create_app(
            cfg,
            coordinator=c,
            job_starter=starter,
            artifact_delivery=LocalArtifactDelivery(c.artifacts),
        )
        with TestClient(app) as client:
            health = client.get("/api/health").json()
            assert health["provider_readiness"] == "validated_at_job_dispatch"
            assert health["live_ready"] is None and health["live_missing_settings"] == {}
            hdr = {"x-ms-client-principal": identity, "Idempotency-Key": "valid-live-request"}
            payload = {
                "question": "What is cosmic order?",
                "mode": "live",
                "draft_paid_authorized": True,
            }
            received = client.post("/api/episodes", headers=hdr, json=payload)
            assert received.status_code == (202 if enabled else 503), received.text
            if not enabled:
                assert client.get("/", headers=hdr).status_code == 503
                assert not starter.calls
            assert client.get("/openapi.json").status_code == 404
    assert len(starter.calls) == 1


def test_manual_api_rejects_machine_binding_or_approval_fields(tmp_path):
    config = settings(tmp_path)
    starter = RecordedStarter()
    with loopback_client(create_app(config, job_starter=starter)) as client:
        body = {
            **create_body(),
            "autonomous_demo": {"policy_id": "tao-test", "local_day": "2027-01-01", "attempt": 1},
        }
        assert post_episode(client, body=body).status_code == 422
        assert not starter.calls
        # Even when a caller supplies arbitrary machine proof bytes, public approval schema
        # rejects the extra field before reaching the coordinator.
        response = client.post(
            f"/api/episodes/{uuid4()}/approve",
            json={
                "revision": 1,
                "script_sha256": "a" * 64,
                "authorize_paid_calls": False,
                "source": "machine_offline",
                "review_proof": {"sha256": "b" * 64},
            },
        )
        assert response.status_code == 422
        assert not starter.calls
