"""Replay a pinned, previously rendered example, with no provider or renderer calls."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import ZipFile

from backend.core.config import Settings, StudioMode
from backend.core.models import JobMode
from backend.providers.visvarupa_mcp import ToolCallResult
from backend.storage.interface import sha256_hex
from backend.storage.workflow_state import StateConflict
from backend.workflows.boundary import StageBoundary
from backend.workflows.contracts import BlobPointer, EpisodeState, Stage
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.events import source_projection
from backend.workflows.waveform import waveform

PACK = Path(__file__).with_name("recorded_replay_data.zip")
PACK_MANIFEST_SHA = "cc75a5738f9df499fdb6a41ab052b6ac4f051b047ae3c2d9f0134af49c0fdfd6"
QUESTIONS = {
    "gita": "How can we act without attachment to results according to the Bhagavad Gita?",
    "katha": "In Katha Upanishad, what is the difference between the good and the pleasant?",
}


def pack_manifest(archive: ZipFile) -> dict:
    raw = archive.read("manifest.json")
    if sha256_hex(raw) != PACK_MANIFEST_SHA:
        raise ValueError("Recorded replay pack manifest does not match the pinned archive")
    return json.loads(raw)


def read_asset(archive: ZipFile, entry: dict) -> bytes:
    raw = archive.read(entry["file"])
    if sha256_hex(raw) != entry["sha256"] or len(raw) != entry["size"]:
        raise ValueError("Recorded replay artifact hash mismatch")
    return raw


def selected_question(question: str) -> str | None:
    return next((name for name, q in QUESTIONS.items() if q == question), None)


def available_samples() -> dict[str, int]:
    if not PACK.is_file():
        return {}
    with ZipFile(PACK) as archive:
        meta = pack_manifest(archive)
    return {item["question"]: round(item["duration_seconds"]) for item in meta["episodes"].values()}


def available_questions() -> list[str]:
    return list(available_samples())


async def _copy(
    work: StageBoundary, stage: Stage, archive: ZipFile, role: str, entry: dict
) -> BlobPointer:
    raw = await asyncio.to_thread(read_asset, archive, entry)
    ref = await work.coordinator.artifacts.put_bytes(
        work.key("recorded", stage.value, role + Path(entry["file"]).suffix),
        raw,
        content_type=entry["content_type"],
    )
    return BlobPointer(key=ref.key, sha256=ref.sha256, size=ref.size, content_type=ref.content_type)


async def _research_events(work: StageBoundary, archive: ZipFile, artifacts: dict) -> None:
    plan = json.loads(read_asset(archive, artifacts["plan"]))
    await work.event(Stage.M2, "planner_ready", {"questions": plan["research_questions"]})
    transcript = json.loads(read_asset(archive, artifacts["transcript"]))
    index = json.loads(read_asset(archive, artifacts["receipt_index"]))
    rows = {r["receipt_id"]: r for r in index["receipts"]}
    for question in transcript["question_reports"]:
        qid = question["question_id"]
        await work.event(
            Stage.M2,
            "research_question_started",
            {"question_id": qid, "objective": question["objective"]},
        )
        for call in question["tool_calls"]:
            rid = call.get("receipt_id")
            if rid not in rows:
                continue
            row = rows[rid]
            raw = read_asset(archive, artifacts["receipt_" + rid])
            result = json.loads(raw).get("result", {})
            payload = source_projection(
                ToolCallResult(
                    tool_name=row["tool_name"],
                    arguments=row["arguments"],
                    mcp_message_id=row["mcp_message_id"],
                    is_error=row["is_tool_error"],
                    text="",
                    structured=result.get("structuredContent"),
                    raw_response=raw,
                    content_type=row["content_type"],
                    content_sha256=row["content_sha256"],
                    retrieved_at=row["retrieved_at"],
                    latency_ms=row["latency_ms"],
                ),
                rid,
            )
            await work.event(
                Stage.M2, "source_receipt", {**payload, "question_id": qid, "cached": True}
            )
        assessment = question.get("assessment") or {}
        await work.event(
            Stage.M2,
            "research_question_completed",
            {
                "question_id": qid,
                "objective": question["objective"],
                "status": assessment.get("status", "recorded"),
                "support_count": len(assessment.get("supports") or []),
            },
        )


async def run_recorded_replay(
    coordinator: WorkflowCoordinator,
    *,
    episode_id: UUID,
    revision: int,
    run_id: UUID,
    mode: JobMode,
    settings: Settings,
) -> EpisodeState:
    state = (await coordinator.state.read(episode_id)).state
    name = selected_question(state.input.question)
    if (
        settings.studio_mode != StudioMode.DEMO
        or state.input.mode != "demo"
        or state.input.draft_paid_authorized
        or not name
    ):
        raise StateConflict("Recorded replay requires an explicitly selected free sample")
    if mode == JobMode.PRODUCE and (not state.approval or state.approval.authorize_paid_calls):
        raise StateConflict("Recorded production requires unpaid script approval")
    with ZipFile(PACK) as archive:
        manifest = pack_manifest(archive)
        example = manifest["episodes"][name]
        if example["question"] != state.input.question:
            raise ValueError("Replay input does not match recorded question")
        stages = example["stages"]
        claim = uuid4()
        await coordinator.claim(episode_id, revision, run_id, mode, claim)
        work = StageBoundary(coordinator, episode_id, revision, run_id, claim)
        try:
            if mode == JobMode.DRAFT:
                await work.start(Stage.M0)
                await work.publish(
                    Stage.M0,
                    {
                        "input": await work.json_pointer(
                            work.key("input.json"),
                            {
                                "input": state.input.model_dump(mode="json"),
                                "source_mode": "recorded_replay",
                                "source_episode_id": example["source_episode_id"],
                                "source_runs": manifest["runs"],
                            },
                        )
                    },
                )
                await work.start(Stage.M1)
                await work.publish(
                    Stage.M1,
                    {
                        "catalog": await _copy(
                            work, Stage.M1, archive, "catalog", stages["M2"]["catalog"]
                        ),
                        "compatibility": await work.json_pointer(
                            work.key("recorded", "M1", "compatibility.json"),
                            {"mode": "recorded_replay", "source_runs": manifest["runs"]},
                        ),
                    },
                )
                selected = (Stage.M2, Stage.M3)
            else:
                approved = await coordinator.read_manifest(state, Stage.M3, verify_outputs=True)
                if (
                    state.approval.script != approved.outputs["script"]
                    or state.approval.script.sha256 != stages["M3"]["script"]["sha256"]
                ):
                    raise StateConflict("Approved script does not match recorded production")
                selected = (Stage.M4, Stage.M5, Stage.M6, Stage.M7)
            for stage in selected:
                await work.start(stage)
                entries = stages[stage.value]
                if stage == Stage.M2:
                    await _research_events(work, archive, entries)
                asset_status = {}
                if stage == Stage.M6:
                    asset_doc = json.loads(read_asset(archive, entries["asset_manifest"]))
                    asset_status = {
                        a["asset_id"]: a.get("status", "selected") for a in asset_doc["assets"]
                    }
                outputs = {}
                for role, entry in entries.items():
                    outputs[role] = await _copy(work, stage, archive, role, entry)
                    if stage == Stage.M6 and role.startswith("asset_") and role != "asset_manifest":
                        await work.event(
                            stage,
                            "image_candidate",
                            {
                                "asset_id": role.removeprefix("asset_"),
                                "synthetic": False,
                                "cached": True,
                            },
                        )
                        await work.event(
                            stage,
                            "visual_review",
                            {
                                "asset_id": role.removeprefix("asset_"),
                                "status": asset_status.get(role.removeprefix("asset_"), "selected"),
                                "phase": "completed",
                                "cached": True,
                            },
                        )
                if stage == Stage.M5:
                    audio = await work.load_bytes(outputs["narration_master"])
                    wave = await asyncio.to_thread(waveform, audio)
                    outputs["waveform"] = await work.json_pointer(
                        work.key("recorded", "M5", "waveform.json"),
                        {**wave, "source_sha256": outputs["narration_master"].sha256},
                    )
                    await work.event(
                        stage,
                        "speech_generated",
                        {"voice": "Andrew + Madhur (recorded)", "synthetic": False, "cached": True},
                    )
                warnings = ["Original recorded review output; no new inference"]
                if stage == Stage.M2 and not example["research_sufficient"]:
                    warnings.append("research_coverage_partial")
                if stage == Stage.M7:
                    warnings.append("Original private review reel; publication remains blocked")
                state = await work.publish(stage, outputs, warnings=warnings)
            return state
        except Exception:
            try:
                await coordinator.fail(
                    episode_id, revision, run_id, claim, safe_error="recorded_replay_failed"
                )
            except StateConflict:
                pass
            raise
