from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from backend.providers.azure_image import ImageRequest, ImageResult
from backend.providers.azure_llm import LlmResponse, Usage
from backend.providers.azure_speech import ShotSynthesisPlan, SpeechSynthesisOutput
from backend.storage.daily_budget import LocalDailyBudget
from backend.storage.workflow_state import StateConflict
from backend.workflows.contracts import OwnerIdentity
from backend.workflows.daily import local_day
from backend.workflows.daily_budget import BudgetExceeded, BudgetPolicy
from backend.workflows.daily_llm import TextPrice
from backend.workflows.daily_provider_guard import (
    GuardedDailyImage,
    GuardedDailyModel,
    GuardedDailyRender,
    GuardedDailySpeech,
    ProviderLimits,
    ProviderScope,
    ReservationGuard,
)

NOW = datetime(2027, 1, 1, 12, tzinfo=UTC)
OWNER = OwnerIdentity(
    tenant_id=UUID("11111111-1111-1111-1111-111111111111"),
    object_id=UUID("22222222-2222-2222-2222-222222222222"),
)


class FakeModel:
    offline_only = True

    def __init__(self, *, fail=False, usage=None):
        self.calls = []
        self.fail = fail
        self.usage = usage or Usage(calls=1, input_tokens=20, output_tokens=10)

    async def complete(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if self.fail:
            raise TimeoutError("secret should not escape")
        return LlmResponse("hello", usage=self.usage, finish_reason="stop")


class FakeImage:
    offline_only = True
    provider = "fake"
    model = "fake"

    def __init__(self):
        self.calls = 0

    async def generate(self, request):
        self.calls += 1
        return ImageResult(b"fake", "fake", "fake", None, 0, "bytes", synthetic=True)


class FakeSpeech:
    offline_only = True

    def __init__(self):
        self.calls = 0

    async def synthesize(self, **kwargs):
        self.calls += 1
        # Aggregate count excludes hypothetical recitations, so guard cannot release ceiling.
        return SpeechSynthesisOutput(b"fake", 24000, 1, 2, [], "fake", "fake", 3)


class FakeRender:
    offline_only = True

    def __init__(self):
        self.calls = 0

    async def __call__(self, out, scale, concurrency):
        self.calls += 1


def setup(tmp_path, *, enabled=True, owner=OWNER, budget=100_000, attempt=1, clock=None):
    ledger = LocalDailyBudget(tmp_path)
    policy = BudgetPolicy(
        policy_id="tao-test", version="test-v1", daily_microusd=budget, monthly_microusd=budget
    )
    limits = ProviderLimits(
        version="test-v1",
        max_calls=8,
        max_input_tokens=4096,
        max_output_tokens=512,
        image_ceiling_microusd=100,
        max_shots=3,
        max_ssml_bytes=1024,
        speech_request_ceiling_microusd=20,
        max_render_seconds=1,
        render_ceiling_microusd=100,
    )
    guard = ReservationGuard(
        ledger=ledger,
        policy=policy,
        scope=ProviderScope(
            policy_id=policy.policy_id,
            owner=owner,
            local_day=local_day(NOW),
            attempt=attempt,
            stream="test",
        ),
        configured_owner=OWNER,
        limits=limits,
        enabled=enabled,
        clock=clock or (lambda: NOW),
    )
    price = TextPrice(
        version=policy.version,
        input_microusd_per_million=1_000_000,
        output_microusd_per_million=1_000_000,
    )
    return ledger, guard, price


MESSAGES = [{"role": "user", "content": "hello"}]


async def test_llm_reserve_settle_and_deterministic_restart(tmp_path):
    ledger, guard, price = setup(tmp_path)
    fake = FakeModel()
    model = GuardedDailyModel(fake, guard, price)
    response = await model.complete(MESSAGES, tools=[{"type": "function"}], max_output_tokens=64)
    assert response.content == "hello"
    assert fake.calls[0][1]["max_output_tokens"] == 64
    assert await ledger.exposure("tao-test", local_day(NOW)) == (30, 30)
    _, restarted, _ = setup(tmp_path)
    with pytest.raises(StateConflict, match="already reserved"):
        await GuardedDailyModel(fake, restarted, price).complete(
            MESSAGES, tools=[{"type": "function"}], max_output_tokens=64
        )
    assert len(fake.calls) == 1
    _, second, _ = setup(tmp_path, attempt=2)
    await GuardedDailyModel(fake, second, price).complete(MESSAGES, max_output_tokens=64)
    assert len(fake.calls) == 2


async def test_no_call_when_offline_disabled_owner_mismatch_or_stale_day(tmp_path):
    fake = FakeModel()
    wrong = OwnerIdentity(tenant_id=OWNER.tenant_id, object_id=UUID(int=4))
    for options in (
        {"enabled": False},
        {"owner": wrong},
        {"clock": lambda: NOW + timedelta(days=1)},
    ):
        _, guard, price = setup(tmp_path, **options)
        with pytest.raises(StateConflict):
            await GuardedDailyModel(fake, guard, price).complete(MESSAGES)
    assert not fake.calls
    _, guard, price = setup(tmp_path)
    fake.offline_only = False
    with pytest.raises(StateConflict, match="offline"):
        await GuardedDailyModel(fake, guard, price).complete(MESSAGES)
    assert not fake.calls


async def test_llm_unknown_usage_and_timeout_keep_full_exposure(tmp_path):
    ledger, guard, price = setup(tmp_path)
    fake = FakeModel(fail=True)
    with pytest.raises(StateConflict, match="uncertain"):
        await GuardedDailyModel(fake, guard, price).complete(MESSAGES, max_output_tokens=64)
    assert await ledger.exposure("tao-test", local_day(NOW)) == (4160, 4160)
    with pytest.raises(StateConflict, match="locked by uncertain"):
        await GuardedDailyModel(fake, guard, price).complete(MESSAGES, max_output_tokens=64)
    assert len(fake.calls) == 1
    _, second, _ = setup(tmp_path, attempt=2)
    fake = FakeModel(usage=Usage(calls=1))
    with pytest.raises(StateConflict, match="usage unavailable"):
        await GuardedDailyModel(fake, second, price).complete(MESSAGES, max_output_tokens=64)
    assert await ledger.exposure("tao-test", local_day(NOW)) == (8320, 8320)


async def test_llm_schema_tools_and_multimodal_bounds_before_reserve(tmp_path):
    ledger, guard, price = setup(tmp_path)
    fake = FakeModel()
    model = GuardedDailyModel(fake, guard, price)
    with pytest.raises(StateConflict, match="input allowance"):
        await model.complete(MESSAGES, response_schema=("schema", {"blob": "x" * 4000}))
    with pytest.raises(StateConflict, match="input allowance"):
        await model.complete(MESSAGES, tools=[{"blob": "x" * 4000}])
    with pytest.raises(StateConflict, match="multimodal"):
        await model.complete([{"role": "user", "content": [{"type": "image_url"}]}])
    with pytest.raises(StateConflict, match="output allowance"):
        await model.complete(MESSAGES, max_output_tokens=513)
    assert not fake.calls
    assert await ledger.exposure("tao-test", local_day(NOW)) == (0, 0)


async def test_image_speech_render_retain_full_ceiling_and_exhaustion(tmp_path):
    ledger, guard, _ = setup(tmp_path, budget=320)
    image, speech, render = FakeImage(), FakeSpeech(), FakeRender()
    await GuardedDailyImage(image, guard).generate(ImageRequest("I1", "prompt", 64, 64, 1))
    plans = [
        ShotSynthesisPlan("S1", "hello", 1, 0, 0, 0),
        ShotSynthesisPlan("S2", "world", 1, 0, 0, 0),
    ]
    await GuardedDailySpeech(speech, guard).synthesize(
        ssml="<speak>hello</speak>", shot_plans=plans
    )
    await GuardedDailyRender(render, guard)(Path("ignored"), 0.5, 2)
    assert await ledger.exposure("tao-test", local_day(NOW)) == (320, 320)
    with pytest.raises(BudgetExceeded):
        await GuardedDailyImage(image, guard).generate(ImageRequest("I2", "prompt", 64, 64, 1))
    assert (image.calls, speech.calls, render.calls) == (1, 1, 1)


async def test_underestimated_llm_locks_new_reservations(tmp_path):
    ledger, guard, price = setup(tmp_path)
    fake = FakeModel(usage=Usage(calls=1, input_tokens=5000, output_tokens=10))
    with pytest.raises(StateConflict, match="exceeded"):
        await GuardedDailyModel(fake, guard, price).complete(MESSAGES, max_output_tokens=64)
    assert await ledger.exposure("tao-test", local_day(NOW)) == (5010, 5010)
    with pytest.raises(StateConflict, match="locked"):
        await GuardedDailyModel(fake, guard, price).complete(MESSAGES, max_output_tokens=64)
    _, another, _ = setup(tmp_path, attempt=2)
    with pytest.raises(BudgetExceeded):
        await GuardedDailyModel(fake, another, price).complete(MESSAGES, max_output_tokens=64)
    assert len(fake.calls) == 1


@pytest.mark.parametrize("kind", ["llm", "image", "speech", "render"])
async def test_all_provider_budget_exhaustion_before_delegate(tmp_path, kind):
    ledger, guard, price = setup(tmp_path, budget=1)
    if kind == "llm":
        fake = FakeModel()

        def execute():
            return GuardedDailyModel(fake, guard, price).complete(MESSAGES)
    elif kind == "image":
        fake = FakeImage()

        def execute():
            return GuardedDailyImage(fake, guard).generate(ImageRequest("I", "p", 64, 64, 1))
    elif kind == "speech":
        fake = FakeSpeech()

        def execute():
            return GuardedDailySpeech(fake, guard).synthesize(
                ssml="<speak>hello</speak>",
                shot_plans=[ShotSynthesisPlan("S", "hello", 1, 0, 0, 0)],
            )
    else:
        fake = FakeRender()

        def execute():
            return GuardedDailyRender(fake, guard)(Path("ignored"), 0.5, 2)

    with pytest.raises(BudgetExceeded):
        await execute()
    assert not fake.calls
    assert await ledger.exposure("tao-test", local_day(NOW)) == (0, 0)


async def test_scripted_fixture_uses_full_ceiling_and_bounded_embedded_image(tmp_path):
    from backend.providers.azure_llm import ScriptedLanguageModel

    ledger, original, price = setup(tmp_path)
    guard = ReservationGuard(
        ledger=ledger,
        policy=original.policy,
        scope=original.scope,
        configured_owner=OWNER,
        limits=original.limits.model_copy(
            update={"max_image_parts": 1, "max_image_payload_bytes": 512}
        ),
        enabled=True,
        clock=lambda: NOW,
    )
    scripted = ScriptedLanguageModel([LlmResponse("fixture")])
    model = GuardedDailyModel(scripted, guard, price)
    with pytest.raises(StateConflict, match="embedded"):
        await model.complete(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": "https://example.invalid/image"}}
                    ],
                }
            ]
        )
    result = await model.complete(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "fixture only"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                ],
            }
        ],
        max_output_tokens=64,
    )
    assert result.content == "fixture"
    assert await ledger.exposure("tao-test", local_day(NOW)) == (4160, 4160)


