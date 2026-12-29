from __future__ import annotations

import base64
import copy
import io
import json

import httpx2 as httpx
import pytest
from PIL import Image

from backend.agents.visual_context import (
    VisualContext,
    VisualFailed,
    prepare_visual_context,
    sha256,
)
from backend.agents.visual_director import (
    baseline_direction,
    direct_visuals,
    requests_generated_text,
    validate_direction,
)
from backend.agents.visual_pipeline import VisualLimits, run_visual_pipeline
from backend.agents.visual_review import VisualReview, review_image
from backend.providers.azure_image import (
    AzureFluxImageProvider,
    FixtureImageProvider,
    ImageFailed,
    ImageRequest,
    ImageResult,
    ReferenceImage,
    normalize_flux_url,
    validate_image,
)
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json
from backend.storage.local import LocalArtifactStore
from scripts.demo_visual import fixture_context, main


@pytest.fixture
def gita() -> VisualContext:
    return fixture_context("gita")


@pytest.fixture
def katha() -> VisualContext:
    return fixture_context("katha")


def rebuild(context: VisualContext, files: dict[str, bytes]) -> VisualContext:
    source = context.payload["source"]
    return prepare_visual_context(
        files,
        fixture=True,
        **{
            k: source[k]
            for k in ("episode_id", "revision", "m2_run_id", "m3_run_id", "m4_run_id", "m5_run_id")
        },
    )


def bitmap(width=128, height=192) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "#345678").save(buf, "PNG")
    return buf.getvalue()


def test_actual_fixtures_and_provenance(gita, katha):
    assert [(len(x.assets), len(x.shots)) for x in (gita, katha)] == [(6, 8), (7, 11)]
    assert sum(s["asset_id"] is None for c in (gita, katha) for s in c.shots) == 6
    assert gita.payload["warnings"]  # accepted M2 partial coverage, not hidden
    assert gita.payload["optional_audio"] is None
    assert gita.payload["source"]["fixture"]
    for context in (gita, katha):
        assert context.payload["research"]["evidence_aliases"]
        assert context.payload["research"]["research_findings"]
        for asset in context.assets:
            assert asset["shot_ids"]
        assert validate_direction(baseline_direction(context), context) == ([], [])


def test_source_tampering_rejected(gita):
    files = dict(gita.raw_files)
    files["script.json"] += b" "
    with pytest.raises((VisualFailed, RuntimeError)):
        rebuild(gita, files)


def simulated_audio(gita):
    # Test-only synthetic timing, not the actual private M5 run.
    files = dict(gita.raw_files)
    source = gita.payload["source"]
    hashes = {
        key: source["sha256"][name]
        for name, key in [
            ("script.json", "script_json_sha256"),
            ("script_context.json", "script_context_sha256"),
            ("script_report.json", "script_report_sha256"),
            ("storyboard.json", "storyboard_sha256"),
            ("storyboard_context.json", "storyboard_context_sha256"),
            ("storyboard_report.json", "storyboard_report_sha256"),
        ]
    }
    hashes["canonical_spoken_text_sha256"] = sha256(
        json.loads(files["script.json"])["canonical_spoken_sequence"]["spoken_text"].encode()
    )
    tl = {
        "source": {
            "episode_id": gita.episode_id,
            "revision": gita.revision,
            "m3_run_id": source["m3_run_id"],
            "m4_run_id": source["m4_run_id"],
            "source_hashes": hashes,
        },
        "status": "ready",
        "synthetic": True,
        "audio": {"total_samples": len(gita.shots) * 24000},
        "warnings": [],
        "shots": [
            {
                "shot_id": s["shot_id"],
                "asset_id": s["asset_id"],
                "start_sample": i * 24000,
                "end_sample": (i + 1) * 24000,
            }
            for i, s in enumerate(gita.shots)
        ],
    }
    files["audio_timeline.json"] = json.dumps(tl).encode()
    files["audio_direction.json"] = json.dumps(
        {"source_hashes": hashes, "performance_spans": []}
    ).encode()
    return files


def rebuild_with_audio(gita, files):
    src = gita.payload["source"]
    return prepare_visual_context(
        files,
        episode_id=gita.episode_id,
        revision=gita.revision,
        m2_run_id=src["m2_run_id"],
        m3_run_id=src["m3_run_id"],
        m4_run_id=src["m4_run_id"],
        m5_run_id="1",
        fixture=True,
    )


def test_m5_mismatch_rejected(gita):
    files = simulated_audio(gita)
    tl = json.loads(files["audio_timeline.json"])
    tl["source"]["episode_id"] = "00000000-0000-0000-0000-000000000000"
    files["audio_timeline.json"] = json.dumps(tl).encode()
    with pytest.raises(VisualFailed, match="M5 source mismatch"):
        rebuild_with_audio(gita, files)


