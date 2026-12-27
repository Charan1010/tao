import copy
import json
from pathlib import Path

import pytest

from backend.agents.visual_cinematic import base_cues, sequence_payload
from backend.agents.visual_context import VisualContext, VisualFailed
from backend.agents.visual_director import _messages, baseline_direction, cinematic_wire_plan
from backend.agents.visual_pipeline import (
    VisualLimits,
    _generate_or_reuse,
    prepare_resume,
    run_visual_pipeline,
)
from backend.agents.visual_style import selected_style, with_style
from backend.providers.azure_image import ImageRequest
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json
from backend.storage.local import LocalArtifactStore
from scripts.demo_visual import fixture_context
from tests.test_visual import CountingFixture, good_review
from tests.test_visual_cinematic import (
    ActualReviewFixture,
    defect_review,
    measured_fixture,
    response_for,
)


@pytest.mark.parametrize("family,category", [("gita", "epic_gita"), ("katha", "upanishadic")])
def test_style_profile_is_source_grounded_and_preserves_input(family, category):
    c = fixture_context(family)
    assert with_style(c, "0").payload == c.payload
    assert _messages(with_style(c, "0")) == _messages(c)
    for mode in ("1", "2"):
        styled = with_style(c, mode)
        p = selected_style(styled)
        assert p["setting_category"] == category
        assert p["mode"] == mode and len(p["sha256"]) == 64
        assert {k: v for k, v in styled.payload.items() if k != "visual_style"} == c.payload
        assert styled.raw_files == c.raw_files
        messages = _messages(styled)
        assert "approved art direction" in messages[0]["content"]
        assert json.loads(messages[1]["content"])["visual_style"] == p
        assert "above incompatible M4" in p["priority"]
        assert "No lettering" in p["priority"]
    assert selected_style(with_style(c, "1")) != selected_style(with_style(c, "2"))


def test_unknown_mixed_and_unverified_sources_are_not_guessed():
    c = fixture_context("gita")
    payload = copy.deepcopy(c.payload)
    reg = payload["research"]["evidence_registry"]
    reg["extra"] = {"locus": "up:katha.1.2.1", "verification_status": "verified_quote"}
    mixed = VisualContext(payload, c.raw_files)
    assert selected_style(with_style(mixed, "1"))["setting_category"] == "generic_or_mixed"
    reg["extra"]["verification_status"] = "unverified"
    assert selected_style(with_style(mixed, "2"))["setting_category"] == "epic_gita"
    reg.clear()
    assert selected_style(with_style(mixed, "2"))["setting_category"] == "generic_or_mixed"
    with pytest.raises(VisualFailed, match="Unknown"):
        with_style(c, "3")


@pytest.mark.asyncio
async def test_style_identity_isolated_even_with_identical_request(tmp_path):
    c = fixture_context("gita")
    store = LocalArtifactStore(tmp_path)
    provider = CountingFixture()
    request = ImageRequest("A001", "Identical test image prompt", 256, 256, 1)
    keys = []
    for mode in ("0", "1", "2"):
        styled = with_style(c, mode)
        _, hit, key = await _generate_or_reuse(
            store, styled, provider, request, "same_source", can_generate=True
        )
        assert not hit
        keys.append(key)
        _, hit, repeat = await _generate_or_reuse(
            store, styled, provider, request, "same_source", can_generate=False
        )
        assert hit and repeat == key
    assert len(set(keys)) == len(provider.calls) == 3


@pytest.mark.asyncio
async def test_resume_style_mismatch_and_legacy_mode_zero(tmp_path):
    c = fixture_context("gita")
    provider = CountingFixture()
    for mode in ("0", "1"):
        style = with_style(c, mode)
        store = LocalArtifactStore(tmp_path / mode)
        result = await run_visual_pipeline(
            style,
            store,
            director=ScriptedLanguageModel([scripted_json(baseline_direction(style))]),
            provider=provider,
            limits=VisualLimits(max_images=6),
        )
        assert result.report["visual_style"] == selected_style(style)
        assert result.manifest["visual_style"] == result.shot_manifest["visual_style"]
        if mode == "0":
            # Recreate legacy files that predate explicit provenance.
            for path in (tmp_path / mode).rglob("*.json"):
                data = json.loads(path.read_bytes())
                if isinstance(data, dict) and "visual_style" in data:
                    data.pop("visual_style")
                    path.write_text(json.dumps(data))
        prior = await prepare_resume(style, store, provider, run_id="1", mode="llm")
        assert len(prior.records) == 6
        with pytest.raises(VisualFailed, match="style mismatch"):
            await prepare_resume(with_style(c, "2"), store, provider, run_id="1", mode="llm")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,family", [("1", "gita"), ("2", "katha")])
async def test_style_reaches_same_reviewer_repair_and_sequence(mode, family, tmp_path):
    c = with_style(measured_fixture(family), mode)
    p = baseline_direction(c)
    ids = [a["asset_id"] for a in c.assets]
    director = ScriptedLanguageModel([scripted_json(cinematic_wire_plan(p))])
    good = good_review()
    revised = "Dark faceless silhouette with fine soft gold contour, natural coherent limbs."
    review = ScriptedLanguageModel(
        [
            *[scripted_json(good) for _ in ids[:-1]],
            scripted_json(defect_review(revised)),
            scripted_json({**good, "comparison_verdict": "improved"}),
            scripted_json(response_for(base_cues(c), ids)),
        ]
    )
    provider = ActualReviewFixture()
    result = await run_visual_pipeline(
        c,
        LocalArtifactStore(tmp_path),
        director=director,
        provider=provider,
        review_model=review,
        cinematic_refine=True,
        limits=VisualLimits(max_images=len(ids) + 2, max_repairs=2),
    )
    assert len(director.requests) == 1
    assert result.report["scene_rewrite_calls"] == 0
    assert result.report["replacement_attempted_asset_ids"] == [ids[-1]]
    assert len(provider.calls) == len(ids) + 1
    assert revised in provider.calls[-1].prompt
    for request in review.requests:
        payload = json.loads(request["messages"][1]["content"][0]["text"])
        assert payload["visual_style"] == selected_style(c)
        assert "approved art direction" in request["messages"][0]["content"]
    assert (
        sequence_payload(c, p, base_cues(c), ids, [], final=False)["visual_style"]["mode"] == mode
    )
    cues = result.shot_manifest["visual_cues"]
    assert all(x["end_sample"] == y["start_sample"] for x, y in zip(cues, cues[1:], strict=False))


def test_workflow_exposes_default_and_passes_choice():
    workflow = Path(".github/workflows/visual-integration.yml").read_text()
    assert 'default: "0"\n        options: ["0", "1", "2"]' in workflow
    assert workflow.count('--visual-style "$VISUAL_STYLE"') == 2
