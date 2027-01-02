"""Construct only pinned, reservation-wrapped Azure runtimes for a private daily job."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date

from pydantic import BaseModel

from backend.core.config import LlmProvider, Settings, StudioMode
from backend.providers.azure_image import normalize_flux_url
from backend.providers.azure_llm import AzureOpenAIChat, strict_json_schema
from backend.providers.llm_factory import build_language_model
from backend.storage.daily_budget_owner_azure import AzureOwnerDailyBudget
from backend.storage.daily_execution_azure import AzureExecutionStore
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import EpisodeInput, EpisodeState
from backend.workflows.coordinator import WorkflowCoordinator
from backend.workflows.daily_approval import JudgeAssessment, JudgeRequest
from backend.workflows.daily_live_policy import LiveExecutionAuthority
from backend.workflows.daily_llm import JUDGE_SYSTEM, TOPIC_SYSTEM, TopicProposals
from backend.workflows.daily_orchestration import DailyExecution, Phase
from backend.workflows.daily_provider_guard import (
    GuardedDailyImage,
    GuardedDailyModel,
    GuardedDailyRender,
    GuardedDailySpeech,
    LiveCallContext,
    LiveProviderPolicy,
    ProviderScope,
    ReservationGuard,
)
from backend.workflows.draft import DraftRuntime, run_draft
from backend.workflows.produce import ProductionRuntime, run_produce
from backend.workflows.produce_audio import ProduceAudioRuntime
from backend.workflows.produce_video import VideoRuntime
from backend.workflows.produce_visual import VisualRuntime


class LiveDailyRuntime:
    live_authorized = True
    offline_only = False
    version = "daily-independent-review-v1"

    def __init__(
        self,
        *,
        settings: Settings,
        authority: LiveExecutionAuthority,
        provider_policy: LiveProviderPolicy,
        budget: AzureOwnerDailyBudget,
        store: AzureExecutionStore,
        coordinator: WorkflowCoordinator,
        day: date,
    ):
        self.settings, self.authority, self.providers = settings, authority, provider_policy
        self.budget, self.store, self.c, self.day = budget, store, coordinator, day
        self.policy = authority.policy
        self.guards = {}
        if (
            settings.studio_public_demo_only
            or settings.studio_mode != StudioMode.LIVE
            or settings.llm_provider != LlmProvider.AZURE
            or settings.studio_owner_tenant_id != self.policy.owner.tenant_id
            or settings.studio_owner_object_id != self.policy.owner.object_id
            or self.policy.provider_policy_sha256 != provider_policy.sha256
            or not provider_policy.judge_openai_deployment
            or provider_policy.judge_text_price is None
            or not settings.azure_openai_base_url
            or LiveProviderPolicy.azure_model_endpoint(settings.azure_openai_base_url)
            != provider_policy.azure_openai_base_url
            or settings.azure_openai_deployment != provider_policy.azure_openai_deployment
            or not settings.azure_flux_url
            or normalize_flux_url(settings.azure_flux_url) != provider_policy.azure_flux_url
            or settings.azure_flux_deployment != provider_policy.azure_flux_deployment
            or settings.azure_speech_region != provider_policy.azure_speech_region
            or settings.visvarupa_mcp_url != provider_policy.visvarupa_mcp_url
            or settings.mcp_timeout_seconds != provider_policy.mcp_timeout_seconds
            or settings.mcp_max_retries != provider_policy.mcp_max_retries
            or settings.max_research_rounds != provider_policy.max_research_rounds
            or settings.max_research_calls != provider_policy.max_research_calls
            or not settings.azure_openai_api_key
            or not settings.azure_flux_api_key
            or not settings.azure_speech_key
            or coordinator.live_authority is not authority
            or not store.supports_live
            or not budget.live
        ):
            raise StateConflict("Pinned live runtime configuration and owner policy differ")

    async def _context(self, attempt: int, phase: Phase, episode_id=None) -> LiveCallContext:
        row = (await self.store.read(self.policy.budget.policy_id, self.day)).state
        if (
            row.policy.authorize_live is not True
            or row.policy.owner != self.policy.owner
            or row.policy.live_policy_sha256 != self.policy.sha256
            or row.attempt != attempt
            or row.phase != phase
        ):
            raise StateConflict("Live provider execution state is not reserved for this phase")
        binding = self.policy.binding(self.day, attempt)
        if episode_id is None:
            if phase != Phase.SEED_PENDING or row.episode_ids:
                raise StateConflict("Unbound provider call is only allowed for reserved seed")
            inputs = EpisodeInput(
                question="Generate a grounded philosophical question",
                target_seconds=self.policy.target_seconds,
                max_images=self.policy.max_images,
                preview_scale=self.policy.preview_scale,
                visual_style=self.policy.visual_style,
                mode="live",
                draft_paid_authorized=True,
            )
        else:
            if row.episode_id != episode_id:
                raise StateConflict("Provider episode differs from daily reservation")
            episode = await self.c.read_owned(episode_id, self.policy.owner)
            if episode.autonomous_live != binding:
                raise StateConflict("Provider episode binding differs")
            inputs = episode.input
        return LiveCallContext(owner=self.policy.owner, inputs=inputs, binding=binding)

    def _guard(self, stream: str, attempt: int, phase: Phase, episode_id=None):
        key = (stream, attempt)
        if key not in self.guards:

            async def resolve():
                return await self._context(attempt, phase, episode_id)

            self.guards[key] = ReservationGuard(
                ledger=self.budget,
                policy=self.policy.budget,
                configured_owner=self.policy.owner,
                scope=ProviderScope(
                    policy_id=self.policy.budget.policy_id,
                    owner=self.policy.owner,
                    local_day=self.day,
                    attempt=attempt,
                    stream=stream,
                ),
                limits=self.providers.limits,
                enabled=True,
                live_authority=self.authority,
                live_policy=self.providers,
                resolve_live_context=resolve,
            )
        return self.guards[key]

    def _model(self, stream, attempt, phase, episode_id=None, settings=None):
        if stream in {"script-judge", "metadata-judge", "visual-judge"}:
            assert self.providers.judge_openai_deployment and self.providers.judge_text_price
            assert self.settings.azure_openai_api_key
            inner = AzureOpenAIChat(
                base_url=self.providers.azure_openai_base_url,
                deployment=self.providers.judge_openai_deployment,
                api_key=self.settings.azure_openai_api_key.get_secret_value(),
                max_rate_limit_retries=0,
                default_max_output_tokens=self.providers.limits.max_output_tokens,
            )
            price = self.providers.judge_text_price
        else:
            inner = build_language_model(
                settings or self.settings,
                provider=LlmProvider.AZURE,
                authorize_paid=True,
                scheduled_no_retry=True,
            )
            price = self.providers.text_price
        return GuardedDailyModel(inner, self._guard(stream, attempt, phase, episode_id), price)

    async def _json(
        self,
        model: GuardedDailyModel,
        system: str,
        payload: dict,
        output: type[BaseModel],
        name: str,
    ):
        try:
            result = await model.complete(
                [
                    {"role": "system", "content": system},
                    {
                        "role": "user",
                        "content": json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    },
                ],
                response_schema=(name, strict_json_schema(output)),
                max_output_tokens=min(4000, self.providers.limits.max_output_tokens),
            )
            if not result.content or result.tool_calls or result.finish_reason != "stop":
                raise StateConflict("Scheduled model did not return complete structured data")
            return output.model_validate_json(result.content)
        finally:
            await model.aclose()

    async def seed(self, day: date, history: Sequence[DailyExecution]):
        if day != self.day:
            raise StateConflict("Seed day mismatch")
        recent = [row.topic for row in history if row.topic]
        proposals = await self._json(
            self._model("seed", 1, Phase.SEED_PENDING),
            TOPIC_SYSTEM,
            {"history": [topic.model_dump(mode="json") for topic in recent]},
            TopicProposals,
            "daily_topic_proposals",
        )
        fingerprints = {topic.fingerprint for topic in recent}
        candidates = [
            topic
            for topic in proposals.candidates
            if topic.fingerprint not in fingerprints
            and topic.corpus_hint in {"gita", "katha", "yoga", "vedas"}
        ]
        if not candidates:
            raise StateConflict("No distinct supported daily topic")
        themes = {topic.theme for topic in recent[-2:]}
        corpora = {topic.corpus_hint for topic in recent[-1:]}
        return min(
            candidates,
            key=lambda topic: (
                topic.theme in themes,
                topic.corpus_hint in corpora,
                topic.fingerprint,
            ),
        )

    async def assess(self, request: JudgeRequest) -> JudgeAssessment:
        row = (await self.store.read(self.policy.budget.policy_id, self.day)).state
        return await self._json(
            self._model("script-judge", row.attempt, Phase.REVIEW_PENDING, row.episode_id),
            JUDGE_SYSTEM,
            request.model_dump(mode="json"),
            JudgeAssessment,
            "daily_independent_review",
        )

    async def retry_safe(self) -> bool:
        return await self.budget.retry_safe(self.policy.budget.policy_id)

    async def draft(self, state: EpisodeState) -> None:
        binding = state.autonomous_live
        if binding is None:
            raise StateConflict("Live draft missing scheduled binding")
        base = DraftRuntime.live(self.settings)
        runtime = DraftRuntime(
            StudioMode.LIVE,
            base.mcp,
            lambda: self._model("research", binding.attempt, Phase.DRAFT_PENDING, state.episode_id),
            lambda _: self._model("script", binding.attempt, Phase.DRAFT_PENDING, state.episode_id),
            base.entity_catalog,
        )
        await run_draft(
            self.c,
            episode_id=state.episode_id,
            revision=state.revision,
            run_id=state.active_run_id,
            settings=self.settings,
            runtime=runtime,
        )

    async def produce(self, state: EpisodeState) -> None:
        binding = state.autonomous_live
        if binding is None:
            raise StateConflict("Live produce missing scheduled binding")
        attempt, phase, episode_id = binding.attempt, Phase.PRODUCE_PENDING, state.episode_id
        audio = ProduceAudioRuntime.live(self.settings)
        visual = VisualRuntime.live(self.settings)
        video = VideoRuntime.live(self.settings)

        def model(role):
            return self._model(role, attempt, phase, episode_id)

        def speech(voice):
            # A shared sequence covers all synthesis calls, including recitations.
            return GuardedDailySpeech(
                audio.speech(voice), self._guard("speech", attempt, phase, episode_id)
            )

        runtime = ProductionRuntime(
            StudioMode.LIVE,
            ProduceAudioRuntime(
                StudioMode.LIVE,
                lambda _: model("storyboard"),
                lambda: model("voice-direction"),
                speech,
            ),
            VisualRuntime(
                StudioMode.LIVE,
                lambda _: model("visual-direction"),
                lambda _: model("visual-judge"),
                lambda: GuardedDailyImage(
                    visual.image_provider(), self._guard("image", attempt, phase, episode_id)
                ),
            ),
            VideoRuntime(
                StudioMode.LIVE,
                lambda: model("cinematographer"),
                GuardedDailyRender(video.render, self._guard("render", attempt, phase, episode_id)),
                video.concurrency,
            ),
        )
        await run_produce(
            self.c,
            episode_id=episode_id,
            revision=state.revision,
            run_id=state.active_run_id,
            settings=self.settings,
            runtime=runtime,
        )