def test_m5_optional(gita):
    assert gita.payload["optional_audio"] is None
    with_audio = rebuild_with_audio(gita, simulated_audio(gita))
    assert with_audio.payload["optional_audio"]["timing_kind"] == "synthetic_fixture"
    assert len(with_audio.assets) == 6


def test_synthetic_m2_rejected_live(gita):
    src = gita.payload["source"]
    with pytest.raises(VisualFailed, match="Synthetic M2"):
        prepare_visual_context(
            gita.raw_files,
            episode_id=gita.episode_id,
            revision=gita.revision,
            m2_run_id=src["m2_run_id"],
            m3_run_id=src["m3_run_id"],
            m4_run_id=src["m4_run_id"],
        )


def test_manuscript_reconciliation(katha):
    row = next(r for r in baseline_direction(katha)["asset_directions"] if r["asset_id"] == "A002")
    assert "unmarked paper" in row["image_prompt"]
    assert "bilingual English overlay" not in row["image_prompt"]
    assert requests_generated_text("manuscript with Sanskrit text in Devanagari script")
    assert not requests_generated_text("manuscript with no readable text")
    assert katha.payload["ordered_shots"][2]["verse_overlay"]["source"]["original_text"]


@pytest.mark.parametrize(
    "change",
    ["unknown", "duplicate", "wrong_shots", "bad_ref", "bad_rect", "evidence", "writing", "path"],
)
def test_invalid_direction(gita, change):
    plan = baseline_direction(gita)
    row = plan["asset_directions"][0]
    if change == "unknown":
        row["asset_id"] = "A099"
    elif change == "duplicate":
        plan["asset_directions"].append(copy.deepcopy(row))
    elif change == "wrong_shots":
        row["shot_ids"] = ["S008"]
    elif change == "bad_ref":
        row["references"] = [
            {"asset_id": "A007", "role": "identity", "preserve": "same person", "change": "pose"}
        ]
    elif change == "bad_rect":
        row["composition"]["subject_safe_rect"]["width"] = 1
    elif change == "evidence":
        row["evidence_ids"] = ["M3:E999"]
    elif change == "writing":
        row["image_prompt"] = "manuscript with Sanskrit text"
    elif change == "path":
        row["source_field_paths"] = ["bad.data"]
    assert validate_direction(plan, gita)[0]


