"""Azure OpenAI v1 adapter: request shape, tool-call parsing, and billed-call retry policy."""

from __future__ import annotations

import json

import httpx2
import pytest
from openai import AsyncOpenAI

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
    assert "$ref" not in dumped and "minLength" not in dumped and '"title"' not in dumped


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
