"""Read-only Visvarupa MCP client: JSON-RPC 2.0 over MCP Streamable HTTP (00 §4, 02 §4, 06 A/B/C).

Lifecycle: ``connect()`` initializes, discovers tools with ``tools/list`` and runs targeted
compatibility checks against the reviewed snapshot. Only after all three succeed is the client
*ready*; tool calls are refused before that, after a failed connect, and after ``close()``.

The model never talks to this client directly. The research harness validates a model-proposed
call with :meth:`VisvarupaClient.validate_call` (against the **live** input schema of a reviewed,
allowlisted, read-only tool) and executes it with :meth:`VisvarupaClient.call_tool`, which returns
the exact raw response bytes for receipts.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
from jsonschema import SchemaError
from jsonschema import ValidationError as JsonSchemaValidationError
from jsonschema.validators import validator_for

from backend.core.config import APP_NAME, APP_VERSION
from backend.core.models import SUPPORTED_CORPORA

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
# Without these the draft cannot find or quote sources; the others are optional extras.
REQUIRED_TOOLS: frozenset[str] = frozenset({"search_canon", "get_verse"})
PIN_PATH = Path(__file__).with_name("visvarupa_tools.json")
USER_AGENT = f"{APP_NAME}/{APP_VERSION}"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_ARGUMENT_BYTES = 4096
MAX_RETRY_AFTER_SECONDS = 30.0
RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
# Catalogue resources only; verse/entity templates go through the tools (and their receipts).
ALLOWED_RESOURCE_URI = re.compile(r"^visvarupa://(?:canon|text/[a-z0-9-]{1,64})$")


class McpError(Exception):
    """Base class for all Visvarupa client errors."""


class McpTransportError(McpError):
    """Network/HTTP failure that persisted after bounded retries."""


class McpProtocolError(McpError):
    """Malformed, oversized or unexpected JSON-RPC / MCP response."""


class McpNotReady(McpError):
    """Tool use attempted before a successful connect(), or after failure/close."""


class ToolNotAllowed(McpError):
    pass


class ToolArgumentsInvalid(McpError):
    pass


class ToolCompatibilityError(McpError):
    """A required capability is missing or changed incompatibly (06 C8)."""


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    title: str | None
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any]
    # Schema shown to the LLM: same validation rules, third-party prose replaced (06 F2).
    llm_schema: dict[str, Any] | None = None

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
    content_type: str
    content_sha256: str
    retrieved_at: str
    latency_ms: int


@dataclass(frozen=True)
class ResourceContent:
    uri: str
    mime_type: str
    text: str
    raw_response: bytes = field(repr=False)
    content_sha256: str
    retrieved_at: str


class ResourceNotAllowed(McpError):
    pass


@dataclass
class CompatibilityReport:
    exposed: dict[str, ToolDefinition] = field(default_factory=dict)
    changes: list[str] = field(default_factory=list)
    excluded: dict[str, str] = field(default_factory=dict)
    unreviewed: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _RawResponse:
    status_code: int
    headers: httpx2.Headers
    content: bytes


def load_pinned_tools(path: Path = PIN_PATH) -> dict[str, ToolDefinition]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {t["name"]: ToolDefinition.from_wire(t) for t in data["tools"]}


def schema_compatibility(
    pinned: dict[str, Any], live: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """Compare a reviewed input schema with the live one. Returns (problems, harmless_changes).

    Incompatible: invalid schema, not an object, a reviewed parameter removed/renamed or its type
    changed, or a parameter newly required. Harmless (logged): new optional parameters and other
    detail changes such as limits, defaults or descriptions.
    """
    problems: list[str] = []
    changes: list[str] = []
    try:
        validator_for(live).check_schema(live)
    except SchemaError as exc:
        return [f"live input schema is not valid JSON Schema: {exc.message}"], changes
    if live.get("type") != "object" or not isinstance(live.get("properties", {}), dict):
        return ["live input schema is not an object schema"], changes
    pinned_props: dict[str, Any] = pinned.get("properties", {})
    live_props: dict[str, Any] = live.get("properties", {})
    for name, spec in pinned_props.items():
        if name not in live_props:
            problems.append(f"parameter {name!r} removed or renamed")
        elif spec.get("type") != live_props[name].get("type"):
            problems.append(
                f"parameter {name!r} type {spec.get('type')!r} -> {live_props[name].get('type')!r}"
            )
        elif spec != live_props[name]:
            changes.append(f"parameter {name!r} details changed")
    for name in sorted(set(live_props) - set(pinned_props)):
        if name in live.get("required", []):
            continue
        changes.append(f"new optional parameter {name!r}")
    newly_required = sorted(set(live.get("required", [])) - set(pinned.get("required", [])))
    if newly_required:
        problems.append(f"newly required parameters {newly_required}")
    if live.get("additionalProperties") != pinned.get("additionalProperties"):
        changes.append("additionalProperties changed")
    return problems, changes


def check_compatibility(
    live: dict[str, ToolDefinition], pinned: dict[str, ToolDefinition]
) -> CompatibilityReport:
    """Decide which tools the LLM may use. Raises ToolCompatibilityError for required tools.

    Exposed definitions combine the **trusted (pinned) description** with the **live** input
    schema, so harmless server-side schema evolution does not block a draft.
    """
    report = CompatibilityReport()
    fatal: list[str] = []
    report.unreviewed = sorted(set(live) - set(pinned))
    for name in sorted(ALLOWED_TOOLS):
        pin, cur = pinned.get(name), live.get(name)
        problems: list[str] = []
        if pin is None:
            problems.append("not in reviewed snapshot")
        elif cur is None:
            problems.append("no longer advertised by server")
        else:
            if not cur.read_only:
                problems.append("readOnlyHint is not true")
            if cur.annotations.get("destructiveHint") is True:
                problems.append("destructiveHint is true")
            schema_problems, schema_changes = schema_compatibility(
                pin.input_schema, cur.input_schema
            )
            problems.extend(schema_problems)
            report.changes.extend(f"{name}: {c}" for c in schema_changes)
            if cur.description != pin.description:
                report.changes.append(f"{name}: description changed (reviewed text is used)")
        if problems:
            reason = "; ".join(problems)
            if name in REQUIRED_TOOLS:
                fatal.append(f"{name}: {reason}")
            else:
                report.excluded[name] = reason
            continue
        assert pin is not None and cur is not None
        report.exposed[name] = ToolDefinition(
            name=name,
            title=pin.title,
            description=pin.description,
            input_schema=copy.deepcopy(cur.input_schema),
            annotations=dict(cur.annotations),
            llm_schema=llm_safe_schema(cur.input_schema, pin.input_schema),
        )
    if fatal:
        raise ToolCompatibilityError("; ".join(fatal))
    return report


_PROSE_KEYS = frozenset({"description", "title", "examples", "$comment"})


def llm_safe_schema(live: dict[str, Any], reviewed: dict[str, Any] | None) -> dict[str, Any]:
    """Live schema with every free-text field replaced by reviewed text or removed.

    Validation keywords (types, enums, limits, required, additionalProperties) are kept so the
    LLM sees the real contract, but server-authored prose — which could carry instructions —
    never reaches the model unless it is in the reviewed snapshot.
    """

    def walk(node: Any, trusted: Any) -> Any:
        if isinstance(node, dict):
            trusted_dict = trusted if isinstance(trusted, dict) else {}
            out: dict[str, Any] = {}
            for key, value in node.items():
                if key in _PROSE_KEYS:
                    continue
                if key == "properties" and isinstance(value, dict):
                    trusted_props = trusted_dict.get("properties") or {}
                    out[key] = {p: walk(v, trusted_props.get(p)) for p, v in value.items()}
                else:
                    out[key] = walk(value, trusted_dict.get(key))
            if isinstance(trusted_dict.get("description"), str):
                out["description"] = trusted_dict["description"]
            return out
        if isinstance(node, list):
            return [walk(v, None) for v in node]
        return node

    return walk(copy.deepcopy(live), reviewed or {})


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


def decode_message(raw: bytes, content_type: str, message_id: int) -> dict[str, Any]:
    """Decode a stored or live JSON-RPC response (JSON or SSE body) for ``message_id``."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise McpProtocolError("Response is not UTF-8") from exc
    kind = content_type.split(";")[0].strip().lower()
    if kind == "text/event-stream":
        message = _parse_sse(text, message_id)
    elif kind == "application/json":
        try:
            message = json.loads(text)
        except json.JSONDecodeError as exc:
            raise McpProtocolError("Response is not valid JSON") from exc
    else:
        raise McpProtocolError(f"Unexpected content type {kind!r}")
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise McpProtocolError("Not a JSON-RPC 2.0 message")
    if message.get("id") != message_id:
        raise McpProtocolError("JSON-RPC response id does not match request")
    return message


