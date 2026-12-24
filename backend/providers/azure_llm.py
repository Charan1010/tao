"""Language-model interface and the Azure OpenAI v1 Chat Completions adapter (05 §4, 06 D1).

One API for v1: Chat Completions with function tools and JSON-schema structured output, via the
official ``openai`` SDK pointed at ``https://RESOURCE.openai.azure.com/openai/v1/``.

Retry policy for billed calls (01 §6, 04 §6): only HTTP 429 (request rejected before processing)
is retried, boundedly and honouring Retry-After. 5xx, timeouts and connection errors are *not*
retried, because the model may already have run and billed the request.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import openai
from openai import AsyncOpenAI
from pydantic import BaseModel

log = logging.getLogger(__name__)

Message = dict[str, Any]
MAX_RATE_LIMIT_RETRIES = 3
MAX_RETRY_AFTER_SECONDS = 30.0


class LlmError(Exception):
    """The model call failed or returned something unusable."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments_json: str

    def parse_arguments(self) -> object:
        """Decoded JSON arguments; raises ValueError on malformed JSON."""
        return json.loads(self.arguments_json or "{}")


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, other: Usage) -> None:
        self.calls += other.calls
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens


@dataclass(frozen=True)
class LlmResponse:
    content: str | None
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = field(default_factory=Usage)
    finish_reason: str | None = None

    def assistant_message(self) -> Message:
        """The assistant turn to append to the conversation (Chat Completions format)."""
        message: Message = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            message["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments_json},
                }
                for call in self.tool_calls
            ]
        return message


class LanguageModel(Protocol):
    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
        response_schema: tuple[str, dict[str, Any]] | None = None,
        max_output_tokens: int | None = None,
    ) -> LlmResponse: ...


def tool_result_message(tool_call_id: str, content: str) -> Message:
    return {"role": "tool", "tool_call_id": tool_call_id, "content": content}


def strict_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Pydantic JSON schema reduced to the strict structured-output subset.

    Every property is required and additionalProperties is false; length/range constraints are
    dropped here (not supported in strict mode) and enforced afterwards by Pydantic validation.
    """
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})
    dropped = {
        "title", "default", "minLength", "maxLength", "minItems", "maxItems",
        "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "pattern", "format",
    }  # fmt: skip

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            out = {k: resolve(v) for k, v in node.items() if k not in dropped}
            if out.get("type") == "object" and "properties" in out:
                out["required"] = list(out["properties"])
                out["additionalProperties"] = False
            return out
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)


class AzureOpenAIChat:
    """GPT-5.6 Luna (or any configured deployment) through the Azure OpenAI v1 endpoint.

    Unverified against a live deployment until the owner configures one (06 D1).
    """

    def __init__(
        self,
        *,
        base_url: str,
        deployment: str,
        api_key: str | Callable[[], Awaitable[str]],
        timeout_seconds: float = 120.0,
        reasoning_effort: str | None = None,
        client: AsyncOpenAI | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not base_url.startswith("https://") or not base_url.rstrip("/").endswith("/openai/v1"):
            raise ValueError("AZURE_OPENAI_BASE_URL must be https://RESOURCE.../openai/v1/")
        self._deployment = deployment
        self._reasoning_effort = reasoning_effort
        self._sleep = sleep
        self._client = client or AsyncOpenAI(
            base_url=base_url, api_key=api_key, timeout=timeout_seconds, max_retries=0
        )

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
        response_schema: tuple[str, dict[str, Any]] | None = None,
        max_output_tokens: int | None = None,
    ) -> LlmResponse:
        kwargs: dict[str, Any] = {"model": self._deployment, "messages": list(messages)}
        if tools:
            kwargs["tools"] = list(tools)
        if response_schema:
            name, schema = response_schema
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": name, "schema": schema, "strict": True},
            }
        if max_output_tokens:
            kwargs["max_completion_tokens"] = max_output_tokens
        if self._reasoning_effort:
            kwargs["reasoning_effort"] = self._reasoning_effort

        attempt = 0
        while True:
            try:
                completion = await self._client.chat.completions.create(**kwargs)
                break
            except openai.RateLimitError as exc:
                if attempt >= MAX_RATE_LIMIT_RETRIES:
                    raise LlmError("Model rate limit persisted after retries") from exc
                delay = _retry_after(exc.response.headers.get("retry-after")) or 2.0 * 2**attempt
                attempt += 1
                log.warning("LLM rate limited; retry %d in %.1fs", attempt, delay)
                await self._sleep(delay)
            except openai.APIStatusError as exc:
                raise LlmError(f"Model request failed with HTTP {exc.status_code}") from exc
            except (openai.APITimeoutError, openai.APIConnectionError) as exc:
                # Not retried: the request may have been processed and billed.
                raise LlmError(f"Model request outcome unknown: {type(exc).__name__}") from exc

        if not completion.choices:
            raise LlmError("Model returned no choices")
        choice = completion.choices[0]
        calls = tuple(
            ToolCall(id=c.id, name=c.function.name, arguments_json=c.function.arguments or "")
            for c in (choice.message.tool_calls or [])
            if getattr(c, "type", "function") == "function"
        )
        usage = Usage(calls=1)
        if completion.usage:
            usage.input_tokens = completion.usage.prompt_tokens or 0
            usage.output_tokens = completion.usage.completion_tokens or 0
        return LlmResponse(
            content=choice.message.content,
            tool_calls=calls,
            usage=usage,
            finish_reason=choice.finish_reason,
        )


def _retry_after(value: str | None) -> float | None:
    try:
        return min(max(float(value), 0.0), MAX_RETRY_AFTER_SECONDS) if value else None
    except ValueError:
        return None


Responder = Callable[[list[Message], list[dict[str, Any]] | None], LlmResponse]


class ScriptedLanguageModel:
    """Deterministic offline model for demo mode and tests. Never calls a network service.

    Each entry is either a fixed ``LlmResponse`` or a function of (messages, tools).
    """

    def __init__(self, script: Sequence[LlmResponse | Responder]) -> None:
        self._script = list(script)
        self.requests: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
        response_schema: tuple[str, dict[str, Any]] | None = None,
        max_output_tokens: int | None = None,
    ) -> LlmResponse:
        snapshot = copy.deepcopy(list(messages))
        self.requests.append(
            {"messages": snapshot, "tools": tools, "response_schema": response_schema}
        )
        if not self._script:
            raise LlmError("Scripted model has no more responses")
        step = self._script.pop(0)
        response = step(snapshot, list(tools) if tools else None) if callable(step) else step
        return LlmResponse(
            content=response.content,
            tool_calls=response.tool_calls,
            usage=Usage(calls=1),
            finish_reason=response.finish_reason,
        )


def scripted_tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> LlmResponse:
    return LlmResponse(
        content=None,
        tool_calls=(ToolCall(call_id, name, json.dumps(arguments, ensure_ascii=False)),),
        finish_reason="tool_calls",
    )


def scripted_json(payload: object) -> LlmResponse:
    return LlmResponse(content=json.dumps(payload, ensure_ascii=False), finish_reason="stop")
