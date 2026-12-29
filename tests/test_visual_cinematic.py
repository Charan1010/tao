from __future__ import annotations

import copy
import json

import pytest

from backend.agents.visual_cinematic import (
    assess_sequence,
    base_cues,
    cut_candidates,
    enforce_anchors,
    reference_prompt,
    refine_scene_before_generation,
)
from backend.agents.visual_context import VisualContext, VisualFailed
from backend.agents.visual_director import baseline_direction, cinematic_wire_plan
from backend.agents.visual_pipeline import VisualLimits, prepare_resume, run_visual_pipeline
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json
from backend.storage.local import LocalArtifactStore
from scripts.demo_visual import fixture_context
from tests.test_visual import CountingFixture, bitmap, good_review


def measured_fixture(family="gita"):
    """Test-only mock measured events; never shipped as actual speech timings."""
    base = fixture_context(family)
    payload = copy.deepcopy(base.payload)
    files = dict(base.raw_files)
    timeline = {"audio": {"sample_rate_hz": 24000}, "shots": [], "spans": []}
    for i, shot in enumerate(base.shots):
        sid = shot["shot_id"]
        start = i * 16 * 24000
        timeline["shots"].append(
            {"shot_id": sid, "start_sample": start, "end_sample": start + 16 * 24000}
        )
        for j, offset in enumerate((3, 8, 14)):
            timeline["spans"].append(
                {
                    "shot_id": sid,
                    "span_id": f"V{i:02d}{j}",
                    "start_sample": start + offset * 24000,
                    "text": "Test cue",
                }
            )
    files["audio_timeline.json"] = json.dumps(timeline).encode()
    payload["optional_audio"] = {
        "timing_kind": "measured",
        "directions": [],
        "shots": timeline["shots"],
    }
    return VisualContext(payload, files)


def anchor_plan(context):
    p = baseline_direction(context)
    ids = [a["asset_id"] for a in context.assets]
    anchor, second, third = ids[:3]
    p["episode_look"]["continuity_anchors"] = [
        {
            "continuity_id": "person",
            "kind": "person",
            "stable_traits": "Same adult and face",
            "anchor_asset_id": anchor,
            "applies_to_asset_ids": [anchor, second, third],
        }
    ]
    for row in p["asset_directions"][:3]:
        row["continuity_ids"] = ["person"]
    p["asset_directions"][1]["references"] = [
        {"asset_id": anchor, "role": "identity", "preserve": "Same face", "change": "New action"}
    ]
    p["asset_directions"][2]["references"] = [
        {"asset_id": second, "role": "identity", "preserve": "Same face", "change": "New action"}
    ]
    return p


def test_anchor_reference_canonical_and_preserve_existing():
    c = measured_fixture()
    old = anchor_plan(c)
    new, changes = enforce_anchors(c, old, [])
    assert new["asset_directions"][1] == old["asset_directions"][1]
    assert (
        new["asset_directions"][2]["references"][0]["asset_id"]
        == old["asset_directions"][0]["asset_id"]
    )
    assert "Reference image 1" in new["asset_directions"][2]["image_prompt"]
    assert "do not copy" in new["asset_directions"][2]["image_prompt"]
    assert len(changes) == 1
    assert old["asset_directions"][2] != new["asset_directions"][2]


def test_missing_katha_identity_reference_added():
    c = measured_fixture("katha")
    p = baseline_direction(c)
    p["episode_look"]["continuity_anchors"] = [
        {
            "continuity_id": "person",
            "kind": "person",
            "stable_traits": "Same adult and face",
            "anchor_asset_id": "A004",
            "applies_to_asset_ids": ["A004", "A006", "A009"],
        }
    ]
    for row in p["asset_directions"]:
        if row["asset_id"] in {"A004", "A006", "A009"}:
            row["continuity_ids"] = ["person"]
    new, changes = enforce_anchors(c, p, [])
    assert {x["asset_id"] for x in changes} == {"A006", "A009"}
    for row in new["asset_directions"]:
        if row["asset_id"] in {"A006", "A009"}:
            assert row["references"][0]["asset_id"] == "A004"


def test_reference_prompt_idempotent():
    ref = [{"asset_id": "A001", "role": "identity", "preserve": "Face", "change": "Different pose"}]
    p = reference_prompt("portrait", ref)
    assert reference_prompt(p, ref) == p


def test_timed_candidates_only_measured_safe_nonverse():
    c = measured_fixture()
    candidates = cut_candidates(c)
    assert len(candidates) == len(c.assets)
    assert all(x["start_sample"] - x["parent_start_sample"] == 8 * 24000 for x in candidates)
    assert not {x["parent_shot_id"] for x in candidates} & {
        s["shot_id"] for s in c.shots if s["asset_id"] is None
    }
    with pytest.raises(VisualFailed, match="M5"):
        cut_candidates(fixture_context("gita"))


