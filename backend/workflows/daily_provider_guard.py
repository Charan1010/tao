"""Scheduled provider reservation guards for a single Tao attempt.

Offline by default. Live mode requires a pinned provider policy digest, a dedicated owner
ledger, exact trusted provider classes, and the independent durable LiveExecutionAuthority
before and after reservation. Price ceilings and deployment context limits are operator
configuration; no actual deployment price or usage is inferred from fixtures.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field, field_validator, model_validator

from backend.providers.azure_image import (
    AzureFluxImageProvider,
    FixtureImageProvider,
    ImageProvider,
    ImageRequest,
    ImageResult,
    normalize_flux_url,
)
from backend.providers.azure_llm import (
    AzureOpenAIChat,
    BudgetedLanguageModel,
    LanguageModel,
    LlmResponse,
    Message,
    ScriptedLanguageModel,
)
from backend.providers.azure_speech import (
    AzureSpeechSynthesizer,
    FakeSpeechSynthesizer,
    ShotSynthesisPlan,
    SpeechSynthesisOutput,
    SpeechSynthesizer,
)
from backend.storage.daily_budget_owner_azure import AzureOwnerDailyBudget
from backend.storage.interface import json_bytes, sha256_hex
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import AutonomousLiveBinding, EpisodeInput, OwnerIdentity
from backend.workflows.daily import FrozenModel, local_day
from backend.workflows.daily_budget import BudgetPolicy, ChargeReservation
from backend.workflows.daily_live_policy import LiveExecutionAuthority
from backend.workflows.daily_llm import SpendLedger, TextPrice

Action = Literal["llm", "image", "speech", "render"]
JUDGE_STREAMS = frozenset({"script-judge", "metadata-judge", "visual-judge"})


class ProviderScope(FrozenModel):
    policy_id: str
    owner: OwnerIdentity
    local_day: date
    attempt: int = Field(ge=1, le=2)
    # Stage/role string is assigned by the driver, not a generated prompt.
    stream: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")


class ProviderLimits(FrozenModel):
    version: str = Field(min_length=1, max_length=100)
    max_calls: int = Field(ge=1, le=250)
    max_input_tokens: int = Field(ge=1024, le=2_000_000)
    max_output_tokens: int = Field(ge=128, le=24_000)
    # Multimodal envelope bounds; live calls reserve the full approved context window.
    max_image_parts: int = Field(default=0, ge=0, le=60)
    max_image_payload_bytes: int = Field(default=0, ge=0, le=60_000_000)
    image_ceiling_microusd: int = Field(gt=0, le=1_000_000_000)
    max_shots: int = Field(ge=1, le=60)
    max_ssml_bytes: int = Field(ge=1024, le=1_000_000)
    # Conservative per-request upper bound for English synthesis and Sanskrit recitation,
    # including any pricing minimums. Never inferred from aggregated output character_count.
    speech_request_ceiling_microusd: int = Field(gt=0, le=1_000_000_000)
    max_render_seconds: int = Field(ge=1, le=3600)
    render_ceiling_microusd: int = Field(gt=0, le=1_000_000_000)


class LiveProviderPolicy(FrozenModel):
    """Exact owner-pinned deployments, conservative ceilings and request envelopes."""

    limits: ProviderLimits
    text_price: TextPrice
    azure_openai_base_url: str = Field(min_length=1, max_length=2000)
    azure_openai_deployment: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
    judge_openai_deployment: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$"
    )
    judge_text_price: TextPrice | None = None
    azure_flux_url: str = Field(min_length=1, max_length=2000)
    azure_flux_deployment: str = Field(min_length=1, max_length=100)
    azure_speech_region: str = Field(pattern=r"^[a-z0-9]{1,64}$")
    speech_voices: tuple[str, ...] = Field(min_length=1, max_length=5)
    max_image_pixels: int = Field(gt=0, le=4_000_000)
    max_image_reference_bytes: int = Field(ge=0, le=60_000_000)
    visvarupa_mcp_url: Literal["https://visvarupa.pages.dev/api/mcp"] = (
        "https://visvarupa.pages.dev/api/mcp"
    )
    mcp_timeout_seconds: float = Field(default=30, gt=0, le=120)
    mcp_max_retries: int = Field(default=3, ge=0, le=6)
    max_research_rounds: int = Field(default=30, ge=1, le=80)
    max_research_calls: int = Field(default=30, ge=1, le=120)

    @model_validator(mode="after")
    def independent_judge(self) -> LiveProviderPolicy:
        if (self.judge_openai_deployment is None) != (self.judge_text_price is None):
            raise ValueError("Judge deployment and price must be pinned together")
        if (
            self.judge_openai_deployment is not None
            and self.judge_openai_deployment.casefold() == self.azure_openai_deployment.casefold()
        ):
            raise ValueError("Independent judge deployment must differ from writer deployment")
        return self

    @field_validator("azure_openai_base_url")
    @classmethod
    def azure_model_endpoint(cls, value: str) -> str:
        parsed = urlsplit(value.strip())
        host = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.port not in (None, 443)
            or not host.endswith(
                (
                    ".openai.azure.com",
                    ".services.ai.azure.com",
                    ".cognitiveservices.azure.com",
                    ".api.cognitive.microsoft.com",
                )
            )
            or parsed.path.rstrip("/") not in ("/openai/v1", "/openai/v1/responses")
        ):
            raise ValueError("Scheduled model endpoint must be an approved Azure v1 HTTPS host")
        return urlunsplit(("https", host, "/openai/v1/", "", ""))

    @field_validator("azure_flux_url")
    @classmethod
    def azure_flux_endpoint(cls, value: str) -> str:
        try:
            return normalize_flux_url(value)
        except RuntimeError as exc:
            raise ValueError(
                "Scheduled FLUX endpoint must be an approved Azure HTTPS host"
            ) from exc

    @property
    def sha256(self) -> str:
        return sha256_hex(json_bytes(self.model_dump(mode="json")))


class LiveCallContext(FrozenModel):
    """Current owner/input and durable binding resolved by private runtime, not public body."""

    owner: OwnerIdentity
    inputs: EpisodeInput
    binding: AutonomousLiveBinding


def _offline(obj: object) -> bool:
    if isinstance(
        obj,
        (AzureOpenAIChat, BudgetedLanguageModel, AzureFluxImageProvider, AzureSpeechSynthesizer),
    ):
        return False
    return (
        type(obj) in (ScriptedLanguageModel, FixtureImageProvider, FakeSpeechSynthesizer)
        or getattr(obj, "offline_only", False) is True
    )


class ReservationGuard:
    def __init__(
        self,
        *,
        ledger: SpendLedger,
        policy: BudgetPolicy,
        scope: ProviderScope,
        configured_owner: OwnerIdentity,
        limits: ProviderLimits,
        enabled: bool = False,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        live_authority: LiveExecutionAuthority | None = None,
        live_policy: LiveProviderPolicy | None = None,
        resolve_live_context: Callable[[], Awaitable[LiveCallContext]] | None = None,
    ) -> None:
        self.ledger, self.policy, self.scope = ledger, policy, scope
        self._owner_key = configured_owner.key
        self.limits, self.enabled, self.clock = limits, enabled, clock
        self.live = live_authority is not None
        self._live_authority = live_authority
        self._live_policy = live_policy
        self._resolve = resolve_live_context
        if self.live:
            if (
                type(live_authority) is not LiveExecutionAuthority
                or live_policy is None
                or resolve_live_context is None
                or type(ledger) is not AzureOwnerDailyBudget
                or not ledger.live
                or ledger.live_policy_sha256 != live_authority.policy.sha256
                or live_policy.limits != limits
                or live_authority.policy.provider_policy_sha256 != live_policy.sha256
                or live_authority.policy.budget != policy
                or live_authority.policy.owner.key != self._owner_key
                or live_policy.text_price.version != policy.version
                or (
                    scope.stream in JUDGE_STREAMS
                    and (
                        not live_policy.judge_openai_deployment
                        or live_policy.judge_text_price is None
                        or live_policy.judge_text_price.version != policy.version
                    )
                )
            ):
                raise StateConflict("Live provider policy, authority or ledger not pinned")
        elif (
            live_policy is not None
            or resolve_live_context is not None
            or getattr(ledger, "live", False)
        ):
            raise StateConflict("Offline guard cannot use live provider configuration")
        self._sequence = 0
        self._uncertain = False

    def check(self, delegate: object) -> None:
        if not self.enabled:
            raise StateConflict("Scheduled provider guard disabled")
        if self.live:
            self._check_live_delegate(delegate)
        elif not _offline(delegate):
            raise StateConflict("Scheduled provider guard permits explicit offline rehearsal only")
        if (
            self.scope.owner.key != self._owner_key
            or self.scope.policy_id != self.policy.policy_id
            or self.limits.version != self.policy.version
            or local_day(self.clock()) != self.scope.local_day
        ):
            raise StateConflict("Scheduled provider context differs from pinned owner/day/policy")
        if self._uncertain:
            raise StateConflict("Scheduled provider stream locked by uncertain outcome")
        if self._sequence >= self.limits.max_calls:
            raise StateConflict("Scheduled provider call-count ceiling reached")

    def expected_text_price(self) -> TextPrice:
        if not self.live or self._live_policy is None:
            raise StateConflict("No pinned live text price")
        if self.scope.stream in JUDGE_STREAMS:
            if self._live_policy.judge_text_price is None:
                raise StateConflict("Independent judge price not pinned")
            return self._live_policy.judge_text_price
        return self._live_policy.text_price

    def _check_live_delegate(self, delegate: object) -> None:
        assert self._live_policy is not None
        policy = self._live_policy
        raw = delegate._inner if type(delegate) is BudgetedLanguageModel else delegate
        if type(raw) is AzureOpenAIChat:
            if (
                raw.provider != "azure"
                or raw.model
                != (
                    policy.judge_openai_deployment
                    if self.scope.stream in JUDGE_STREAMS
                    else policy.azure_openai_deployment
                )
                or not raw._owns_client
                or raw._max_rate_limit_retries != 0
                or raw._client.max_retries != 0
                or raw._client._client.follow_redirects is not False
                or str(raw._client.base_url) != policy.azure_openai_base_url
            ):
                raise StateConflict(
                    "Scheduled Azure model endpoint/deployment/retry policy mismatch"
                )
        elif type(raw) is AzureFluxImageProvider:
            if (
                raw.url != normalize_flux_url(policy.azure_flux_url)
                or raw.model != policy.azure_flux_deployment
                or raw._client is not None
            ):
                raise StateConflict("Scheduled FLUX deployment/transport mismatch")
        elif type(raw) is AzureSpeechSynthesizer:
            if raw._region != policy.azure_speech_region or raw._voice not in policy.speech_voices:
                raise StateConflict("Scheduled speech region/voice mismatch")
        else:
            # Lazy import avoids a cycle with the runtime factory.
            from backend.workflows.instagram_derivative import make_instagram_derivative
            from backend.workflows.produce_video import render_remotion

            if raw not in (render_remotion, make_instagram_derivative):
                raise StateConflict("Scheduled live provider class is not trusted")

    async def _verify_live(self) -> None:
        if not self.live:
            return
        assert self._live_authority is not None and self._resolve is not None
        assert self._live_policy is not None
        context = LiveCallContext.model_validate((await self._resolve()).model_dump())
        expected = self._live_authority.policy.binding(self.scope.local_day, self.scope.attempt)
        if (
            context.owner.key != self._owner_key
            or context.binding != expected
            or self._live_authority.policy.provider_policy_sha256 != self._live_policy.sha256
        ):
            raise StateConflict(
                "Scheduled live call context differs from immutable provider policy"
            )
        await self._live_authority.verify(context.owner, context.inputs, context.binding)

    async def reserve(self, delegate: object, action: Action, ceiling: int) -> ChargeReservation:
        self.check(delegate)
        if self.live:
            raw = delegate._inner if type(delegate) is BudgetedLanguageModel else delegate
            if (
                (action == "llm" and type(raw) is not AzureOpenAIChat)
                or (action == "image" and type(raw) is not AzureFluxImageProvider)
                or (action == "speech" and type(raw) is not AzureSpeechSynthesizer)
                or (action == "render" and not callable(raw))
            ):
                raise StateConflict("Scheduled provider action and delegate class differ")
        await self._verify_live()
        self.check(delegate)
        # No await before increment; concurrent invocations in one worker cannot reuse an ID.
        # Restart from sequence 1 deliberately fails closed at the first previously reserved ID.
        self._sequence += 1
        call = ChargeReservation(
            policy_id=self.policy.policy_id,
            local_day=self.scope.local_day,
            call_id=(
                f"{self.scope.local_day.isoformat()}.a{self.scope.attempt}."
                f"{self.scope.stream}.{self._sequence:04d}"
            ),
            action=action,
            reserved_microusd=ceiling,
        )
        if not await self.ledger.reserve(self.policy, call):
            raise StateConflict("Scheduled provider call already reserved; replay blocked")
        try:
            # Reserve may be slow enough to cross midnight. Retain exposure, do not call.
            if local_day(self.clock()) != self.scope.local_day:
                raise StateConflict("Scheduled provider day expired during reservation")
            await self._verify_live()
            # Check concrete delegate again after asynchronous verification.
            if self.live:
                self._check_live_delegate(delegate)
        except Exception:
            await self.unknown(call)
            raise
        return call

    async def unknown(self, call: ChargeReservation, *, lock_stream: bool = True) -> None:
        if lock_stream:
            self._uncertain = True
        # If the ledger update fails or this task is cancelled, the persisted reservation
        # remains fully exposed. Never retry or release a possibly billed request here.
        if not lock_stream:
            confirm = getattr(self.ledger, "confirm_ceiling", None)
            if confirm is not None:
                await confirm(call.policy_id, call.call_id)
                return
        await self.ledger.mark_unknown(call.policy_id, call.call_id)


class GuardedDailyModel:
    @property
    def offline_only(self) -> bool:
        return not self._guard.live

    def __init__(self, inner: LanguageModel, guard: ReservationGuard, price: TextPrice) -> None:
        self._inner, self._guard, self._price = inner, guard, price
        if price.version != guard.policy.version or (
            guard.live and price != guard.expected_text_price()
        ):
            raise StateConflict("Scheduled LLM price version differs from budget policy")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def aclose(self) -> None:
        close = getattr(self._inner, "aclose", None)
        if close is not None:
            await close()

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
        response_schema: tuple[str, dict[str, Any]] | None = None,
        max_output_tokens: int | None = None,
    ) -> LlmResponse:
        guard = self._guard
        guard.check(self._inner)
        limit = guard.limits
        requested = limit.max_output_tokens if max_output_tokens is None else max_output_tokens
        if type(requested) is not int or not 1 <= requested <= limit.max_output_tokens:
            raise StateConflict("Scheduled model output allowance exceeded")
        # Bound the actual embedded image envelope. Live calls reserve the full
        # deployment context upper ceiling; fixture calls retain it without claiming a meter.
        sanitized_messages = []
        images = image_bytes = 0
        for message in messages:
            content = message.get("content")
            if isinstance(content, (str, type(None))):
                sanitized_messages.append(message)
                continue
            if not limit.max_image_parts or not isinstance(content, list):
                raise StateConflict("Scheduled multimodal token ceiling is not verified")
            parts = []
            for part in content:
                if not isinstance(part, dict):
                    raise StateConflict("Invalid scheduled content part")
                if part.get("type") == "text" and isinstance(part.get("text"), str):
                    parts.append(part)
                elif part.get("type") == "image_url":
                    image = part.get("image_url")
                    url = image.get("url") if isinstance(image, dict) else None
                    if not isinstance(url, str) or not url.startswith(
                        ("data:image/jpeg;base64,", "data:image/png;base64,")
                    ):
                        raise StateConflict("Only embedded bounded image payloads are allowed")
                    images += 1
                    image_bytes += len(url.encode("utf-8"))
                    if (
                        images > limit.max_image_parts
                        or image_bytes > limit.max_image_payload_bytes
                    ):
                        raise StateConflict("Scheduled image envelope exceeds bound")
                    parts.append({"type": "image_url", "image_url": {"url": "fixture"}})
                else:
                    raise StateConflict("Unsupported scheduled content part")
            sanitized_messages.append({**message, "content": parts})
        try:
            serialized = json.dumps(
                {
                    "messages": sanitized_messages,
                    "tools": list(tools or []),
                    "schema": response_schema,
                },
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise StateConflict("Scheduled model input not serializable") from exc
        # Conservative text byte count plus framing allowance, *not* calibrated live tokenization.
        if len(serialized) + 1024 > limit.max_input_tokens:
            raise StateConflict("Scheduled model input allowance exceeded")
        ceiling = max(1, self._price.cost(limit.max_input_tokens, requested))
        call = await guard.reserve(self._inner, "llm", ceiling)
        try:
            result = await self._inner.complete(
                messages,
                tools=tools,
                response_schema=response_schema,
                max_output_tokens=requested,
            )
        except (Exception, asyncio.CancelledError):
            await guard.unknown(call)
            raise StateConflict("Scheduled LLM outcome uncertain; reservation retained") from None
        if not isinstance(result, LlmResponse):
            await guard.unknown(call)
            raise StateConflict("Scheduled model response type invalid; reservation retained")
        usage = result.usage
        if not guard.live and (type(self._inner) is ScriptedLanguageModel or images):
            # Known fixtures deliberately return no provider meter; conservative simulated
            # exposure is retained and actual usage is never fabricated.
            await guard.unknown(call, lock_stream=False)
            return result
        if (
            type(usage.calls) is not int
            or usage.calls != 1
            or type(usage.input_tokens) is not int
            or type(usage.output_tokens) is not int
            or usage.input_tokens <= 0
            or usage.output_tokens < 0
            or ((result.content or result.tool_calls) and usage.output_tokens == 0)
        ):
            await guard.unknown(call)
            raise StateConflict("Scheduled model usage unavailable; reservation retained")
        actual = self._price.cost(usage.input_tokens, usage.output_tokens)
        if (
            usage.input_tokens > limit.max_input_tokens
            or usage.output_tokens > requested
            or actual > ceiling
        ):
            guard._uncertain = True
            if guard.live:
                await guard.ledger.settle_overrun(call.policy_id, call.call_id, actual)
            else:
                await guard.ledger.settle(call.policy_id, call.call_id, actual)
            raise StateConflict("Scheduled LLM exceeded token/cost bounds")
        await guard.ledger.settle(call.policy_id, call.call_id, actual)
        return result


class GuardedDailyImage:
    @property
    def offline_only(self) -> bool:
        return not self._guard.live

    def __init__(self, inner: ImageProvider, guard: ReservationGuard) -> None:
        self._inner, self._guard = inner, guard
        self.provider, self.model = inner.provider, inner.model

    async def generate(self, request: ImageRequest) -> ImageResult:
        guard = self._guard
        if guard.live:
            approved = guard._live_policy
            assert approved is not None
            if (
                request.width * request.height > approved.max_image_pixels
                or sum(len(ref.data) for ref in request.references)
                > approved.max_image_reference_bytes
            ):
                raise StateConflict("Scheduled FLUX request exceeds approved image envelope")
        call = await guard.reserve(self._inner, "image", guard.limits.image_ceiling_microusd)
        try:
            result = await self._inner.generate(request)
        except (Exception, asyncio.CancelledError):
            await guard.unknown(call)
            raise StateConflict("Scheduled image outcome uncertain; reservation retained") from None
        # ImageResult.usage does not establish an invoice amount across deployments.
        await guard.unknown(call, lock_stream=False)
        return result


class GuardedDailySpeech:
    @property
    def offline_only(self) -> bool:
        return not self._guard.live

    def __init__(self, inner: SpeechSynthesizer, guard: ReservationGuard) -> None:
        self._inner, self._guard = inner, guard

    async def synthesize(
        self,
        *,
        ssml: str,
        shot_plans: list[ShotSynthesisPlan],
        output_wav_path: Path | None = None,
    ) -> SpeechSynthesisOutput:
        guard = self._guard
        guard.check(self._inner)
        if not 1 <= len(shot_plans) <= guard.limits.max_shots:
            raise StateConflict("Scheduled synthesis shot count exceeds bound")
        if len(ssml.encode("utf-8")) > guard.limits.max_ssml_bytes:
            raise StateConflict("Scheduled synthesis SSML exceeds bound")
        # Offline aggregate adapters can split each shot into three requests. Live
        # accepts only exact AzureSpeechSynthesizer, one SDK request per invocation.
        # Omni calls that guarded delegate independently for each fragment/recitation.
        ceiling = (
            guard.limits.speech_request_ceiling_microusd
            if guard.live
            else 3 * len(shot_plans) * guard.limits.speech_request_ceiling_microusd
        )
        call = await guard.reserve(self._inner, "speech", ceiling)
        try:
            result = await self._inner.synthesize(
                ssml=ssml, shot_plans=shot_plans, output_wav_path=output_wav_path
            )
        except (Exception, asyncio.CancelledError):
            await guard.unknown(call)
            raise StateConflict(
                "Scheduled speech outcome uncertain; reservation retained"
            ) from None
        await guard.unknown(call, lock_stream=False)
        return result


class GuardedDailyRender:
    @property
    def offline_only(self) -> bool:
        return not self._guard.live

    def __init__(
        self, inner: Callable[[Path, float, int], Awaitable[None]], guard: ReservationGuard
    ) -> None:
        self._inner, self._guard = inner, guard

    async def __call__(self, out: Path, scale: float, concurrency: int) -> None:
        guard = self._guard
        if scale not in (0.25, 0.5, 1.0) or not 1 <= concurrency <= 8:
            raise StateConflict("Scheduled renderer scale/concurrency not bounded")
        call = await guard.reserve(self._inner, "render", guard.limits.render_ceiling_microusd)
        try:
            # Live accepts only render_remotion, which kills and awaits its child on cancellation.
            await asyncio.wait_for(
                self._inner(out, scale, concurrency), timeout=guard.limits.max_render_seconds
            )
        except (Exception, asyncio.CancelledError):
            await guard.unknown(call)
            raise StateConflict(
                "Scheduled render outcome uncertain; reservation retained"
            ) from None
        await guard.unknown(call, lock_stream=False)