class VisvarupaClient:
    def __init__(
        self,
        url: str,
        *,
        http_client: httpx2.AsyncClient | None = None,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        backoff_base_seconds: float = 0.5,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        pinned_tools: dict[str, ToolDefinition] | None = None,
        review_mode: bool = False,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """``review_mode`` skips the snapshot (used only by smoke_mcp.py --write-pin)."""
        if not url.startswith("https://"):
            raise ValueError("MCP endpoint must use https")
        self._url = url
        self._owns_client = http_client is None
        self._http = http_client or httpx2.AsyncClient(
            timeout=httpx2.Timeout(timeout_seconds), follow_redirects=False
        )
        self._max_retries = max_retries
        self._backoff = backoff_base_seconds
        self._max_response_bytes = max_response_bytes
        self._sleep = sleep
        self._review_mode = review_mode
        self._pinned = (
            pinned_tools
            if pinned_tools is not None
            else ({} if review_mode else load_pinned_tools())
        )
        self._next_id = 1
        self._ready = False
        self._closed = False
        self._reset_session()

    def _reset_session(self) -> None:
        self._session_id: str | None = None
        self.protocol_version: str | None = None
        self.server_info: dict[str, Any] = {}
        self.server_capabilities: dict[str, Any] = {}
        self.server_instructions: str | None = None
        self.live_tools: dict[str, ToolDefinition] = {}
        self.compatibility = CompatibilityReport()

    @property
    def ready(self) -> bool:
        return self._ready

    @property
    def endpoint(self) -> str:
        return self._url

    async def __aenter__(self) -> VisvarupaClient:
        try:
            await self.connect()
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        self._ready = False
        self._closed = True
        if self._owns_client and not self._http.is_closed:
            await self._http.aclose()

    # --- protocol ---------------------------------------------------------------------

    async def connect(self) -> None:
        if self._closed:
            raise McpNotReady("Client is closed")
        self._ready = False
        self._reset_session()
        try:
            await self._initialize()
            await self._notify("notifications/initialized")
            self.live_tools = {t.name: t for t in await self._list_tools()}
            if self._review_mode:
                self.compatibility = CompatibilityReport(
                    exposed={
                        n: t
                        for n, t in self.live_tools.items()
                        if n in ALLOWED_TOOLS and t.read_only
                    }
                )
            else:
                self.compatibility = check_compatibility(self.live_tools, self._pinned)
        except BaseException:
            self._reset_session()
            if self._owns_client:
                # A failed direct connect must not leak the client's connection pool.
                await self.close()
            raise
        for change in self.compatibility.changes:
            log.warning("Visvarupa tool change (allowed): %s", change)
        for name, reason in self.compatibility.excluded.items():
            log.warning("Visvarupa optional tool %s disabled: %s", name, reason)
        if self.compatibility.unreviewed:
            log.warning(
                "Visvarupa advertises unreviewed tools (not exposed): %s",
                ", ".join(self.compatibility.unreviewed),
            )
        self._ready = True

    async def _initialize(self) -> dict[str, Any]:
        result, *_ = await self._request(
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
        self.server_capabilities = dict(result.get("capabilities") or {})
        # Third-party text: stored for reference only, never used as a prompt (06 B2).
        self.server_instructions = result.get("instructions")
        return result

    async def _list_tools(self) -> list[ToolDefinition]:
        tools: list[ToolDefinition] = []
        cursor: str | None = None
        for _ in range(10):
            params = {"cursor": cursor} if cursor else {}
            result, *_ = await self._request("tools/list", params)
            raw_tools = result.get("tools")
            if not isinstance(raw_tools, list):
                raise McpProtocolError("tools/list result has no tools array")
            tools.extend(ToolDefinition.from_wire(t) for t in raw_tools)
            cursor = result.get("nextCursor")
            if not cursor:
                return tools
        raise McpProtocolError("tools/list pagination did not terminate")

    # --- capabilities exposed to the LLM ----------------------------------------------

    def _require_ready(self) -> None:
        if not self._ready:
            raise McpNotReady("Visvarupa client is not connected and verified")

    def allowed_tools(self) -> dict[str, ToolDefinition]:
        """Reviewed, allowlisted, read-only tools with live schemas and trusted descriptions."""
        self._require_ready()
        return dict(self.compatibility.exposed)

    def function_definitions(self) -> list[dict[str, Any]]:
        """Exact tool schemas for the research agent (Chat Completions function format)."""
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.llm_schema if t.llm_schema is not None else t.input_schema,
                },
            }
            for t in sorted(self.allowed_tools().values(), key=lambda t: t.name)
        ]

    def capability_catalog(self) -> dict[str, Any]:
        """Concise catalogue for the topic planner: validated capabilities + corpus categories."""
        tools = self.allowed_tools()
        return {
            "protocol_version": self.protocol_version,
            "capabilities": [
                {"name": t.name, "summary": t.title or t.description.split(". ")[0]}
                for t in sorted(tools.values(), key=lambda t: t.name)
            ],
            "corpora": [
                {"search_selector": selector, "title": title}
                for selector, title in SUPPORTED_CORPORA.items()
            ],
        }

    # --- tool execution ---------------------------------------------------------------

    def validate_call(self, name: str, arguments: object) -> dict[str, Any]:
        tool = self.allowed_tools().get(name)
        if tool is None:
            raise ToolNotAllowed(f"Tool {name!r} is not allowlisted or is disabled")
        if not isinstance(arguments, dict):
            raise ToolArgumentsInvalid(f"{name}: arguments must be a JSON object")
        if len(json.dumps(arguments, ensure_ascii=False).encode()) > MAX_ARGUMENT_BYTES:
            raise ToolArgumentsInvalid(f"{name}: arguments too large")
        validator_cls = validator_for(tool.input_schema)
        try:
            validator_cls(tool.input_schema).validate(arguments)
        except JsonSchemaValidationError as exc:
            raise ToolArgumentsInvalid(f"{name}: {exc.message}") from exc
        return copy.deepcopy(arguments)

    async def call_tool(self, name: str, arguments: object) -> ToolCallResult:
        args = self.validate_call(name, arguments)
        started = time.perf_counter()
        result, message_id, raw, content_type = await self._request(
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
            content_type=content_type,
            content_sha256=hashlib.sha256(raw).hexdigest(),
            retrieved_at=datetime.now(UTC).isoformat(timespec="milliseconds"),
            latency_ms=latency_ms,
        )

    # --- catalogue resources (read-only metadata) -------------------------------------

    def supports_resources(self) -> bool:
        self._require_ready()
        return "resources" in self.server_capabilities

    async def read_resource(self, uri: str) -> ResourceContent:
        """Read an allowlisted catalogue resource (``visvarupa://canon``, ``.../text/<slug>``)."""
        self._require_ready()
        if not ALLOWED_RESOURCE_URI.match(uri):
            raise ResourceNotAllowed(f"Resource {uri!r} is not an allowlisted catalogue resource")
        if not self.supports_resources():
            raise McpProtocolError("Server does not advertise the resources capability")
        result, _, raw, _ = await self._request("resources/read", {"uri": uri})
        contents = result.get("contents")
        if not isinstance(contents, list) or not contents or not isinstance(contents[0], dict):
            raise McpProtocolError("resources/read returned no contents")
        first = contents[0]
        text = first.get("text")
        if first.get("uri") != uri or not isinstance(text, str):
            raise McpProtocolError("resources/read returned unexpected content")
        return ResourceContent(
            uri=uri,
            mime_type=str(first.get("mimeType") or ""),
            text=text,
            raw_response=raw,
            content_sha256=hashlib.sha256(raw).hexdigest(),
            retrieved_at=datetime.now(UTC).isoformat(timespec="milliseconds"),
        )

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
    ) -> tuple[dict[str, Any], int, bytes, str]:
        message_id = self._next_id
        self._next_id += 1
        body = json.dumps(
            {"jsonrpc": "2.0", "id": message_id, "method": method, "params": params},
            ensure_ascii=False,
        ).encode()
        response = await self._post(body)
        if response.status_code != 200:
            raise McpProtocolError(f"{method} returned HTTP {response.status_code}")
        if session := response.headers.get("mcp-session-id"):
            self._session_id = session
        content_type = response.headers.get("content-type", "")
        message = decode_message(response.content, content_type, message_id)
        if "error" in message:
            err = message["error"] if isinstance(message["error"], dict) else {}
            raise McpProtocolError(
                f"{method} JSON-RPC error {err.get('code')}: {err.get('message')}"
            )
        result = message.get("result")
        if not isinstance(result, dict):
            raise McpProtocolError(f"{method} response has no result object")
        return result, message_id, response.content, content_type

    async def _read_limited(self, response: httpx2.Response) -> bytes:
        """Read the body while streaming, aborting as soon as it exceeds the size limit."""
        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > self._max_response_bytes:
            raise McpProtocolError(f"Response exceeds {self._max_response_bytes} bytes")
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > self._max_response_bytes:
                raise McpProtocolError(f"Response exceeds {self._max_response_bytes} bytes")
            chunks.append(chunk)
        return b"".join(chunks)

    async def _post(self, body: bytes) -> _RawResponse:
        """POST with bounded exponential backoff. Safe because every allowed tool is read-only."""
        attempt = 0
        while True:
            try:
                async with self._http.stream(
                    "POST", self._url, content=body, headers=self._headers()
                ) as response:
                    if response.status_code not in RETRYABLE_STATUS:
                        content = await self._read_limited(response)
                        return _RawResponse(response.status_code, response.headers, content)
                    status, retry_after = response.status_code, self._retry_after(response)
            except (httpx2.TimeoutException, httpx2.TransportError) as exc:
                if attempt >= self._max_retries:
                    raise McpTransportError(f"MCP request failed: {type(exc).__name__}") from exc
                delay = self._backoff * (2**attempt)
            else:
                if attempt >= self._max_retries:
                    raise McpTransportError(f"MCP endpoint returned HTTP {status} after retries")
                delay = retry_after or self._backoff * (2**attempt)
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
