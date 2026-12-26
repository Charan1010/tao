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
)
from backend.agents.visual_context import VisualContext, VisualFailed
from backend.agents.visual_director import baseline_direction
from backend.agents.visual_pipeline import VisualLimits, prepare_resume, run_visual_pipeline
from backend.providers.azure_llm import ScriptedLanguageModel, scripted_json
from backend.storage.local import LocalArtifactStore
from scripts.demo_visual import fixture_context
from tests.test_visual import CountingFixture, bitmap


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
    assert sum(x["type"] == "image_url" for x in llm.requests[0]["messages"][1]["content"]) == len(
        ids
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
    assert r.report["new_images"] == 2  # changed canonical ref + one insert
    assert r.report["cache_hits"] == 5
    assert len(r.shot_manifest["shots"]) == len(c.shots)
    actual = r.shot_manifest["visual_cues"]
    assert len(actual) == len(c.shots) + 1
    assert actual[i]["end_sample"] == actual[i + 1]["start_sample"] == candidate["start_sample"]
    assert actual[i + 1]["end_sample"] == candidate["parent_end_sample"]
    assert all(
        a["end_sample"] == b["start_sample"] for a, b in zip(actual, actual[1:], strict=False)
    )
    assert len(reviewer.requests) == 2
    assert provider.calls[0].references[0].asset_id == plan["asset_directions"][0]["asset_id"]


@pytest.mark.asyncio
async def test_cinematic_requires_prior_and_no_paid_without_approval(tmp_path):
    c = measured_fixture()
    with pytest.raises(VisualFailed, match="prior M6"):
        await run_visual_pipeline(
            c,
            LocalArtifactStore(tmp_path),
            director=None,
            provider=CountingFixture(),
            cinematic_refine=True,
        )
