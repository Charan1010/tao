"""Azure OpenAI v1 adapter: request shape, tool-call parsing, and billed-call retry policy."""

from __future__ import annotations

import json

import httpx2
import pytest
from openai import AsyncOpenAI
from pydantic import BaseModel

from backend.agents.scriptwriter import ScriptDraft
from backend.core.models import ResearchPlan
from backend.providers.azure_llm import AzureOpenAIChat, LlmError, strict_json_schema

BASE = "https://tao-test.openai.azure.com/openai/v1/"


def completion(message: dict, finish="stop") -> dict:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "gpt-5.6-luna",
        "choices": [{"index": 0, "finish_reason": finish, "message": message}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
    }


def make_llm(handler) -> tuple[AzureOpenAIChat, list[httpx2.Request], list[float]]:
    seen: list[httpx2.Request] = []
    sleeps: list[float] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request, len(seen))

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client = AsyncOpenAI(
        base_url=BASE,
        api_key="unit-test-key",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(record)),
    )
    llm = AzureOpenAIChat(
        base_url=BASE, deployment="gpt-5.6-luna", api_key="unused", client=client, sleep=fake_sleep
    )
    return llm, seen, sleeps


async def test_tool_call_request_and_response_shape():
    tool_message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "get_verse", "arguments": '{"locus": "bg:2.47"}'},
            }
        ],
    }
    llm, seen, _ = make_llm(
        lambda r, n: httpx2.Response(200, json=completion(tool_message, "tool_calls"))
    )
    tools = [{"type": "function", "function": {"name": "get_verse", "parameters": {}}}]
    response = await llm.complete(
        [{"role": "user", "content": "hi"}], tools=tools, max_output_tokens=500
    )

    request = seen[0]
    assert request.url.path == "/openai/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer unit-test-key"
    body = json.loads(request.content)
    assert body["model"] == "gpt-5.6-luna"
    assert body["tools"] == tools
    assert body["max_completion_tokens"] == 500
    assert "temperature" not in body
    assert response.tool_calls[0].name == "get_verse"
    assert response.tool_calls[0].parse_arguments() == {"locus": "bg:2.47"}
    assert (response.usage.input_tokens, response.usage.output_tokens) == (120, 30)
    assert response.assistant_message()["tool_calls"][0]["id"] == "call_1"


async def test_structured_output_uses_strict_json_schema():
    llm, seen, _ = make_llm(
        lambda r, n: httpx2.Response(200, json=completion({"role": "assistant", "content": "{}"}))
    )
    schema = strict_json_schema(ResearchPlan)
    await llm.complete([{"role": "user", "content": "plan"}], response_schema=("plan", schema))
    fmt = json.loads(seen[0].content)["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"] == {"name": "plan", "schema": schema, "strict": True}


def test_strict_schema_requires_all_fields_and_forbids_extras():
    schema = strict_json_schema(ResearchPlan)
    assert set(schema["required"]) == set(schema["properties"])
    assert schema["additionalProperties"] is False
    dumped = json.dumps(schema)
    assert "$ref" not in dumped and "minLength" not in dumped
    assert "title" not in schema


def test_strict_schema_preserves_scriptdraft_title_field():
    schema = strict_json_schema(ScriptDraft)
    assert "title" in schema["properties"]
    assert "title" in schema["required"]


def test_strict_schema_preserves_nested_title_and_default_field_names():
    class NestedNames(BaseModel):
        title: str
        default: str

    class OuterSchema(BaseModel):
        payload: NestedNames

    schema = strict_json_schema(OuterSchema)
    nested = schema["properties"]["payload"]
    assert nested["type"] == "object"
    assert nested["additionalProperties"] is False
    assert "title" in nested["properties"]
    assert "default" in nested["properties"]
    assert "title" in nested["required"]
    assert "default" in nested["required"]


async def test_rate_limit_is_retried_with_retry_after():
    def handler(request, n):
        if n == 1:
            return httpx2.Response(429, headers={"retry-after": "3"}, json={"error": {}})
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "ok"}))

    llm, seen, sleeps = make_llm(handler)
    response = await llm.complete([{"role": "user", "content": "x"}])
    assert response.content == "ok"
    assert len(seen) == 2 and sleeps == [3.0]