def response_for(cues, image_ids, insert=None, repairs=None):
    return {
        "geometry": [
            {
                "asset_id": i,
                "focal_x": 0.5,
                "focal_y": 0.5,
                "subject_rect": {"x": 0.2, "y": 0.2, "width": 0.6, "height": 0.6},
                "caption_safe_rect": None,
                "safe_crop_margin_pct": 5,
                "screen_direction": "center",
                "confidence": "medium",
                "notes": "Observed",
            }
            for i in image_ids
        ],
        "transitions": [
            {
                "from_cue_id": a["cue_id"],
                "to_cue_id": b["cue_id"],
                "bridge": "Shared palette",
                "recommended_transition": "cut",
                "risk": "low",
                "notes": "Purposeful contrast",
            }
            for a, b in zip(cues, cues[1:], strict=False)
        ],
        "material_repairs": repairs or [],
        "inserts": [insert] if insert else [],
        "summary": "Mock evaluation of ordered image fixtures.",
    }


@pytest.mark.asyncio
async def test_sequence_actual_images_and_invalid_cut_retry():
    c = measured_fixture()
    p = baseline_direction(c)
    cues = base_cues(c)
    ids = [a["asset_id"] for a in c.assets]
    candidate = cut_candidates(c)[0]
    insert = {
        "parent_shot_id": candidate["parent_shot_id"],
        "cut_id": "C999",
        "image_prompt": "Close view of same hands at work with earth tones.",
        "reason": "Add detail at a new thought",
        "framing": "close-up",
        "motion": "slow_push",
    }
    bad = response_for(cues, ids, insert)
    good = copy.deepcopy(bad)
    good["inserts"][0]["cut_id"] = candidate["cut_id"]
    llm = ScriptedLanguageModel([scripted_json(bad), scripted_json(good)])
    r = await assess_sequence(c, p, cues, {i: bitmap() for i in ids}, llm, final=False)
    assert r.assessment and len(r.attempts) == 2
    assert r.attempts[0]["errors"]
    assert (
        sum(x["type"] == "image_url" for x in llm.requests[0]["messages"][1]["content"])
        == (len(ids) + 5) // 6
    )


@pytest.mark.asyncio
async def test_cinematic_refinement_reuses_unchanged_and_creates_timed_insert(tmp_path):
    c = measured_fixture()
    old = LocalArtifactStore(tmp_path / "old")
    new = LocalArtifactStore(tmp_path / "new")
    provider = CountingFixture()
    plan = anchor_plan(c)
    await run_visual_pipeline(
        c,
        old,
        director=ScriptedLanguageModel([scripted_json(plan)]),
        provider=provider,
        limits=VisualLimits(max_images=6),
    )
    resume = await prepare_resume(c, old, provider, run_id="1", mode="llm")
    candidate = cut_candidates(c)[0]
    sid = candidate["parent_shot_id"]
    insert = {
        "parent_shot_id": sid,
        "cut_id": candidate["cut_id"],
        "image_prompt": "A distinct close-up of the same person's quiet gesture, natural light.",
        "reason": "A meaningful new thought requires a closer frame",
        "framing": "close-up",
        "motion": "slow_push",
    }
    cues = base_cues(c)
    ids = [a["asset_id"] for a in c.assets]
    first = response_for(cues, ids, insert)
    final_cues = copy.deepcopy(cues)
    i = next(i for i, s in enumerate(cues) if s["cue_id"] == sid)
    final_cues.insert(i + 1, {"cue_id": sid + "-I001", "asset_id": "I001"})
    final_ids = list(dict.fromkeys(x["asset_id"] for x in final_cues if x["asset_id"]))
    second = response_for(final_cues, final_ids)
    reviewer = ScriptedLanguageModel([scripted_json(first), scripted_json(second)])
    provider.calls.clear()
    r = await run_visual_pipeline(
        c,
        new,
        director=ScriptedLanguageModel([]),
        provider=provider,
        review_model=reviewer,
        limits=VisualLimits(max_images=3),
        resume=resume,
        cinematic_refine=True,
    )
    assert r.report["status"] == "ready_for_review" and r.report["insert_count"] == 1
    assert r.report["new_images"] == 1  # existing complete cache + one measured insert
    assert r.report["cache_hits"] == 6
    assert len(r.shot_manifest["shots"]) == len(c.shots)
    actual = r.shot_manifest["visual_cues"]
    assert len(actual) == len(c.shots) + 1
    assert actual[i]["end_sample"] == actual[i + 1]["start_sample"] == candidate["start_sample"]
    assert actual[i + 1]["end_sample"] == candidate["parent_end_sample"]
    assert all(
        a["end_sample"] == b["start_sample"] for a, b in zip(actual, actual[1:], strict=False)
    )
    assert len(reviewer.requests) == 1
    assert provider.calls[0].references[0].asset_id == plan["asset_directions"][0]["asset_id"]


@pytest.mark.asyncio
async def test_cinematic_requires_director_and_review(tmp_path):
    c = measured_fixture()
    with pytest.raises(VisualFailed, match="LLM direction and review"):
        await run_visual_pipeline(
            c,
            LocalArtifactStore(tmp_path),
            director=None,
            provider=CountingFixture(),
            cinematic_refine=True,
        )


