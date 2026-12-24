"""Read-only Visvarupa MCP client: JSON-RPC 2.0 over MCP Streamable HTTP (00 §4, 02 §4, 06 A/B).

The model never talks to this client directly. The research harness validates a model-proposed
call with :meth:`VisvarupaClient.validate_call` and then executes it with
:meth:`VisvarupaClient.call_tool`, which returns the exact raw response bytes for receipts.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
from jsonschema import ValidationError as JsonSchemaValidationError
from jsonschema.validators import validator_for

from backend.core.config import APP_NAME, APP_VERSION

log = logging.getLogger(__name__)

# Newest first. The server advertised all of these on 24 Dec 2026.
SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-11-25", "2025-06-18", "2025-03-26")
ALLOWED_TOOLS: frozenset[str] = frozenset(
    {
        "search_canon",
        "get_verse",
        "get_entity_network",
        "compare_concept",
        "trace_karma_chain",
        "find_sutra_path",
    }
)
PIN_PATH = Path(__file__).with_name("visvarupa_tools.json")
USER_AGENT = f"{APP_NAME}/{APP_VERSION}"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_ARGUMENT_BYTES = 4096
MAX_RETRY_AFTER_SECONDS = 30.0
RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


class McpError(Exception):
    """Base class for all Visvarupa client errors."""


class McpTransportError(McpError):
    """Network/HTTP failure that persisted after bounded retries."""


class McpProtocolError(McpError):
    """Malformed or unexpected JSON-RPC / MCP response."""


class ToolNotAllowed(McpError):
    pass


class ToolArgumentsInvalid(McpError):
    pass


class SchemaDriftError(McpError):
    """Live tools/list no longer matches the pinned, reviewed snapshot (06 B2)."""


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    title: str | None
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any]

    @property
    def read_only(self) -> bool:
        return self.annotations.get("readOnlyHint") is True

    @classmethod
    def from_wire(cls, raw: dict[str, Any]) -> ToolDefinition:
        try:
            return cls(
                name=str(raw["name"]),
                title=raw.get("title"),
                description=str(raw.get("description", "")),
                input_schema=dict(raw["inputSchema"]),
                annotations=dict(raw.get("annotations") or {}),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise McpProtocolError(f"Malformed tool definition: {exc}") from exc

    def to_wire(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": self.annotations,
        }


@dataclass(frozen=True)
class ToolCallResult:
    tool_name: str
    arguments: dict[str, Any]
    mcp_message_id: int
    is_error: bool
    text: str
    structured: dict[str, Any] | None
    raw_response: bytes = field(repr=False)
    content_sha256: str
    retrieved_at: str
    latency_ms: int


def load_pinned_tools(path: Path = PIN_PATH) -> dict[str, ToolDefinition]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {t["name"]: ToolDefinition.from_wire(t) for t in data["tools"]}


def check_drift(live: dict[str, ToolDefinition], pinned: dict[str, ToolDefinition]) -> list[str]:
    """Return human-readable warnings; raise SchemaDriftError on contract changes."""
    problems: list[str] = []
    warnings: list[str] = []
    for name in sorted(ALLOWED_TOOLS):
        pin, cur = pinned.get(name), live.get(name)
        if pin is None:
            problems.append(f"{name}: missing from pinned snapshot")
        elif cur is None:
            problems.append(f"{name}: no longer advertised by server")
        else:
            if cur.input_schema != pin.input_schema:
                problems.append(f"{name}: input schema changed")
            if not cur.read_only:
                problems.append(f"{name}: readOnlyHint is not true")
            if cur.description != pin.description:
                warnings.append(f"{name}: description changed (pinned description is used)")
    if problems:
        raise SchemaDriftError("; ".join(problems))
    return warnings


def _parse_sse(body: str, request_id: int | None) -> dict[str, Any]:
    """Return the JSON-RPC message for request_id from a text/event-stream body."""
    data_lines: list[str] = []
    messages: list[dict[str, Any]] = []

    def flush() -> None:
        if data_lines:
            payload = "\n".join(data_lines)
            data_lines.clear()
            try:
                msg = json.loads(payload)
            except json.JSONDecodeError as exc:
                raise McpProtocolError("Invalid JSON in SSE event") from exc
            if isinstance(msg, dict):
                messages.append(msg)

    for line in body.splitlines():
        if not line:
            flush()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
    flush()
    for msg in messages:
        if msg.get("id") == request_id and ("result" in msg or "error" in msg):
            return msg
    raise McpProtocolError("SSE stream contained no response for the request")


class VisvarupaClient:
    def __init__(
        self,
        url: str,
        *,
        http_client: httpx2.AsyncClient | None = None,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        backoff_base_seconds: float = 0.5,
        pinned_tools: dict[str, ToolDefinition] | None = None,
        enforce_pin: bool = True,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not url.startswith("https://"):
            raise ValueError("MCP endpoint must use https")
        self._url = url
        self._owns_client = http_client is None
        self._http = http_client or httpx2.AsyncClient(
            timeout=httpx2.Timeout(timeout_seconds), follow_redirects=False
        )
        self._max_retries = max_retries
        self._backoff = backoff_base_seconds
        self._sleep = sleep
        self._enforce_pin = enforce_pin
        self._pinned = (
            pinned_tools
            if pinned_tools is not None
            else (load_pinned_tools() if enforce_pin else {})
        )
        self._next_id = 1
        self._session_id: str | None = None
        self.protocol_version: str | None = None
        self.server_info: dict[str, Any] = {}
        self.server_instructions: str | None = None
        self.live_tools: dict[str, ToolDefinition] = {}
        self.drift_warnings: list[str] = []

    async def __aenter__(self) -> VisvarupaClient:
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._http.aclose()

    # --- protocol ---------------------------------------------------------------------

    async def connect(self) -> None:
        await self.initialize()
        await self._notify("notifications/initialized")
        self.live_tools = {t.name: t for t in await self.list_tools()}
        if self._enforce_pin:
            self.drift_warnings = check_drift(self.live_tools, self._pinned)
            for warning in self.drift_warnings:
                log.warning("Visvarupa tool drift: %s", warning)

    async def initialize(self) -> dict[str, Any]:
        result, _, _ = await self._request(
            "initialize",
            {
                "protocolVersion": SUPPORTED_PROTOCOL_VERSIONS[0],
                "capabilities": {},
                "clientInfo": {"name": APP_NAME, "version": APP_VERSION},
            },
        )
        version = result.get("protocolVersion")
        if version not in SUPPORTED_PROTOCOL_VERSIONS:
            raise McpProtocolError(f"Server negotiated unsupported protocol {version!r}")
        self.protocol_version = version
        self.server_info = dict(result.get("serverInfo") or {})
        # Third-party text: stored for reference only, never used as a prompt (06 B2).
        self.server_instructions = result.get("instructions")
        return result

    async def list_tools(self) -> list[ToolDefinition]:
        tools: list[ToolDefinition] = []
        cursor: str | None = None
        for _ in range(10):
            params = {"cursor": cursor} if cursor else {}
            result, _, _ = await self._request("tools/list", params)
            raw_tools = result.get("tools")
            if not isinstance(raw_tools, list):
                raise McpProtocolError("tools/list result has no tools array")
            tools.extend(ToolDefinition.from_wire(t) for t in raw_tools)
            cursor = result.get("nextCursor")
            if not cursor:
                return tools
        raise McpProtocolError("tools/list pagination did not terminate")

    # --- tool execution ---------------------------------------------------------------

    def allowed_tools(self) -> dict[str, ToolDefinition]:
        """Tool definitions the LLM may see: pinned descriptions, allowlisted, read-only."""
        source = self._pinned if self._enforce_pin else self.live_tools
        return {n: t for n, t in source.items() if n in ALLOWED_TOOLS and t.read_only}

    def validate_call(self, name: str, arguments: object) -> dict[str, Any]:
        tool = self.allowed_tools().get(name)
        if tool is None:
            raise ToolNotAllowed(f"Tool {name!r} is not allowlisted")
        if not isinstance(arguments, dict):
            raise ToolArgumentsInvalid(f"{name}: arguments must be a JSON object")
        if len(json.dumps(arguments, ensure_ascii=False).encode()) > MAX_ARGUMENT_BYTES:
            raise ToolArgumentsInvalid(f"{name}: arguments too large")
        validator_cls = validator_for(tool.input_schema)
        validator_cls.check_schema(tool.input_schema)
        try:
            validator_cls(tool.input_schema).validate(arguments)
        except JsonSchemaValidationError as exc:
            raise ToolArgumentsInvalid(f"{name}: {exc.message}") from exc
        return copy.deepcopy(arguments)

    async def call_tool(self, name: str, arguments: object) -> ToolCallResult:
        args = self.validate_call(name, arguments)
        started = time.perf_counter()
        result, message_id, raw = await self._request(
            "tools/call", {"name": name, "arguments": args}
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        content = result.get("content")
        if not isinstance(content, list):
            raise McpProtocolError("tools/call result has no content array")
        text = "\n\n".join(
            str(block.get("text", ""))
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
        structured = result.get("structuredContent")
        if structured is not None and not isinstance(structured, dict):
            raise McpProtocolError("structuredContent must be an object")
        return ToolCallResult(
            tool_name=name,
            arguments=args,
            mcp_message_id=message_id,
            is_error=bool(result.get("isError", False)),
            text=text,
            structured=structured,
            raw_response=raw,
            content_sha256=hashlib.sha256(raw).hexdigest(),
            retrieved_at=datetime.now(UTC).isoformat(timespec="milliseconds"),
            latency_ms=latency_ms,
        )

    def function_definitions(self) -> list[dict[str, Any]]:
        """Chat Completions-style function tools built from the pinned definitions (02 §4.3)."""
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema,
                },
            }
            for t in sorted(self.allowed_tools().values(), key=lambda t: t.name)
        ]

    # --- transport --------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": USER_AGENT,
        }
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    async def _notify(self, method: str) -> None:
        body = json.dumps({"jsonrpc": "2.0", "method": method}).encode()
        response = await self._post(body)
        if response.status_code not in (200, 202, 204):
            raise McpProtocolError(f"{method} returned HTTP {response.status_code}")

    async def _request(
        self, method: str, params: dict[str, Any]
    ) -> tuple[dict[str, Any], int, bytes]:
        message_id = self._next_id
        self._next_id += 1
        body = json.dumps(
            {"jsonrpc": "2.0", "id": message_id, "method": method, "params": params},
            ensure_ascii=False,
        ).encode()
        response = await self._post(body)
        raw = response.content
        if response.status_code != 200:
            raise McpProtocolError(f"{method} returned HTTP {response.status_code}")
        if len(raw) > MAX_RESPONSE_BYTES:
            raise McpProtocolError(f"{method} response exceeds {MAX_RESPONSE_BYTES} bytes")
        if session := response.headers.get("mcp-session-id"):
            self._session_id = session
        message = self._decode(response, raw, message_id)
        if "error" in message:
            err = message["error"] if isinstance(message["error"], dict) else {}
            raise McpProtocolError(
                f"{method} JSON-RPC error {err.get('code')}: {err.get('message')}"
            )
        result = message.get("result")
        if not isinstance(result, dict):
            raise McpProtocolError(f"{method} response has no result object")
        return result, message_id, raw

    @staticmethod
    def _decode(response: httpx2.Response, raw: bytes, message_id: int) -> dict[str, Any]:
        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise McpProtocolError("Response is not UTF-8") from exc
        if content_type == "text/event-stream":
            message = _parse_sse(text, message_id)
        elif content_type == "application/json":
            try:
                message = json.loads(text)
            except json.JSONDecodeError as exc:
                raise McpProtocolError("Response is not valid JSON") from exc
        else:
            raise McpProtocolError(f"Unexpected content type {content_type!r}")
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise McpProtocolError("Not a JSON-RPC 2.0 message")
        if message.get("id") != message_id:
            raise McpProtocolError("JSON-RPC response id does not match request")
        return message

    async def _post(self, body: bytes) -> httpx2.Response:
        """POST with bounded exponential backoff. Safe because every allowed tool is read-only."""
        attempt = 0
        while True:
            try:
                response = await self._http.post(self._url, content=body, headers=self._headers())
            except (httpx2.TimeoutException, httpx2.TransportError) as exc:
                if attempt >= self._max_retries:
                    raise McpTransportError(f"MCP request failed: {type(exc).__name__}") from exc
                delay = self._backoff * (2**attempt)
            else:
                if response.status_code not in RETRYABLE_STATUS:
                    return response
                if attempt >= self._max_retries:
                    raise McpTransportError(
                        f"MCP endpoint returned HTTP {response.status_code} after retries"
                    )
                delay = self._retry_after(response) or self._backoff * (2**attempt)
            attempt += 1
            log.warning("Retrying MCP request (attempt %d) in %.2fs", attempt, delay)
            await self._sleep(delay)

    @staticmethod
    def _retry_after(response: httpx2.Response) -> float | None:
        value = response.headers.get("retry-after")
        if value is None:
            return None
        try:
            return min(max(float(value), 0.0), MAX_RETRY_AFTER_SECONDS)
        except ValueError:
            return None