@pytest.mark.asyncio
async def test_targeted_missing_id_retains_valid_rows(gita):
    complete = baseline_direction(gita)
    partial = copy.deepcopy(complete)
    missing = partial["asset_directions"].pop(2)
    llm = ScriptedLanguageModel(
        [scripted_json(partial), scripted_json({"asset_directions": [missing]})]
    )
    result = await direct_visuals(gita, llm, mode="llm")
    assert result.plan == complete
    assert result.attempts[0]["missing_ids"] == [missing["asset_id"]]
    assert result.attempts[1]["mode"] == "targeted"
    assert llm.requests[1]["messages"][1] == llm.requests[0]["messages"][1]
    assert missing["asset_id"] in llm.requests[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_broad_error_full_retry(gita):
    complete = baseline_direction(gita)
    broken = copy.deepcopy(complete)
    broken["asset_directions"][0]["asset_id"] = "A999"
    llm = ScriptedLanguageModel([scripted_json(broken), scripted_json(complete)])
    result = await direct_visuals(gita, llm, mode="llm")
    assert result.plan == complete and result.attempts[1]["mode"] == "full"


@pytest.mark.asyncio
async def test_wrong_patch_rejected(gita):
    complete = baseline_direction(gita)
    partial = copy.deepcopy(complete)
    partial["asset_directions"].pop()
    llm = ScriptedLanguageModel(
        [
            scripted_json(partial),
            scripted_json({"asset_directions": [complete["asset_directions"][0]]}),
        ]
    )
    result = await direct_visuals(gita, llm, mode="llm")
    assert result.plan is None


def test_endpoint_and_image_validation():
    assert normalize_flux_url("https://tao.api.cognitive.microsoft.com").endswith(
        "/flux-2-pro?api-version=preview"
    )
    with pytest.raises(ImageFailed):
        normalize_flux_url("https://example.com")
    with pytest.raises(ImageFailed):
        validate_image(b"bad")
    with pytest.raises(ImageFailed):
        validate_image(bitmap(), expected=(128, 128))
    assert validate_image(bitmap())["width"] == 128


@pytest.mark.asyncio
async def test_azure_base64_and_refs():
    ref = ReferenceImage("A001", "identity", bitmap())
    captured = {}

    def handler(request):
        captured["payload"] = json.loads(request.content)
        captured["auth"] = request.headers["authorization"]
        return httpx.Response(
            200, json={"data": [{"b64_json": base64.b64encode(bitmap()).decode()}], "id": "image-1"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = AzureFluxImageProvider(
            url="https://tao.api.cognitive.microsoft.com",
            model="FLUX.2-pro",
            api_key="test-not-a-real-key",
            authorize_paid=True,
            client=client,
        )
        result = await provider.generate(
            ImageRequest("A002", "quiet portrait", 128, 192, 42, (ref,))
        )
    assert result.request_id == "image-1" and not result.synthetic
    assert captured["payload"]["input_image"] == base64.b64encode(ref.data).decode()
    assert captured["payload"]["model"] == "FLUX.2-pro"
    assert captured["auth"] == "Bearer test-not-a-real-key"


@pytest.mark.asyncio
async def test_azure_download_no_key_and_no_redirect():
    calls = []

    def handler(request):
        calls.append((str(request.url), request.headers.get("authorization")))
        if request.method == "POST":
            return httpx.Response(
                200, json={"result": {"sample": "https://delivery.bfl.ai/img.png?sig=x"}}
            )
        return httpx.Response(200, content=bitmap())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = AzureFluxImageProvider(
            url="https://tao.api.cognitive.microsoft.com",
            model="FLUX.2-pro",
            api_key="test-not-a-real-key",
            authorize_paid=True,
            client=client,
        )
        result = await provider.generate(ImageRequest("A001", "river", 128, 192, 5))
    assert len(calls) == 2 and calls[1][1] is None and result.response_shape == "url"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,body,uncertain",
    [
        (401, {}, False),
        (429, {}, False),
        (503, {}, True),
        (200, {"id": "pending"}, True),
        (200, {"url": "https://example.com/image.png"}, True),
    ],
)
async def test_azure_failure_single_call(status, body, uncertain):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = AzureFluxImageProvider(
            url="https://tao.api.cognitive.microsoft.com",
            model="FLUX.2-pro",
            api_key="test-not-a-real-key",
            authorize_paid=True,
            client=client,
        )
        with pytest.raises(ImageFailed) as exc:
            await provider.generate(ImageRequest("A001", "river", 128, 192, 5))
    assert len(calls) == 1 and exc.value.uncertain == uncertain


def test_no_paid_authorization():
    with pytest.raises(ImageFailed, match="authorization"):
        AzureFluxImageProvider(
            url="https://tao.api.cognitive.microsoft.com",
            model="FLUX.2-pro",
            api_key="test-not-a-real-key",
            authorize_paid=False,
        )


class CountingFixture(FixtureImageProvider):
    def __init__(self):
        self.calls = []

    async def generate(self, request):
        self.calls.append(request)
        return await super().generate(request)


def with_reference(gita):
    plan = baseline_direction(gita)
    row = plan["asset_directions"][-1]
    row["references"] = [
        {
            "asset_id": "A001",
            "role": "identity",
            "preserve": "person and location",
            "change": "pose and lighting",
        }
    ]
    return plan


@pytest.mark.asyncio
async def test_real_fixture_pipeline_and_reference_cache(gita, tmp_path):
    plan = with_reference(gita)
    provider = CountingFixture()
    store = LocalArtifactStore(tmp_path)
    result = await run_visual_pipeline(
        gita,
        store,
        director=ScriptedLanguageModel([scripted_json(plan)]),
        provider=provider,
        limits=VisualLimits(max_images=6),
    )
    assert result.report["ready_count"] == 6 and len(result.shot_manifest["shots"]) == 8
    assert len(provider.calls) == 6 and provider.calls[-1].references[0].asset_id == "A001"
    assert all(
        s["asset_file"] is None for s in result.shot_manifest["shots"] if s["asset_id"] is None
    )
    assert result.report["synthetic"]
    second = await run_visual_pipeline(
        gita,
        store,
        director=ScriptedLanguageModel([scripted_json(plan)]),
        provider=provider,
        limits=VisualLimits(max_images=0),
        attempt=2,
    )
    assert second.report["cache_hits"] == 6 and len(provider.calls) == 6


@pytest.mark.asyncio
async def test_partial_budget(gita, tmp_path):
    provider = CountingFixture()
    result = await run_visual_pipeline(
        gita,
        LocalArtifactStore(tmp_path),
        director=None,
        mode="deterministic",
        provider=provider,
        limits=VisualLimits(max_images=1),
    )
    assert len(provider.calls) == 1 and result.report["status"] == "partial"


@pytest.mark.asyncio
async def test_failed_anchor_blocks_dependent(gita, tmp_path):
    class Failing(CountingFixture):
        async def generate(self, request):
            if request.asset_id == "A001":
                self.calls.append(request)
                raise ImageFailed("unknown submit", uncertain=True, request_id="fixture-1")
            return await super().generate(request)

    provider = Failing()
    plan = with_reference(gita)
    store = LocalArtifactStore(tmp_path)
    result = await run_visual_pipeline(
        gita,
        store,
        director=ScriptedLanguageModel([scripted_json(plan)]),
        provider=provider,
        limits=VisualLimits(max_images=6),
    )
    assert result.manifest["assets"][-1]["status"] == "blocked"
    assert all(r.asset_id != "A007" for r in provider.calls)
    second = await run_visual_pipeline(
        gita,
        store,
        director=ScriptedLanguageModel([scripted_json(plan)]),
        provider=provider,
        limits=VisualLimits(max_images=6),
        attempt=2,
    )
    assert second.manifest["assets"][0]["uncertain"]
    assert sum(r.asset_id == "A001" for r in provider.calls) == 1


def good_review():
    return {
        **dict.fromkeys(
            [
                "semantic_fit",
                "continuity",
                "aesthetics",
                "framing",
                "emotional_storytelling",
                "source_integrity",
            ],
            4,
        ),
        "issues": [],
        "summary": "Image matches the intended beat.",
    }


@pytest.mark.asyncio
async def test_critic_receives_actual_image(gita):
    plan = baseline_direction(gita)
    llm = ScriptedLanguageModel([scripted_json(good_review())])
    result, _ = await review_image(gita, plan, plan["asset_directions"][0], bitmap(), [], llm)
    assert result["status"] == "critic_pass" and result["requires_human_review"]
    content = llm.requests[0]["messages"][1]["content"]
    assert any(p["type"] == "image_url" for p in content)
    bad = good_review()
    bad["issues"] = [
        {
            "code": "text",
            "severity": "critical",
            "observation": "Fake writing",
            "suggested_change": "Blank manuscript",
        }
    ]
    assert not VisualReview.model_validate(bad).passes


@pytest.mark.asyncio
async def test_targeted_quality_repair(gita, tmp_path):
    class RealLookingProvider(CountingFixture):
        provider = "mock-real"
        model = "mock-model"

        async def generate(self, request):
            self.calls.append(request)
            result = await FixtureImageProvider().generate(request)
            return ImageResult(result.data, self.provider, self.model, "test-id", 0, "mock")

    provider = RealLookingProvider()
    plan = baseline_direction(gita)
    bad = good_review()
    bad["issues"] = [
        {
            "code": "framing",
            "severity": "critical",
            "observation": "Crop",
            "suggested_change": "Wider composition",
        }
    ]
    changed = copy.deepcopy(plan["asset_directions"][0])
    changed["image_prompt"] += " Wide, generous visual breathing room."
    director = ScriptedLanguageModel(
        [scripted_json(plan), scripted_json({"asset_directions": [changed]})]
    )
    critic = ScriptedLanguageModel(
        [scripted_json(bad), *[scripted_json(good_review()) for _ in range(6)]]
    )
    decisions = []

    async def candidate_review(asset_id, attempt, status):
        decisions.append((asset_id, attempt, status, len(provider.calls)))

    result = await run_visual_pipeline(
        gita,
        LocalArtifactStore(tmp_path),
        director=director,
        provider=provider,
        review_model=critic,
        limits=VisualLimits(max_images=7, max_repairs=1),
        on_candidate_review=candidate_review,
    )
    assert result.report["repair_requests"] == 1 and result.report["ready_count"] == 6
    assert [r.asset_id for r in provider.calls][:2] == ["A001", "A001"]
    assert len(provider.calls) == 7
    assert decisions[:2] == [
        ("A001", 1, "critic_reject", 1),
        ("A001", 2, "critic_pass", 2),
    ]


def test_cli_no_authorization(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sys.argv", ["demo_visual", "--input-mode", "smoke", "--out-dir", str(tmp_path)]
    )
    assert main() == 1
    assert (
        "authorization"
        in json.loads((tmp_path / "m6_visual_run_summary.json").read_text())["error"]
    )


@pytest.mark.asyncio
async def test_review_validation_retry_same_image(gita):
    bad = good_review()
    bad["summary"] = "x" * 701
    plan = baseline_direction(gita)
    llm = ScriptedLanguageModel([scripted_json(bad), scripted_json(good_review())])
    result, usage = await review_image(gita, plan, plan["asset_directions"][0], bitmap(), [], llm)
    assert result["status"] == "critic_pass" and usage.calls == 2
    assert result["review_attempts"][0]["validation_errors"][0]["loc"] == ("summary",)
    assert llm.requests[1]["messages"][1] == llm.requests[0]["messages"][1]
    assert "summary" in llm.requests[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_review_exhausted_records_exact_errors(gita):
    plan = baseline_direction(gita)
    invalid = good_review()
    invalid["semantic_fit"] = 5
    llm = ScriptedLanguageModel([scripted_json(invalid), scripted_json(invalid)])
    result, _ = await review_image(gita, plan, plan["asset_directions"][0], bitmap(), [], llm)
    assert result["status"] == "critic_unavailable"
    assert len(result["review_attempts"]) == 2
    assert result["review_attempts"][1]["validation_errors"][0]["loc"] == ("semantic_fit",)


def test_major_text_reject_even_with_high_scores():
    from backend.agents.visual_review import revalidate_existing_review

    bad = good_review()
    bad["issues"] = [
        {
            "code": "text",
            "severity": "major",
            "observation": "Legible writing",
            "suggested_change": "Remove writing",
        }
    ]
    assert not VisualReview.model_validate(bad).passes
    assert revalidate_existing_review({**bad, "status": "critic_pass"})["status"] == "critic_reject"


@pytest.mark.asyncio
async def test_unavailable_review_does_not_block_technical_dependencies(gita, tmp_path):
    class FakeReal(CountingFixture):
        provider = "mock-real"
        model = "mock-model"

        async def generate(self, request):
            self.calls.append(request)
            result = await FixtureImageProvider().generate(request)
            return ImageResult(result.data, self.provider, self.model, "test-id", 0, "mock")

    plan = with_reference(gita)
    provider = FakeReal()
    invalid = good_review()
    invalid["semantic_fit"] = 6
    critic = ScriptedLanguageModel(
        [
            scripted_json(invalid),
            scripted_json(invalid),
            *[scripted_json(good_review()) for _ in range(5)],
        ]
    )
    result = await run_visual_pipeline(
        gita,
        LocalArtifactStore(tmp_path),
        director=ScriptedLanguageModel([scripted_json(plan)]),
        provider=provider,
        review_model=critic,
        limits=VisualLimits(max_images=6),
    )
    assert result.report["status"] == "partial"  # never claim unreviewed asset passed
    assert result.report["ready_count"] == 5
    assert result.report["technically_usable_count"] == 6
    assert result.manifest["assets"][0]["status"] == "needs_review"
    assert provider.calls[-1].references[0].asset_id == "A001"
    assert len(provider.calls) == 6


@pytest.mark.asyncio
async def test_resume_caches_prior_images_with_zero_provider_calls(gita, tmp_path):
    from backend.agents.visual_pipeline import prepare_resume

    original = LocalArtifactStore(tmp_path / "old")
    new = LocalArtifactStore(tmp_path / "new")
    provider = CountingFixture()
    plan = with_reference(gita)
    await run_visual_pipeline(
        gita,
        original,
        director=ScriptedLanguageModel([scripted_json(plan)]),
        provider=provider,
        limits=VisualLimits(max_images=6),
    )
    resume = await prepare_resume(gita, original, provider, run_id="1", mode="llm")
    provider.calls.clear()
    result = await run_visual_pipeline(
        gita,
        new,
        director=None,
        provider=provider,
        limits=VisualLimits(max_images=0),
        resume=resume,
    )
    assert result.report["ready_count"] == 6 and result.report["new_images"] == 0
    assert result.report["cache_hits"] == 6 and not provider.calls
    assert result.report["director"]["usage"]["calls"] == 0
    # The new artifact is itself resumable, with materialized cache entries.
    next_resume = await prepare_resume(gita, new, provider, run_id="2", mode="llm")
    assert len(next_resume.records) == 6


@pytest.mark.asyncio
async def test_resume_wrong_source_rejected(gita, tmp_path):
    from backend.agents.visual_pipeline import prepare_resume

    store = LocalArtifactStore(tmp_path / "old")
    provider = CountingFixture()
    await run_visual_pipeline(
        gita,
        store,
        director=None,
        mode="deterministic",
        provider=provider,
        limits=VisualLimits(max_images=6),
    )
    changed = copy.deepcopy(gita.payload)
    changed["source"]["m4_run_id"] = "999"
    with pytest.raises(VisualFailed, match="source"):
        await prepare_resume(
            VisualContext(changed, gita.raw_files),
            store,
            provider,
            run_id="1",
            mode="deterministic",
        )