def test_forward_anchor_is_normalized_to_first_asset():
    c = measured_fixture("katha")
    p = baseline_direction(c)
    ids = [a["asset_id"] for a in c.assets]
    p["episode_look"]["continuity_anchors"] = [
        {
            "continuity_id": "person",
            "kind": "person",
            "stable_traits": "Same young adult",
            "anchor_asset_id": ids[2],
            "applies_to_asset_ids": [ids[0], ids[2], ids[3]],
        },
        {
            "continuity_id": "river",
            "kind": "location",
            "stable_traits": "Same river valley",
            "anchor_asset_id": ids[4],
            "applies_to_asset_ids": [ids[2], ids[4]],
        },
    ]
    revised, _ = enforce_anchors(c, p, [])
    anchors = revised["episode_look"]["continuity_anchors"]
    assert [a["anchor_asset_id"] for a in anchors] == [ids[0], ids[2]]
    assert revised["asset_directions"][2]["references"][0]["asset_id"] == ids[0]
    assert revised["asset_directions"][4]["references"][0]["asset_id"] == ids[2]


def scene_response(aid, previous=None):
    return {
        "asset_id": aid,
        "image_prompt": f"Coherent film, scene {aid}, natural gesture and modest light.",
        "previous_reference": previous,
        "bridge_reason": "Match color and angle while retaining the next planned scene's role.",
    }


@pytest.mark.asyncio
async def test_scene_adaptation_rejects_future_reference_and_retains_canon():
    c = measured_fixture()
    p = baseline_direction(c)
    ids = [a["asset_id"] for a in c.assets]
    bad = scene_response(
        ids[1], {"asset_id": ids[2], "role": "palette", "preserve": "colors", "change": "action"}
    )
    good = scene_response(
        ids[1], {"asset_id": ids[0], "role": "palette", "preserve": "colors", "change": "action"}
    )
    llm = ScriptedLanguageModel([scripted_json(bad), scripted_json(good)])
    updated, attempts, _ = await refine_scene_before_generation(
        c, p, ids[1], {ids[0]: bitmap()}, llm
    )
    assert updated is not None
    assert attempts[0]["errors"]
    assert updated["asset_directions"][1]["references"][0]["asset_id"] == ids[0]
    assert updated["asset_directions"][0] == p["asset_directions"][0]
    assert updated["asset_directions"][2:] == p["asset_directions"][2:]
    message = llm.requests[0]["messages"][1]["content"]
    data = json.loads(message[0]["text"])
    assert data["actual_previous_image_ids"] == [ids[0]]
    assert any(s["next"] is not None for s in data["adjacent_shots"])
    assert len(data["sequence_plan"]) == len(ids)
    assert any(x["type"] == "image_url" for x in message)


@pytest.mark.asyncio
async def test_fresh_single_workflow_no_prior_with_sequence_repair_and_cap(tmp_path):
    c = measured_fixture()
    plan = anchor_plan(c)
    ids = [a["asset_id"] for a in c.assets]
    provider = CountingFixture()
    director = ScriptedLanguageModel([scripted_json(cinematic_wire_plan(plan))])
    cues = base_cues(c)
    first = response_for(
        cues,
        ids,
        repairs=[
            {
                "asset_id": ids[-1],
                "reason": "Improve cut from both neighboring actual images",
                "revised_image_prompt": "Adjacent-match shot, natural hand, quiet palette.",
            }
        ],
    )
    final = response_for(cues, ids)
    reviewer = ScriptedLanguageModel([scripted_json(first), scripted_json(final)])
    store = LocalArtifactStore(tmp_path)
    result = await run_visual_pipeline(
        c,
        store,
        director=director,
        provider=provider,
        review_model=reviewer,
        limits=VisualLimits(max_images=len(ids) + 1, max_repairs=1),
        cinematic_refine=True,
    )
    assert result.report["status"] == "ready_for_review"
    assert result.report["cinematic_first_pass"] is True
    assert result.report["resumed_from_run_id"] is None
    assert [r.asset_id for r in provider.calls] == [*ids, ids[-1]]
    assert result.report["new_images"] == len(ids) + 1
    assert result.report["sequence_repairs"] == [{"asset_id": ids[-1], "status": "replaced"}]
    assert plan["asset_directions"][2]["image_prompt"] in provider.calls[2].prompt
    assert [r.asset_id for r in provider.calls[2].references] == [ids[0]]
    assert len(director.requests) == 1
    assert len(reviewer.requests) == 1
    assert result.report["scene_rewrite_calls"] == 0
    assert (
        sum(x["type"] == "image_url" for x in reviewer.requests[0]["messages"][1]["content"])
        == (len(ids) + 5) // 6
    )
    assert len(result.shot_manifest["shots"]) == len(c.shots)
    visual = result.shot_manifest["visual_cues"]
    assert all(
        a["end_sample"] == b["start_sample"] for a, b in zip(visual, visual[1:], strict=False)
    )
    # No base images duplicated; final selected repaired asset points at its own verified cache.
    resume = await prepare_resume(c, store, provider, run_id="2", mode="llm")
    assert len(resume.records) == len(ids)


