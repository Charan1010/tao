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
from urllib.parse import urlsplit, urlunsplit

import openai
from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from pydantic import BaseModel

log = logging.getLogger(__name__)

Message = dict[str, Any]
MAX_RATE_LIMIT_RETRIES = 3
MAX_RETRY_AFTER_SECONDS = 30.0
JSON_OBJECT_RESPONSE = ("__json_object__", {})


class LlmError(Exception):
    """Model failure with optional explicitly safe diagnostic fields."""

    def __init__(
        self,
        message: str,
        *,
        category: str = "model_error",
        status_code: int | None = None,
        provider_code: str | None = None,
        provider_param: str | None = None,
    ):
        super().__init__(message)
        self.category = category
        self.status_code = status_code
        self.provider_code = provider_code
        self.provider_param = provider_param


def classify_http_error(exc: openai.APIStatusError) -> tuple[str, str | None, str | None]:
    """Classify, never persist provider text; only allowlisted code and parameter values."""
    payload = exc.body if isinstance(exc.body, dict) else {}
    error = payload.get("error", payload)
    if not isinstance(error, dict):
        error = {}
    code = str(error.get("code") or getattr(exc, "code", "") or "").lower()
    param = str(error.get("param") or getattr(exc, "param", "") or "").lower()
    reason = str(error.get("message") or "").lower()
    combined = " ".join(
        [
            code,
            reason,
            str(error.get("type", "")),
            str(error.get("innererror", "")),
            str(error.get("inner_error", "")),
        ]
    ).lower()
    allowed_codes = {
        "invalid_request_error",
        "invalid_request",
        "badrequest",
        "bad_request",
        "invalid_json_schema",
        "context_length_exceeded",
        "invalid_image",
        "image_too_large",
        "content_filter",
        "responsibleaipolicyviolation",
        "content_policy_violation",
        "unsupported_value",
        "invalid_value",
    }
    allowed_params = {
        "response_format",
        "response_format.json_schema",
        "messages",
        "max_completion_tokens",
    }
    safe_code = code if code in allowed_codes else None
    safe_param = param if param in allowed_params else None
    if any(
        term in combined
        for term in (
            "content_filter",
            "content filter",
            "content policy",
            "responsibleai",
            "safety",
            "moderation",
            "policy violation",
            "jailbreak",
        )
    ):
        return "safety_rejection", safe_code, safe_param
    if exc.status_code == 400:
        if (
            code == "invalid_json_schema"
            or "schema" in reason
            or param.startswith("response_format")
        ):
            return "schema_rejection", safe_code, safe_param
        if code == "context_length_exceeded" or any(
            term in reason
            for term in (
                "context length",
                "too many tokens",
                "request too large",
                "maximum context",
            )
        ):
            return "request_size_rejection", safe_code, safe_param
        if code in {"invalid_image", "image_too_large"} or "image" in reason:
            return "image_request_rejection", safe_code, safe_param
        if code in {
            "invalid_request_error",
            "invalid_request",
            "badrequest",
            "bad_request",
            "unsupported_value",
            "invalid_value",
        }:
            return "invalid_request_rejection", safe_code, safe_param
    return "http_status", safe_code, safe_param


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

    def resolve(node: Any, *, in_properties: bool = False) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            out: dict[str, Any] = {}
            for key, value in node.items():
                if in_properties:
                    out[key] = resolve(value)
                    continue
                if key in dropped:
                    continue
                if key == "properties" and isinstance(value, dict):
                    out[key] = resolve(value, in_properties=True)
                    continue
                out[key] = resolve(value)
            if out.get("type") == "object":
                properties = out.get("properties")
                if isinstance(properties, dict):
                    out["required"] = list(properties)
                out["additionalProperties"] = False
            return out
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)