def live_setup(tmp_path, *, revoke_at=None, wrong_digest=False, stream="seed", judge_pin=True):
    from backend.storage.daily_budget_owner_azure import AzureOwnerDailyBudget
    from backend.workflows.contracts import EpisodeInput
    from backend.workflows.daily_live_policy import LiveExecutionAuthority, LivePolicy
    from backend.workflows.daily_provider_guard import LiveCallContext, LiveProviderPolicy
    from tests.test_daily_budget_owner_azure import OwnerAtomicTable

    _, offline, price = setup(tmp_path)
    limits = offline.limits.model_copy(
        update={"max_image_parts": 1, "max_image_payload_bytes": 512}
    )
    providers = LiveProviderPolicy(
        limits=limits,
        text_price=price,
        azure_openai_base_url="https://tao-test.openai.azure.com/openai/v1/",
        azure_openai_deployment="test-model",
        judge_openai_deployment="judge-model" if judge_pin else None,
        judge_text_price=price.model_copy(update={"output_microusd_per_million": 2_000_000})
        if judge_pin
        else None,
        azure_flux_url="https://test.services.ai.azure.com/providers/blackforestlabs/v1/flux-2-pro",
        azure_flux_deployment="test-flux",
        azure_speech_region="eastus",
        speech_voices=("en-US-AndrewNeural",),
        max_image_pixels=100_000,
        max_image_reference_bytes=100_000,
    )
    policy = LivePolicy(
        owner=OWNER,
        budget=offline.policy,
        instagram_account_id="123",
        target_seconds=75,
        max_images=10,
        enabled=True,
        allow_generation=True,
        provider_policy_sha256="0" * 64 if wrong_digest else providers.sha256,
    )

    class Verifier:
        calls = 0

        async def verify(self, policy, binding):
            self.calls += 1
            if revoke_at == self.calls:
                raise StateConflict("Revoked policy")

    verifier = Verifier()
    authority = LiveExecutionAuthority(policy, verifier)
    ledger = AzureOwnerDailyBudget(
        OwnerAtomicTable(),
        owner=OWNER,
        policy=policy.budget,
        live_authority=authority,
    )
    day = local_day(datetime.now(UTC))
    binding = policy.binding(day, 1)

    async def resolver():
        return LiveCallContext(
            owner=OWNER,
            inputs=EpisodeInput(
                question="Pre-episode seed authorization context",
                mode="live",
                target_seconds=75,
                max_images=10,
                draft_paid_authorized=True,
            ),
            binding=binding,
        )

    guard = ReservationGuard(
        ledger=ledger,
        policy=policy.budget,
        scope=ProviderScope(
            policy_id=policy.budget.policy_id,
            owner=OWNER,
            local_day=day,
            attempt=1,
            stream=stream,
        ),
        configured_owner=OWNER,
        limits=limits,
        enabled=True,
        live_authority=authority,
        live_policy=providers,
        resolve_live_context=resolver,
    )
    return guard, price, verifier, ledger