@pytest.mark.asyncio
async def test_fresh_base_budget_is_not_spent_on_optional_sequence_repairs(tmp_path):
    c = measured_fixture()
    plan = baseline_direction(c)
    ids = [a["asset_id"] for a in c.assets]
    provider = CountingFixture()
    director = ScriptedLanguageModel([scripted_json(cinematic_wire_plan(plan))])
    cues = base_cues(c)
    assessment = response_for(
        cues,
        ids,
        repairs=[
            {
                "asset_id": ids[1],
                "reason": "Material continuity issue",
                "revised_image_prompt": "Correct the actual scene.",
            }
        ],
    )
    reviewer = ScriptedLanguageModel(
        [scripted_json(assessment), scripted_json(response_for(cues, ids))]
    )
    result = await run_visual_pipeline(
        c,
        LocalArtifactStore(tmp_path),
        director=director,
        provider=provider,
        review_model=reviewer,
        limits=VisualLimits(max_images=len(ids), max_repairs=2),
        cinematic_refine=True,
    )
    assert [r.asset_id for r in provider.calls] == ids
    assert result.report["sequence_repairs"][0]["status"] == "deferred_budget_or_mode"


@pytest.mark.parametrize("code", ["anatomy", "physical_coherence", "text"])
def test_major_visible_defects_fail_even_with_excellent_aesthetics(code):
    from backend.agents.visual_review import VisualReview

    review = good_review()
    review["issues"] = [
        {
            "code": code,
            "severity": "major",
            "observation": "Visible physical defect",
            "suggested_change": "Correct it",
        }
    ]
    assert not VisualReview.model_validate(review).passes
    review["issues"][0]["severity"] = "minor"
    assert VisualReview.model_validate(review).passes


@pytest.mark.asyncio
async def test_scene_rewrite_is_not_required_for_validated_global_plan(tmp_path):
    c = measured_fixture()
    p = baseline_direction(c)
    ids = [a["asset_id"] for a in c.assets]
    director = ScriptedLanguageModel([scripted_json(cinematic_wire_plan(p))])
    cues = base_cues(c)
    assessment = response_for(cues, ids)
    reviewer = ScriptedLanguageModel([scripted_json(assessment), scripted_json(assessment)])
    provider = CountingFixture()
    result = await run_visual_pipeline(
        c,
        LocalArtifactStore(tmp_path),
        director=director,
        provider=provider,
        review_model=reviewer,
        limits=VisualLimits(max_images=len(ids)),
        cinematic_refine=True,
    )
    assert result.report["scene_continuity_fallbacks"] == []
    assert result.report["scene_rewrite_calls"] == 0 and len(director.requests) == 1
    assert [r.asset_id for r in provider.calls] == ids
    assert result.report["status"] == "ready_for_review"
    assert provider.calls[0].prompt.startswith(p["asset_directions"][0]["image_prompt"])


@pytest.mark.asyncio
async def test_post_batch_anchor_repair_does_not_invalidate_selected_descendants(tmp_path):
    c = measured_fixture()
    p = anchor_plan(c)
    ids = [a["asset_id"] for a in c.assets]
    director = ScriptedLanguageModel(
        [
            scripted_json(cinematic_wire_plan(p)),
        ]
    )
    cues = base_cues(c)
    first = response_for(
        cues,
        ids,
        repairs=[
            {
                "asset_id": ids[0],
                "reason": "Material anchor defect",
                "revised_image_prompt": "Replacement with a corrected physical gesture.",
            }
        ],
    )
    final = response_for(cues, ids)
    reviewer = ScriptedLanguageModel([scripted_json(first), scripted_json(final)])
    provider = CountingFixture()
    result = await run_visual_pipeline(
        c,
        LocalArtifactStore(tmp_path),
        director=director,
        provider=provider,
        review_model=reviewer,
        limits=VisualLimits(max_images=len(ids) + 1, max_repairs=1),
        cinematic_refine=True,
    )
    assert [r.asset_id for r in provider.calls] == ids
    deferred = result.report["sequence_repairs"][0]
    assert deferred["status"] == "deferred_dependency" and ids[1] in deferred["dependent_asset_ids"]
    assert result.report["status"] == "ready_with_warnings"
    assert result.report["technical_handoff_ready"] and result.report["publication_blocked"]
    assert not result.report["cinematic_sequence_review_ready"]
    selected = result.manifest["assets"]
    assert selected[1]["reference_hashes"][0]["sha256"] == selected[0]["sha256"]


@pytest.mark.asyncio
async def test_live_scene_overlong_bridge_and_existing_reference_is_idempotent():
    c = measured_fixture()
    p = anchor_plan(c)
    aid = p["asset_directions"][1]["asset_id"]
    prior = p["asset_directions"][0]["asset_id"]
    response = scene_response(
        aid, {"asset_id": prior, "role": "identity", "preserve": "face", "change": "gesture"}
    )
    response["bridge_reason"] = "x" * 700
    llm = ScriptedLanguageModel([scripted_json(response)])
    result, attempts, _ = await refine_scene_before_generation(c, p, aid, {prior: bitmap()}, llm)
    assert result is not None and len(attempts) == 1
    assert result["asset_directions"][1]["references"] == p["asset_directions"][1]["references"]