class OpenAICompatibleChat:
    """Chat Completions client for any OpenAI-compatible endpoint (Azure v1, Ollama, xAI).

    Provider-specific endpoint/auth/model rules live in the factories below; the request,
    tool-call parsing and retry policy are shared so every provider runs the same agents.
    """

    def __init__(
        self,
        *,
        provider: str,
        base_url: str,
        model: str,
        api_key: str | Callable[[], Awaitable[str]],
        strict_schema: bool = True,
        reasoning_effort: str | None = None,
        default_max_output_tokens: int | None = None,
        timeout_seconds: float = 120.0,
        client: AsyncOpenAI | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_rate_limit_retries: int = MAX_RATE_LIMIT_RETRIES,
    ) -> None:
        self.provider = provider
        self.model = model
        self._strict = strict_schema
        self._reasoning_effort = reasoning_effort
        self._default_max_output = default_max_output_tokens
        self._sleep = sleep
        if (
            type(max_rate_limit_retries) is not int
            or not 0 <= max_rate_limit_retries <= MAX_RATE_LIMIT_RETRIES
        ):
            raise ValueError("Invalid bounded LLM rate-limit retry count")
        self._max_rate_limit_retries = max_rate_limit_retries
        self._owns_client = client is None
        options: dict[str, Any] = {}
        if client is None and max_rate_limit_retries == 0:
            options["http_client"] = DefaultAsyncHttpxClient(follow_redirects=False)
        self._client = client or AsyncOpenAI(
            base_url=base_url, api_key=api_key, timeout=timeout_seconds, max_retries=0, **options
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.close()

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
        response_schema: tuple[str, dict[str, Any]] | None = None,
        max_output_tokens: int | None = None,
    ) -> LlmResponse:
        kwargs: dict[str, Any] = {"model": self.model, "messages": list(messages)}
        if tools:
            kwargs["tools"] = list(tools)
        if response_schema == JSON_OBJECT_RESPONSE:
            kwargs["response_format"] = {"type": "json_object"}
        elif response_schema:
            name, schema = response_schema
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": name, "schema": schema, "strict": self._strict},
            }
        limit = max_output_tokens or self._default_max_output
        if limit:
            kwargs["max_completion_tokens"] = limit
        if self._reasoning_effort:
            kwargs["reasoning_effort"] = self._reasoning_effort

        attempt = 0
        while True:
            try:
                completion = await self._client.chat.completions.create(**kwargs)
                break
            except openai.RateLimitError as exc:
                if attempt >= self._max_rate_limit_retries:
                    raise LlmError(
                        "Model rate limit persisted after retries",
                        category="rate_limit",
                        status_code=429,
                    ) from exc
                delay = _retry_after(exc.response.headers.get("retry-after")) or 2.0 * 2**attempt
                attempt += 1
                log.warning("LLM rate limited; retry %d in %.1fs", attempt, delay)
                await self._sleep(delay)
            except openai.APIStatusError as exc:
                category, code, param = classify_http_error(exc)
                raise LlmError(
                    f"Model request failed with HTTP {exc.status_code}",
                    category=category,
                    status_code=exc.status_code,
                    provider_code=code,
                    provider_param=param,
                ) from exc
            except (openai.APITimeoutError, openai.APIConnectionError) as exc:
                # Not retried: the request may have been processed and billed.
                raise LlmError(
                    f"Model request outcome unknown: {type(exc).__name__}",
                    category=type(exc).__name__,
                ) from exc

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


class AzureOpenAIChat(OpenAICompatibleChat):
    """GPT-5.6 Luna (or any configured deployment) through the Azure OpenAI v1 endpoint.

    Unverified against a live deployment until the owner configures one (06 D1).
    """

    def __init__(
        self,
        *,
        base_url: str,
        deployment: str,
        api_key: str | Callable[[], Awaitable[str]],
        **kwargs: Any,
    ) -> None:
        normalized = _normalize_azure_openai_v1_base_url(base_url)
        if not normalized:
            raise ValueError("AZURE_OPENAI_BASE_URL must be https://RESOURCE.../openai/v1/")
        super().__init__(
            provider="azure", base_url=normalized, model=deployment, api_key=api_key, **kwargs
        )


_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def ollama_chat(*, base_url: str, model: str, **kwargs: Any) -> OpenAICompatibleChat:
    """Local Ollama (OpenAI-compatible /v1). Plain HTTP is allowed only for loopback hosts."""
    url = urlsplit(base_url)
    if url.scheme not in {"http", "https"} or not url.path.rstrip("/").endswith("/v1"):
        raise ValueError("OLLAMA_BASE_URL must look like http://127.0.0.1:11434/v1/")
    if url.scheme == "http" and (url.hostname or "") not in _LOOPBACK:
        raise ValueError("Plain-HTTP Ollama is only allowed on localhost")
    # Ollama ignores the key, but the OpenAI client requires one.
    return OpenAICompatibleChat(
        provider="ollama", base_url=base_url, model=model, api_key="ollama", **kwargs
    )