async def test_live_exact_azure_type_double_verify_and_metered_vision(tmp_path, monkeypatch):
    from backend.providers.azure_llm import AzureOpenAIChat

    guard, price, verifier, ledger = live_setup(tmp_path)
    calls = []

    async def fake_complete(self, messages, **kwargs):
        calls.append(messages)
        return LlmResponse("metered mock", usage=Usage(calls=1, input_tokens=40, output_tokens=12))

    monkeypatch.setattr(AzureOpenAIChat, "complete", fake_complete)
    model = AzureOpenAIChat(
        base_url="https://tao-test.openai.azure.com/openai/v1/",
        deployment="test-model",
        api_key="fake",
        max_rate_limit_retries=0,
    )
    try:
        guarded = GuardedDailyModel(model, guard, price)
        assert not guarded.offline_only
        with pytest.raises(StateConflict, match="trusted"):
            await GuardedDailyModel(FakeModel(), guard, price).complete(MESSAGES)
        result = await guarded.complete(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}}
                    ],
                }
            ],
            max_output_tokens=64,
        )
        assert result.content == "metered mock"
        assert len(calls) == 1
        assert verifier.calls == 2
        assert await ledger.exposure("tao-test", guard.scope.local_day) == (52, 52)
    finally:
        await model.aclose()