@pytest.mark.parametrize("status", [500, 503, 400, 401])
async def test_other_failures_are_not_retried(status):
    llm, seen, sleeps = make_llm(lambda r, n: httpx2.Response(status, json={"error": {}}))
    with pytest.raises(LlmError, match=str(status)):
        await llm.complete([{"role": "user", "content": "x"}])
    assert len(seen) == 1 and sleeps == []


async def test_timeout_is_not_retried_because_outcome_unknown():
    def handler(request, n):
        raise httpx2.ReadTimeout("slow", request=request)

    llm, seen, _ = make_llm(handler)
    with pytest.raises(LlmError, match="outcome unknown"):
        await llm.complete([{"role": "user", "content": "x"}])
    assert len(seen) == 1


async def test_error_messages_do_not_leak_key():
    llm, _, _ = make_llm(lambda r, n: httpx2.Response(401, json={"error": {}}))
    with pytest.raises(LlmError) as info:
        await llm.complete([{"role": "user", "content": "x"}])
    assert "unit-test-key" not in str(info.value)


def test_base_url_must_be_v1_https():
    with pytest.raises(ValueError):
        AzureOpenAIChat(base_url="http://x/openai/v1/", deployment="d", api_key="k")
    with pytest.raises(ValueError):
        AzureOpenAIChat(base_url="https://x.openai.azure.com/", deployment="d", api_key="k")
    assert (
        AzureOpenAIChat(
            base_url="https://x.openai.azure.com/openai/v1/responses", deployment="d", api_key="k"
        ).provider
        == "azure"
    )


# --- OpenAI-compatible providers and hard budgets -----------------------------------------


def test_ollama_allows_plain_http_only_on_loopback():
    from backend.providers.azure_llm import ollama_chat

    assert ollama_chat(base_url="http://127.0.0.1:11434/v1/", model="m").provider == "ollama"
    assert ollama_chat(base_url="http://localhost:11434/v1", model="m").model == "m"
    for bad in ("http://10.0.0.5:11434/v1/", "http://evil.example/v1/", "ftp://127.0.0.1/v1"):
        with pytest.raises(ValueError):
            ollama_chat(base_url=bad, model="m")


def test_xai_requires_official_https_host():
    from backend.providers.azure_llm import xai_chat

    assert xai_chat(base_url="https://api.x.ai/v1", model="m", api_key="k").provider == "xai"
    with pytest.raises(ValueError):
        xai_chat(base_url="https://api.x.ai.evil.example/v1", model="m", api_key="k")


def test_groq_requires_official_https_host():
    from backend.providers.azure_llm import groq_chat

    assert (
        groq_chat(base_url="https://api.groq.com/openai/v1", model="m", api_key="k").provider
        == "groq"
    )
    with pytest.raises(ValueError):
        groq_chat(base_url="https://api.groq.com.evil.example/openai/v1", model="m", api_key="k")


def test_gemini_requires_official_https_host_and_path():
    from backend.providers.azure_llm import gemini_chat

    assert (
        gemini_chat(
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            model="m",
            api_key="k",
        ).provider
        == "gemini"
    )
    with pytest.raises(ValueError):
        gemini_chat(
            base_url="https://generativelanguage.googleapis.com/v1beta",
            model="m",
            api_key="k",
        )
    with pytest.raises(ValueError):
        gemini_chat(
            base_url="https://generativelanguage.googleapis.com.evil.example/v1beta/openai",
            model="m",
            api_key="k",
        )


