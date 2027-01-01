"""M8 packaging input binding, not publication permission."""

from __future__ import annotations

from backend.agents.instagram_metadata import Metadata, Model, generate_metadata
from backend.core.models import EpisodeStatus
from backend.providers.azure_llm import ScriptedLanguageModel
from backend.storage.interface import sha256_hex
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import EpisodeState, Stage
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.daily_approval import _review_inputs, verify_machine_proof


async def package_daily_demo(
    coordinator: WorkflowCoordinator, episode: EpisodeState, model: Model
) -> Metadata:
    """Use only receipt-reconstructed M2 evidence, exact approved M3 and verified M7.

    The caller must inject a marked offline model. A separate semantic review and
    publish authorization is required for any future live output.
    """
    if (
        not coordinator.autonomous_demo_enabled
        or episode.input.mode != "demo"
        or episode.autonomous_demo is None
        or episode.status != EpisodeStatus.COMPLETE
        or episode.approval is None
        or episode.approval.source != "machine_offline"
        or episode.approval.review_proof is None
        or (
            type(model) is not ScriptedLanguageModel
            and getattr(model, "offline_only", False) is not True
        )
    ):
        raise StateConflict(
            "M8 packaging is available for a completed offline machine-approved episode only"
        )
    current = await coordinator.read_owned(episode.episode_id, episode.owner)
    if current != episode:
        raise StateConflict("M8 packaging episode state changed")
    await verify_machine_proof(coordinator, episode, episode.approval.review_proof)
    request, _ = await _review_inputs(coordinator, episode)
    if request.script_sha256 != episode.approval.script.sha256:
        raise StateConflict("M8 approved script digest mismatch")
    script = await coordinator.artifacts.get_bytes(episode.approval.script.key)
    manifest = await coordinator.read_manifest(episode, Stage.M7, verify_outputs=True)
    # Prefer the actual music-mixed final deliverable when one exists.
    video = manifest.outputs.get("music_video") or manifest.outputs["video"]
    if sha256_hex(await coordinator.artifacts.get_bytes(video.key)) != video.sha256:
        raise StateConflict("M8 final video digest mismatch")
    return await generate_metadata(
        model,
        topic=episode.input.question,
        approved_script=script,
        approved_script_sha256=episode.approval.script.sha256,
        verified_evidence=request.context["evidence_candidates"],
        video_sha256=video.sha256,
    )