@pytest.mark.asyncio
async def test_direction_conflict_retries_only_invalid_manuscript():
    from backend.agents.visual_director import direct_visuals

    c = measured_fixture("katha")
    p = baseline_direction(c)
    bad = copy.deepcopy(p)
    aid = bad["asset_directions"][1]["asset_id"]
    bad["asset_directions"][1]["image_prompt"] = "Manuscript displaying Sanskrit Devanagari script"
    llm = ScriptedLanguageModel(
        [scripted_json(bad), scripted_json({"asset_directions": [p["asset_directions"][1]]})]
    )
    result = await direct_visuals(c, llm, mode="llm")
    assert result.plan == p
    assert llm.requests[1]["response_schema"][0] == "visual_patch"
    assert aid in llm.requests[1]["messages"][-1]["content"]
    assert "unmarked aged pages" in llm.requests[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_failed_zero_image_episode_can_restart_while_sibling_reuses(tmp_path):
    c = measured_fixture()
    store = LocalArtifactStore(tmp_path)
    await run_visual_pipeline(
        c,
        store,
        director=ScriptedLanguageModel([]),
        provider=CountingFixture(),
        limits=VisualLimits(max_images=6),
    )
    assert await prepare_resume(c, store, CountingFixture(), run_id="42", mode="llm") is None


@pytest.mark.asyncio
async def test_safe_transport_diagnostics_and_preserved_resume(tmp_path):
    from backend.providers.azure_llm import LlmError

    c = measured_fixture()
    provider = CountingFixture()
    original = LocalArtifactStore(tmp_path / "original")
    await run_visual_pipeline(
        c,
        original,
        director=ScriptedLanguageModel([scripted_json(baseline_direction(c))]),
        provider=provider,
        limits=VisualLimits(max_images=6),
    )
    resume = await prepare_resume(c, original, provider, run_id="42", mode="llm")

    def fail(*args):
        raise LlmError("secret-url", category="http_status", status_code=400)

    provider.calls.clear()
    result = await run_visual_pipeline(
        c,
        LocalArtifactStore(tmp_path / "new"),
        director=ScriptedLanguageModel([]),
        provider=provider,
        review_model=ScriptedLanguageModel([fail]),
        resume=resume,
        cinematic_refine=True,
        limits=VisualLimits(max_images=6),
    )
    assert result.report["status"] == "ready_with_warnings"
    assert result.report["technical_handoff_ready"] and result.report["publication_blocked"]
    assert result.report["cache_hits"] == len(c.assets)
    assert not provider.calls
    assert len(result.manifest["assets"]) == len(c.assets)


@pytest.mark.asyncio
async def test_known_style_label_reconciles_but_not_factual_identity():
    from backend.agents.visual_director import direct_visuals, validate_direction

    c = measured_fixture("katha")
    p = baseline_direction(c)
    ids = [a["asset_id"] for a in c.assets]
    p["episode_look"]["continuity_anchors"] = [
        {
            "continuity_id": "palette",
            "kind": "palette",
            "stable_traits": "restrained warm light",
            "anchor_asset_id": ids[0],
            "applies_to_asset_ids": [ids[0]],
        }
    ]
    p["asset_directions"][1]["continuity_ids"] = ["palette"]
    result = await direct_visuals(c, ScriptedLanguageModel([scripted_json(p)]), mode="llm")
    assert result.plan is not None and len(result.attempts) == 1
    assert result.plan["episode_look"]["continuity_anchors"][0]["applies_to_asset_ids"] == ids[:2]
    assert result.attempts[0]["style_label_reconciliations"][0]["asset_id"] == ids[1]
    p["episode_look"]["continuity_anchors"][0]["kind"] = "person"
    assert validate_direction(p, c)[0]


@pytest.mark.asyncio
async def test_sequence_schema_400_fallback_keeps_actual_images_and_validates_locally():
    from backend.providers.azure_llm import JSON_OBJECT_RESPONSE, LlmError, LlmResponse

    c = measured_fixture()
    p = baseline_direction(c)
    ids = [a["asset_id"] for a in c.assets]
    cues = base_cues(c)

    def reject(*args):
        raise LlmError(
            "provider detail",
            category="schema_rejection",
            status_code=400,
            provider_code="invalid_json_schema",
            provider_param="response_format",
        )

    llm = ScriptedLanguageModel([reject, scripted_json(response_for(cues, ids))])
    r = await assess_sequence(c, p, cues, {i: bitmap() for i in ids}, llm, final=False)
    assert r.assessment and len(r.attempts) == 2
    assert r.attempts[0]["provider_code"] == "invalid_json_schema"
    assert r.attempts[1]["actual_image_ids"] == ids and r.attempts[1]["fallback_used"]
    assert llm.requests[1]["response_schema"] == JSON_OBJECT_RESPONSE
    for aid in ids:
        assert aid in " ".join(x.get("text", "") for x in llm.requests[1]["messages"][1]["content"])
    bad = response_for(cues, ids)
    bad["geometry"].pop()
    r = await assess_sequence(
        c,
        p,
        cues,
        {i: bitmap() for i in ids},
        ScriptedLanguageModel([reject, scripted_json(bad)]),
        final=False,
    )
    assert r.assessment is None and len(r.attempts) == 3
    llm = ScriptedLanguageModel(
        [reject, LlmResponse(content="{malformed"), scripted_json(response_for(cues, ids))]
    )
    r = await assess_sequence(c, p, cues, {i: bitmap() for i in ids}, llm, final=False)
    assert r.assessment is not None and len(r.attempts) == 3
    assert llm.requests[1]["messages"][1] == llm.requests[2]["messages"][1]
    assert llm.requests[2]["response_schema"] == JSON_OBJECT_RESPONSE


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["safety_rejection", "http_status", "APITimeoutError"])
async def test_sequence_never_fallback_for_safety_unknown_or_uncertain(category):
    from backend.providers.azure_llm import LlmError

    c = measured_fixture()
    p = baseline_direction(c)
    ids = [a["asset_id"] for a in c.assets]

    def reject(*args):
        raise LlmError("private provider text", category=category, status_code=400)

    llm = ScriptedLanguageModel([reject])
    r = await assess_sequence(c, p, base_cues(c), {i: bitmap() for i in ids}, llm, final=False)
    assert r.assessment is None and len(llm.requests) == 1
    assert "private provider text" not in json.dumps(r.attempts)