async def test_non_azure_provider_sends_same_request_shape():
    from backend.providers.azure_llm import OpenAICompatibleChat

    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "{}"}))

    client = AsyncOpenAI(
        base_url="http://127.0.0.1:11434/v1/",
        api_key="ollama",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    llm = OpenAICompatibleChat(
        provider="ollama",
        base_url="unused",
        model="qwen2.5:3b",
        api_key="ollama",
        client=client,
        default_max_output_tokens=777,
    )
    await llm.complete(
        [{"role": "user", "content": "x"}], response_schema=("s", {"type": "object"})
    )
    body = json.loads(seen[0].content)
    assert body["model"] == "qwen2.5:3b" and body["max_completion_tokens"] == 777
    assert body["response_format"]["type"] == "json_schema"


async def test_budget_stops_requests_and_tokens():
    from backend.providers.azure_llm import (
        BudgetedLanguageModel,
        LlmBudgetExceeded,
        LlmResponse,
        Usage,
    )

    class Fixed:
        async def complete(self, messages, **kwargs):
            return LlmResponse(
                content="ok", usage=Usage(calls=1, input_tokens=600, output_tokens=0)
            )

    by_calls = BudgetedLanguageModel(Fixed(), max_calls=2, max_total_tokens=10**6)
    await by_calls.complete([])
    await by_calls.complete([])
    with pytest.raises(LlmBudgetExceeded, match="2 calls"):
        await by_calls.complete([])

    by_tokens = BudgetedLanguageModel(Fixed(), max_calls=100, max_total_tokens=1000)
    await by_tokens.complete([])
    await by_tokens.complete([])  # 1,200 tokens used after this call
    with pytest.raises(LlmBudgetExceeded, match="token budget"):
        await by_tokens.complete([])


def test_factory_refuses_paid_providers_without_authorization():
    from backend.core.config import Settings
    from backend.providers.llm_factory import LlmNotConfigured, build_language_model

    azure = Settings(
        _env_file=None,
        azure_openai_base_url=BASE,
        azure_openai_api_key="k",
    )
    with pytest.raises(LlmNotConfigured, match="explicit authorization"):
        build_language_model(azure)
    assert build_language_model(azure, authorize_paid=True)._inner.provider == "azure"
    xai = Settings(_env_file=None, llm_provider="xai", xai_model="m", xai_api_key="k")
    with pytest.raises(LlmNotConfigured):
        build_language_model(xai)
    groq = Settings(_env_file=None, llm_provider="groq", groq_model="m", groq_api_key="k")
    with pytest.raises(LlmNotConfigured):
        build_language_model(groq)
    assert build_language_model(groq, authorize_paid=True)._inner.provider == "groq"
    gemini = Settings(
        _env_file=None,
        llm_provider="gemini",
        gemini_model="gemini-2.0-flash",
        gemini_api_key="k",
    )
    with pytest.raises(LlmNotConfigured):
        build_language_model(gemini)
    assert build_language_model(gemini, authorize_paid=True)._inner.provider == "gemini"
    ollama = Settings(_env_file=None, llm_provider="ollama", ollama_model="qwen2.5:3b")
    assert build_language_model(ollama)._inner.provider == "ollama"  # free, local


async def test_safe_400_classification_and_json_object_transport():
    from backend.providers.azure_llm import JSON_OBJECT_RESPONSE, safe_llm_diagnostic

    def handler(request, n):
        if n == 1:
            return httpx2.Response(
                400,
                json={
                    "error": {
                        "code": "invalid_json_schema",
                        "param": "response_format",
                        "message": "Invalid schema with private details https://example.invalid/private",
                    }
                },
            )
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "{}"}))

    llm, seen, _ = make_llm(handler)
    with pytest.raises(LlmError) as err:
        await llm.complete([{"role": "user", "content": "Return JSON"}])
    diagnostic = safe_llm_diagnostic(err.value, llm)
    assert diagnostic["category"] == "schema_rejection"
    assert diagnostic["provider_code"] == "invalid_json_schema"
    assert diagnostic["provider_param"] == "response_format"
    assert "private" not in json.dumps(diagnostic)
    await llm.complete(
        [{"role": "user", "content": "Return JSON"}], response_schema=JSON_OBJECT_RESPONSE
    )
    assert json.loads(seen[-1].content)["response_format"] == {"type": "json_object"}


async def test_nested_azure_safety_error_is_never_classified_retryable():
    from backend.providers.azure_llm import safe_llm_diagnostic

    llm, seen, _ = make_llm(
        lambda r, n: httpx2.Response(
            400,
            json={
                "error": {
                    "code": "BadRequest",
                    "message": "Request rejected",
                    "innererror": {"code": "ResponsibleAIPolicyViolation"},
                }
            },
        )
    )
    with pytest.raises(LlmError) as err:
        await llm.complete([{"role": "user", "content": "Return JSON"}])
    assert safe_llm_diagnostic(err.value, llm)["category"] == "safety_rejection"
    assert len(seen) == 1
