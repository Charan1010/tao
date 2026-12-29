"""M6 joins a fresh application episode, preserving exact M2–M5 provenance."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from backend.agents.visual_context import VisualContext
from backend.agents.visual_director import baseline_direction
from backend.agents.visual_style import style_prompt_errors
from backend.core.config import StudioMode
from backend.core.models import EpisodeStatus as S
from backend.providers.azure_image import FixtureImageProvider
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import Stage
from backend.workflows.produce_audio import begin_production, run_storyboard_and_audio
from backend.workflows.produce_visual import VisualRuntime, run_visual_stage
from tests.test_produce_audio_workflow import draft_and_approve, runtime


def fixture_director(context: VisualContext) -> ScriptedLanguageModel:
    plan = baseline_direction(context)
    for row in plan["asset_directions"]:
        if style_prompt_errors(context, row["image_prompt"]):
            row["image_prompt"] = "Synthetic fixture for approved asset " + row["asset_id"]
    return ScriptedLanguageModel([scripted_json(plan)])


def visuals() -> VisualRuntime:
    return VisualRuntime(StudioMode.DEMO, fixture_director, None, FixtureImageProvider)


async def prep(tmp_path, monkeypatch, corpus):
    c, state, settings = await draft_and_approve(tmp_path, monkeypatch, corpus)
    work = await begin_production(
        c,
        episode_id=state.episode_id,
        revision=1,
        run_id=state.active_run_id,
        settings=settings,
        mode=StudioMode.DEMO,
    )
    state = await run_storyboard_and_audio(work, settings, runtime())
    assert state.next_stage == Stage.M6
    return c, work, state


@pytest.mark.parametrize(("corpus", "category"), [("yoga", "yoga"), ("vedas", "vedic")])
async def test_fresh_corpus_application_uuid_visual_handoff(
    tmp_path, monkeypatch, corpus, category
):
    c, work, state = await prep(tmp_path, monkeypatch, corpus)
    result = await run_visual_stage(work, visuals())
    assert result.status == S.RENDERING and result.next_stage == Stage.M7
    assert result.active_run_id == state.active_run_id
    m6 = await c.read_manifest(result, Stage.M6, verify_outputs=True)
    context = await work.load_json(m6.outputs["context"])
    report = await work.load_json(m6.outputs["report"])
    assert context["source"]["source_id_kind"] == "application"
    assert context["source"]["m5_run_id"] == str(state.active_run_id)
    assert context["visual_style"]["setting_category"] == category
    assert report["synthetic"] and report["technical_handoff_ready"]
    assert not report["cinematic_refine"]
    assert "contact_sheet" in m6.outputs
    assert m6.inputs[Stage.M5] == state.stage_manifests[Stage.M5]
    audio_source = m6.outputs["source_audio_timeline"]
    m5 = await c.read_manifest(result, Stage.M5)
    assert audio_source.sha256 == m5.outputs["measured_timeline"].sha256
    selected = await work.load_json(m6.outputs["asset_manifest"])
    for row in selected["assets"]:
        pointer = m6.outputs[f"asset_{row['asset_id']}"]
        assert pointer.sha256 == row["sha256"]
        assert pointer.content_type.startswith("image/")
    events = await c.state.list_events(state.episode_id, after=0, limit=100)
    decisions = [e.payload for e in events if e.kind == "visual_candidate_review"]
    assert decisions and all(r["status"] == "synthetic_fixture" for r in decisions)
    assert {r["asset_id"] for r in decisions} == {a["asset_id"] for a in selected["assets"]}
    reviews = [e.payload for e in events if e.kind == "visual_review"]
    assert {r["asset_id"] for r in reviews} == {a["asset_id"] for a in selected["assets"]}
    # The same state also contains the original approved script hash.
    assert result.approval == state.approval


async def test_m6_cannot_silently_switch_live_provider_or_lose_claim(tmp_path, monkeypatch):
    c, work, state = await prep(tmp_path, monkeypatch, "yoga")
    with pytest.raises(StateConflict, match="runtime mode"):
        await run_visual_stage(work, replace(visuals(), mode=StudioMode.LIVE))
    assert (await c.state.read(state.episode_id)).state == state
    corrupt = await c.read_manifest(state, Stage.M5)
    (tmp_path / "artifacts" / corrupt.outputs["measured_timeline"].key).write_bytes(
        json.dumps({"wrong": True}).encode()
    )
    with pytest.raises(StateConflict, match="hash"):
        await run_visual_stage(work, visuals())


async def test_selected_visual_preview_is_delivered_before_stage_manifest(tmp_path, monkeypatch):
    """A separate job's first selected image is available through the actual owner API."""
    from hashlib import sha256
    from uuid import uuid4

    from fastapi.testclient import TestClient

    from backend.api.main import create_app
    from backend.core.config import Settings
    from tests.test_studio_api import RecordedStarter, _principal

    c, work, state = await prep(tmp_path, monkeypatch, "yoga")
    settings = Settings(
        _env_file=None,
        studio_data_dir=tmp_path,
        studio_auth="entra",
        studio_owner_tenant_id=state.owner.tenant_id,
        studio_owner_object_id=state.owner.object_id,
    )
    headers = {"x-ms-client-principal": _principal(state.owner.tenant_id, state.owner.object_id)}
    starter = RecordedStarter()
    app = create_app(settings, coordinator=c, job_starter=starter)
    original = FixtureImageProvider.generate
    calls = 0
    preview_url = None
    with TestClient(app) as client:

        async def inspect_before_next(provider, request):
            nonlocal calls, preview_url
            calls += 1
            if calls == 2:
                latest = (await c.state.read(state.episode_id)).state
                assert latest.next_stage == Stage.M6
                assert Stage.M6 not in latest.stage_manifests
                base = f"/api/episodes/{state.episode_id}"
                receipt = client.get(base + "/events", headers=headers)
                assert receipt.status_code == 200
                rows = receipt.json()["events"]
                first = next(e for e in rows if e["kind"] == "visual_asset_preview")
                selected = next(e for e in rows if e["kind"] == "visual_asset_selected")
                assert first["sequence"] < selected["sequence"]
                rejected_path = next(e for e in rows if e["kind"] == "image_candidate")
                prefix = base + f"/revisions/1/visual-previews/{state.active_run_id}"
                first_image = client.get(prefix + f"/{first['sequence']}", headers=headers)
                assert first_image.status_code == 200
                assert sha256(first_image.content).hexdigest() == first["payload"]["sha256"]
                preview_url = prefix + f"/{selected['sequence']}"
                image = client.get(preview_url, headers=headers)
                assert image.status_code == 200
                assert image.headers["content-type"] == selected["payload"]["content_type"]
                assert sha256(image.content).hexdigest() == selected["payload"]["sha256"]
                assert client.get(preview_url).status_code == 401
                assert (
                    client.get(
                        preview_url,
                        headers={
                            "x-ms-client-principal": _principal(state.owner.tenant_id, uuid4())
                        },
                    ).status_code
                    == 403
                )
                assert (
                    client.get(
                        preview_url.replace(str(state.active_run_id), str(uuid4())), headers=headers
                    ).status_code
                    == 404
                )
                assert (
                    client.get(
                        preview_url.replace("/revisions/1/", "/revisions/2/"), headers=headers
                    ).status_code
                    == 404
                )
                assert (
                    client.get(
                        preview_url.replace(str(state.episode_id), str(uuid4())), headers=headers
                    ).status_code
                    == 404
                )
                assert (
                    client.get(
                        prefix + f"/{rejected_path['sequence']}", headers=headers
                    ).status_code
                    == 404
                )
            return await original(provider, request)

        monkeypatch.setattr(FixtureImageProvider, "generate", inspect_before_next)
        result = await run_visual_stage(work, visuals())
        assert result.next_stage == Stage.M7 and preview_url
        assert client.get(preview_url, headers=headers).status_code == 200
        final = await c.read_manifest(result, Stage.M6, verify_outputs=True)
        assert "asset_manifest" in final.outputs