def test_reference_conditioning_long_metadata_keeps_full_creative_prompt():
    prompt = "a" * 1600
    refs = [
        {"asset_id": "A001", "role": "identity", "preserve": "x" * 300, "change": "y" * 300},
        {"asset_id": "A002", "role": "location", "preserve": "b" * 300, "change": "c" * 300},
    ]
    compiled = reference_prompt(prompt, refs)
    assert compiled.startswith(prompt)
    assert len(compiled) <= 3000
    assert "Reference image 1 is for identity" in compiled
    assert "Reference image 2 is for location" in compiled


def test_seven_distinct_actual_tiles_preserve_sheet_order_and_resolution():
    import base64
    import io

    from PIL import Image

    from backend.agents.visual_cinematic import sequence_contact_parts

    ids = [f"A{i:03d}" for i in range(1, 8)]
    parts = sequence_contact_parts(ids, {i: bitmap() for i in ids})
    assert len(parts) == 4
    assert parts[0]["text"].endswith(", ".join(ids[:6]))
    assert parts[2]["text"].endswith(ids[6])
    assert all(p["image_url"]["detail"] == "high" for p in parts[1::2])
    sizes = []
    for p in parts[1::2]:
        raw = base64.b64decode(p["image_url"]["url"].split(",", 1)[1])
        with Image.open(io.BytesIO(raw)) as im:
            sizes.append(im.size)
    assert sizes == [(1536, 1892), (512, 946)]


def test_anchor_untrusted_creative_metadata_does_not_enter_final_prompt():
    from backend.agents.visual_cinematic import final_image_prompt, final_prompt_errors

    c = measured_fixture("katha")
    p = baseline_direction(c)
    p["episode_look"]["continuity_anchors"] = [
        {
            "continuity_id": "scripture_manuscript",
            "kind": "object",
            "stable_traits": "ancient manuscript with Sanskrit Devanagari script, no visible text",
            "anchor_asset_id": "A002",
            "applies_to_asset_ids": ["A002", "A007"],
        }
    ]
    for row in p["asset_directions"]:
        if row["asset_id"] in {"A002", "A007"}:
            row["continuity_ids"] = ["scripture_manuscript"]
    revised, _ = enforce_anchors(c, p, [])
    row = next(r for r in revised["asset_directions"] if r["asset_id"] == "A007")
    assert row["references"][0]["asset_id"] == "A002"
    assert "Sanskrit Devanagari script" in row["references"][0]["preserve"]
    assert "Sanskrit Devanagari script" not in row["image_prompt"]
    compiled = final_image_prompt(row["image_prompt"], row["references"])
    assert not final_prompt_errors(compiled)
    assert "Reference image 1 is for object" in compiled


@pytest.mark.asyncio
async def test_final_prompt_overflow_gets_one_targeted_correction_before_provider(tmp_path):
    from backend.agents.visual_cinematic import final_prompt_errors

    c = measured_fixture()
    p = anchor_plan(c)
    aid = p["asset_directions"][-1]["asset_id"]
    row = p["asset_directions"][-1]
    row["image_prompt"] = "quiet scenery " + "x" * 2940
    row["references"] = [
        {
            "asset_id": p["asset_directions"][0]["asset_id"],
            "role": "palette",
            "preserve": "warm palette",
            "change": "different composition",
        }
    ]
    director = ScriptedLanguageModel(
        [
            scripted_json(p),
            scripted_json(
                {
                    "asset_id": aid,
                    "image_prompt": "Quiet original scenery with restrained natural light.",
                }
            ),
        ]
    )
    provider = CountingFixture()
    r = await run_visual_pipeline(
        c,
        LocalArtifactStore(tmp_path),
        director=director,
        provider=provider,
        limits=VisualLimits(max_images=len(c.assets)),
    )
    assert r.report["status"] == "ready_for_review"
    assert len(provider.calls) == len(c.assets)
    assert not final_prompt_errors(provider.calls[-1].prompt)
    assert "Quiet original scenery" in provider.calls[-1].prompt
    request = director.requests[1]["messages"][-1]["content"]
    assert "rejected_compiled_prompt" in request and "selected_references" in request