async def test_live_revocation_after_reserve_locks_without_provider_call(tmp_path, monkeypatch):
    from backend.providers.azure_llm import AzureOpenAIChat

    guard, price, verifier, ledger = live_setup(tmp_path, revoke_at=2)
    calls = []

    async def forbidden(self, messages, **kwargs):
        calls.append(messages)
        raise AssertionError("No provider dispatch authorized")

    monkeypatch.setattr(AzureOpenAIChat, "complete", forbidden)
    model = AzureOpenAIChat(
        base_url="https://tao-test.openai.azure.com/openai/v1/",
        deployment="test-model",
        api_key="fake",
        max_rate_limit_retries=0,
    )
    try:
        with pytest.raises(StateConflict, match="Revoked"):
            await GuardedDailyModel(model, guard, price).complete(MESSAGES, max_output_tokens=64)
        assert not calls and verifier.calls == 2
        assert await ledger.exposure("tao-test", guard.scope.local_day) == (4160, 4160)
    finally:
        await model.aclose()


async def test_live_default_retries_and_policy_hash_not_authorized(tmp_path):
    from backend.providers.azure_llm import AzureOpenAIChat

    with pytest.raises(StateConflict, match="not pinned"):
        live_setup(tmp_path, wrong_digest=True)
    guard, price, verifier, _ = live_setup(tmp_path)
    model = AzureOpenAIChat(
        base_url="https://tao-test.openai.azure.com/openai/v1/",
        deployment="test-model",
        api_key="fake",
    )
    try:
        with pytest.raises(StateConflict, match="retry"):
            await GuardedDailyModel(model, guard, price).complete(MESSAGES)
        assert verifier.calls == 0
    finally:
        await model.aclose()