XAI_HOST = "api.x.ai"
GROQ_HOST = "api.groq.com"
GEMINI_HOST = "generativelanguage.googleapis.com"


def xai_chat(*, base_url: str, model: str, api_key: str, **kwargs: Any) -> OpenAICompatibleChat:
    """xAI Grok via its OpenAI-compatible API (paid; owner-authorized only)."""
    url = urlsplit(base_url)
    if url.scheme != "https" or url.hostname != XAI_HOST:
        raise ValueError(f"XAI_BASE_URL must be https://{XAI_HOST}/v1")
    return OpenAICompatibleChat(
        provider="xai", base_url=base_url, model=model, api_key=api_key, **kwargs
    )


def groq_chat(*, base_url: str, model: str, api_key: str, **kwargs: Any) -> OpenAICompatibleChat:
    """Groq via its OpenAI-compatible API (paid; owner-authorized only)."""
    url = urlsplit(base_url)
    if url.scheme != "https" or url.hostname != GROQ_HOST:
        raise ValueError(f"GROQ_BASE_URL must be https://{GROQ_HOST}/openai/v1")
    return OpenAICompatibleChat(
        provider="groq", base_url=base_url, model=model, api_key=api_key, **kwargs
    )


def gemini_chat(*, base_url: str, model: str, api_key: str, **kwargs: Any) -> OpenAICompatibleChat:
    """Gemini via Google's OpenAI-compatible endpoint (paid; owner-authorized only)."""
    url = urlsplit(base_url)
    if (
        url.scheme != "https"
        or url.hostname != GEMINI_HOST
        or not url.path.rstrip("/").endswith("/v1beta/openai")
    ):
        raise ValueError(f"GEMINI_BASE_URL must be https://{GEMINI_HOST}/v1beta/openai")
    return OpenAICompatibleChat(
        provider="gemini", base_url=base_url, model=model, api_key=api_key, **kwargs
    )


class LlmBudgetExceeded(LlmError):
    """A hard per-run request or token budget was reached."""


class BudgetedLanguageModel:
    """Hard per-run limits on model requests and total tokens, for any provider."""

    def __init__(self, inner: LanguageModel, *, max_calls: int, max_total_tokens: int) -> None:
        self._inner = inner
        self._max_calls = max_calls
        self._max_tokens = max_total_tokens
        self.usage = Usage()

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
        if self.usage.calls >= self._max_calls:
            raise LlmBudgetExceeded(
                f"LLM request budget of {self._max_calls} calls reached", category="call_budget"
            )
        used = self.usage.input_tokens + self.usage.output_tokens
        if used >= self._max_tokens:
            raise LlmBudgetExceeded(
                f"LLM token budget of {self._max_tokens} reached", category="token_budget"
            )
        response = await self._inner.complete(
            messages,
            tools=tools,
            response_schema=response_schema,
            max_output_tokens=max_output_tokens,
        )
        self.usage.add(response.usage)
        return response


def safe_llm_diagnostic(exc: Exception, llm: LanguageModel) -> dict:
    """Never record exception messages, provider bodies, URLs or credentials."""
    result = {"transport_error": type(exc).__name__}
    if isinstance(exc, LlmError):
        result["category"] = exc.category
        if exc.status_code is not None:
            result["http_status"] = exc.status_code
        if exc.provider_code is not None:
            result["provider_code"] = exc.provider_code
        if exc.provider_param is not None:
            result["provider_param"] = exc.provider_param
    if isinstance(llm, BudgetedLanguageModel):
        result["budget"] = {
            "max_calls": llm._max_calls,
            "max_total_tokens": llm._max_tokens,
            "usage": vars(llm.usage).copy(),
        }
    return result


def _retry_after(value: str | None) -> float | None:
    try:
        return min(max(float(value), 0.0), MAX_RETRY_AFTER_SECONDS) if value else None
    except ValueError:
        return None


def _normalize_azure_openai_v1_base_url(value: str) -> str | None:
    """Accept Azure base URLs ending in /openai/v1 or /openai/v1/responses."""
    parsed = urlsplit(value.strip())
    if parsed.scheme != "https" or not parsed.netloc:
        return None
    path = parsed.path.rstrip("/")
    if path.endswith("/openai/v1/responses"):
        path = path[: -len("/responses")]
    if not path.endswith("/openai/v1"):
        return None
    return urlunsplit((parsed.scheme, parsed.netloc, path + "/", "", ""))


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