@pytest.mark.asyncio
async def test_final_prompt_invalid_correction_never_submits_asset(tmp_path):
    c = measured_fixture()
    p = baseline_direction(c)
    row = p["asset_directions"][-1]
    aid = row["asset_id"]
    row["image_prompt"] = "quiet scenery " + "x" * 2980
    director = ScriptedLanguageModel(
        [
            scripted_json(p),
            scripted_json(
                {"asset_id": aid, "image_prompt": "Manuscript showing Sanskrit Devanagari script."}
            ),
        ]
    )
    provider = CountingFixture()
    result = await run_visual_pipeline(
        c,
        LocalArtifactStore(tmp_path),
        director=director,
        provider=provider,
        limits=VisualLimits(max_images=len(c.assets)),
    )
    assert result.report["status"] == "partial"
    assert len(provider.calls) == len(c.assets) - 1
    assert all(call.asset_id != aid for call in provider.calls)
    assert len(director.requests) == 2


@pytest.mark.asyncio
async def test_model_cannot_hide_creative_text_behind_reserved_compiler_header():
    from backend.agents.visual_director import direct_visuals

    c = measured_fixture()
    p = baseline_direction(c)
    row = copy.deepcopy(p["asset_directions"][0])
    bad = copy.deepcopy(p)
    bad["asset_directions"][0]["image_prompt"] += "\nReference conditioning: new creative content"
    llm = ScriptedLanguageModel([scripted_json(bad), scripted_json({"asset_directions": [row]})])
    result = await direct_visuals(c, llm, mode="llm")
    assert result.plan == p
    assert llm.requests[1]["response_schema"][0] == "visual_patch"
    assert "reserved compiler header" in llm.requests[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_canonical_director_has_one_writable_registry_and_validates_wrong_ids():
    from backend.agents.visual_director import direct_visuals

    c = measured_fixture()
    p = anchor_plan(c)
    wire = cinematic_wire_plan(p)
    invalid = copy.deepcopy(wire)
    invalid["episode_look"]["continuity_anchors"][0]["applies_to_asset_ids"].append("A999")
    llm = ScriptedLanguageModel([scripted_json(invalid), scripted_json(wire)])
    result = await direct_visuals(c, llm, mode="llm", canonical_anchors=True)
    assert result.plan is not None and len(llm.requests) == 2
    props = llm.requests[0]["response_schema"][1]["properties"]["asset_directions"]["items"]
    assert "references" not in props["properties"] and "continuity_ids" not in props["properties"]
    assert (
        result.plan["asset_directions"][2]["references"][0]["asset_id"] == c.assets[0]["asset_id"]
    )
    # Model cannot invent a row-level membership separate from the registry.
    assert result.plan["asset_directions"][-1]["continuity_ids"] == []


class ActualReviewFixture(CountingFixture):
    provider = "mock-real-v3"
    model = "mock-real-v3"

    async def generate(self, request):
        from backend.providers.azure_image import FixtureImageProvider, ImageResult

        self.calls.append(request)
        synthetic = await FixtureImageProvider().generate(request)
        return ImageResult(synthetic.data, self.provider, self.model, "mock", 0, "mock")


def defect_review(prompt=None):
    review = good_review()
    review["issues"] = [
        {
            "code": "anatomy",
            "severity": "major",
            "observation": "Extra fingers",
            "suggested_change": "Natural hands",
        }
    ]
    review["revised_image_prompt"] = prompt
    return review


@pytest.mark.asyncio
async def test_v3_same_reviewer_repairs_once_and_no_second_sequence_repair(tmp_path):
    c = measured_fixture()
    p = anchor_plan(c)
    ids = [a["asset_id"] for a in c.assets]
    target = ids[-1]
    director = ScriptedLanguageModel([scripted_json(cinematic_wire_plan(p))])
    good = good_review()
    improved = {**good, "comparison_verdict": "improved"}
    sequence = response_for(
        base_cues(c),
        ids,
        repairs=[
            {
                "asset_id": target,
                "reason": "Another concern",
                "revised_image_prompt": "Natural closeup.",
            }
        ],
    )
    review = ScriptedLanguageModel(
        [
            *[scripted_json(good) for _ in ids[:-1]],
            scripted_json(
                defect_review("Natural hands, calm warm light and restrained composition.")
            ),
            scripted_json(improved),
            scripted_json(sequence),
        ]
    )
    provider = ActualReviewFixture()
    store = LocalArtifactStore(tmp_path)
    selected_previews = []

    async def selected(asset):
        assert asset["review"]["status"] == "critic_pass"
        assert not await store.exists(asset["file"].split("/assets/")[0] + "/asset_manifest.json")
        selected_previews.append((asset["asset_id"], asset["file"], len(provider.calls)))

    result = await run_visual_pipeline(
        c,
        store,
        director=director,
        provider=provider,
        review_model=review,
        cinematic_refine=True,
        limits=VisualLimits(max_images=len(ids) + 2, max_repairs=2),
        on_asset_selected=selected,
    )
    assert [row[0] for row in selected_previews] == ids
    assert selected_previews[0][2] == 1
    assert "/attempt-02/" in selected_previews[-1][1]
    assert len(director.requests) == 1
    assert [r.asset_id for r in provider.calls] == [*ids, target]
    assert result.report["replacement_attempted_asset_ids"] == [target]
    assert result.report["status"] == "ready_with_warnings"
    assert result.report["technical_handoff_ready"] and result.report["publication_blocked"]
    assert result.report["sequence_repairs"][0]["status"] == "deferred_budget_or_mode"
    assert sum(r["response_schema"][0] == "cinematic_sequence" for r in review.requests) == 1
    assert "Original candidate" in json.dumps(review.requests[-2]["messages"][1]["content"])


@pytest.mark.asyncio
async def test_v3_worse_replacement_preserves_original_and_continues(tmp_path):
    c = measured_fixture()
    p = anchor_plan(c)
    ids = [a["asset_id"] for a in c.assets]
    target = ids[0]
    director = ScriptedLanguageModel([scripted_json(cinematic_wire_plan(p))])
    bad = defect_review("Natural single subject with realistic hands in soft light.")
    worse = {**defect_review(), "comparison_verdict": "worse"}
    sequence = response_for(base_cues(c), ids)
    review = ScriptedLanguageModel(
        [
            scripted_json(bad),
            scripted_json(worse),
            *[scripted_json(good_review()) for _ in ids[1:]],
            scripted_json(sequence),
        ]
    )
    provider = ActualReviewFixture()
    store = LocalArtifactStore(tmp_path)
    result = await run_visual_pipeline(
        c,
        store,
        director=director,
        provider=provider,
        review_model=review,
        cinematic_refine=True,
        limits=VisualLimits(max_images=len(ids) + 1, max_repairs=1),
    )
    assert [r.asset_id for r in provider.calls] == [target, *ids]
    selected = result.manifest["assets"][0]
    assert "/attempt-01/" in selected["file"]
    assert selected["status"] == "needs_review"
    assert result.report["status"] == "ready_with_warnings"
    assert result.report["technically_usable_count"] == len(ids)
    assert all(s["asset_file"] for s in result.shot_manifest["shots"] if s["asset_id"])
    # The selected original request/hash still verifies after attempted replacement.
    resume = await prepare_resume(c, store, provider, run_id="123", mode="llm")
    assert resume and len(resume.records) == len(ids)


@pytest.mark.asyncio
async def test_v3_sequence_repair_uses_actual_neighbours_without_new_director(tmp_path):
    c = measured_fixture()
    p = baseline_direction(c)
    ids = [a["asset_id"] for a in c.assets]
    aid = ids[2]
    director = ScriptedLanguageModel([scripted_json(cinematic_wire_plan(p))])
    sequence = response_for(
        base_cues(c),
        ids,
        repairs=[
            {
                "asset_id": aid,
                "reason": "Bridge visual contrast with prior and next",
                "revised_image_prompt": "A coherent contemplative scene with quiet natural light.",
            }
        ],
    )
    review = ScriptedLanguageModel(
        [
            *[scripted_json(good_review()) for _ in ids],
            scripted_json(sequence),
            scripted_json({**good_review(), "comparison_verdict": "improved"}),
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
        limits=VisualLimits(max_images=len(ids) + 1, max_repairs=1),
    )
    assert [r.asset_id for r in provider.calls] == [*ids, aid]
    assert len(director.requests) == 1 and len(review.requests) == len(ids) + 2
    assert result.report["status"] == "ready_for_review"
    content = review.requests[-1]["messages"][1]["content"]
    assert "Original candidate" in json.dumps(content)
    assert sum(x["type"] == "image_url" for x in content) >= 3


@pytest.mark.asyncio
async def test_director_and_critic_prioritize_exact_shot_narration_and_emotion():
    from backend.agents.visual_director import direct_visuals
    from backend.agents.visual_review import review_image

    context = measured_fixture()
    plan = anchor_plan(context)
    first_asset = context.assets[0]
    first_shot = next(s for s in context.shots if s["asset_id"] == first_asset["asset_id"])
    context.payload["optional_audio"]["directions"] = [
        {
            "shot_id": first_shot["shot_id"],
            "span_id": "test-span",
            "intent": "puzzled realization",
            "style": "reflective",
            "reason": "Illustrates a shift in emotional delivery.",
        }
    ]
    director = ScriptedLanguageModel([scripted_json(cinematic_wire_plan(plan))])
    result = await direct_visuals(context, director, mode="llm", canonical_anchors=True)
    assert result.plan is not None
    request = director.requests[0]["messages"]
    assert "Prioritize the exact consuming narration" in request[0]["content"]
    assert "observable puzzled expression" in request[0]["content"]
    constraints = json.loads(request[1]["content"])["asset_constraints"]
    alignment = constraints[0]["narration_alignment"]
    assert alignment[0]["shot_id"] == first_shot["shot_id"]
    assert alignment[0]["narration_text_exact"] == first_shot["narration_text_exact"]
    assert alignment[0]["narration_text_exact"]
    assert (
        alignment[0]["visual_intent"]
        == context.payload["beats"][first_shot["beat_id"]]["visual_intent"]
    )
    assert alignment[0]["m5_performance_intents"][0]["intent"] == "puzzled realization"

    reviewer = ScriptedLanguageModel([scripted_json(good_review())])
    verdict, _ = await review_image(
        context, plan, plan["asset_directions"][0], bitmap(), [], reviewer
    )
    assert verdict["status"] == "critic_pass"
    messages = reviewer.requests[0]["messages"]
    assert "alone is not a rejection criterion" in messages[0]["content"]
    description = json.loads(messages[1]["content"][0]["text"])
    assert description["narration_alignment"] == alignment