async def test_scheduled_429_no_retry():
    import httpx2
    from openai import AsyncOpenAI

    from backend.providers.azure_llm import AzureOpenAIChat, LlmError

    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(429, json={"error": {}})

    async with AsyncOpenAI(
        base_url="https://tao-test.openai.azure.com/openai/v1/",
        api_key="fake",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    ) as client:
        chat = AzureOpenAIChat(
            base_url="https://tao-test.openai.azure.com/openai/v1/",
            deployment="test-model",
            api_key="fake",
            client=client,
            max_rate_limit_retries=0,
        )
        with pytest.raises(LlmError, match="rate limit"):
            await chat.complete(MESSAGES)
        assert len(seen) == 1


@pytest.mark.parametrize("stream", ["script-judge", "metadata-judge", "visual-judge"])
async def test_live_reviewer_stream_has_explicit_deployment_and_price(
    tmp_path, monkeypatch, stream
):
    from backend.providers.azure_llm import AzureOpenAIChat

    with pytest.raises(StateConflict, match="not pinned"):
        live_setup(tmp_path, stream=stream, judge_pin=False)
    guard, price, _, _ = live_setup(tmp_path, stream=stream)

    async def fake_complete(self, messages, **kwargs):
        return LlmResponse("mock judge", usage=Usage(calls=1, input_tokens=50, output_tokens=10))

    monkeypatch.setattr(AzureOpenAIChat, "complete", fake_complete)
    alias = AzureOpenAIChat(
        base_url="https://tao-test.openai.azure.com/openai/v1/",
        deployment="test-model",
        api_key="fake",
        max_rate_limit_retries=0,
    )
    judge = AzureOpenAIChat(
        base_url="https://tao-test.openai.azure.com/openai/v1/",
        deployment="judge-model",
        api_key="fake",
        max_rate_limit_retries=0,
    )
    try:
        judge_price = guard.expected_text_price()
        with pytest.raises(StateConflict, match="price"):
            GuardedDailyModel(judge, guard, price)
        with pytest.raises(StateConflict, match="deployment"):
            await GuardedDailyModel(alias, guard, judge_price).complete(MESSAGES)
        assert (
            await GuardedDailyModel(judge, guard, judge_price).complete(MESSAGES)
        ).content == "mock judge"
    finally:
        await alias.aclose()
        await judge.aclose()


def test_live_provider_policy_rejects_same_judge_deployment(tmp_path):
    guard, _, _, _ = live_setup(tmp_path)
    provider = guard._live_policy
    with pytest.raises(ValueError, match="must differ"):
        type(provider).model_validate(
            {
                **provider.model_dump(),
                "judge_openai_deployment": provider.azure_openai_deployment.upper(),
            }
        )
