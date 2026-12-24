"""Offline MCP client tests replaying real exchanges captured by scripts/smoke_mcp.py."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import httpx2
import pytest

from backend.providers.visvarupa_mcp import (
    McpProtocolError,
    McpTransportError,
    SchemaDriftError,
    ToolArgumentsInvalid,
    ToolDefinition,
    ToolNotAllowed,
    VisvarupaClient,
    load_pinned_tools,
)

URL = "https://visvarupa.pages.dev/api/mcp"
CAPTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "mcp" / "live_capture.json").read_text(encoding="utf-8")
)


def _key(req: dict) -> str:
    if req.get("method") == "tools/call":
        p = req["params"]
        return "tools/call:" + p["name"] + ":" + json.dumps(p["arguments"], sort_keys=True)
    return req.get("method", "")


RECORDED = {_key(x["request"]): x for x in CAPTURE["exchanges"]}


class Replay:
    """MockTransport handler: serves recorded live responses, re-stamped with the new request id."""

    def __init__(self, overrides=None):
        self.requests: list[httpx2.Request] = []
        self.overrides = overrides or {}

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        body = json.loads(request.content)
        key = _key(body)
        if key in self.overrides:
            return self.overrides[key](request, body)
        rec = RECORDED[key]
        if "id" not in body:
            return httpx2.Response(rec["status"])
        msg = json.loads(rec["body"])
        msg["id"] = body["id"]
        return httpx2.Response(rec["status"], json=msg)

    def bodies(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests]


def make_client(replay: Replay, **kwargs) -> tuple[VisvarupaClient, list[float]]:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(replay))
    client = VisvarupaClient(URL, http_client=http, sleep=fake_sleep, **kwargs)
    return client, sleeps


def recorded_message(key: str) -> dict:
    return json.loads(RECORDED[key]["body"])


VERSE_KEY = 'tools/call:get_verse:{"locus": "bg:2.47"}'


async def test_connect_negotiates_protocol_and_matches_pin():
    replay = Replay()
    client, _ = make_client(replay)
    await client.connect()
    assert client.protocol_version == "2025-11-25"
    assert set(client.live_tools) == set(client.allowed_tools())
    assert client.drift_warnings == []
    methods = [b.get("method") for b in replay.bodies()]
    assert methods == ["initialize", "notifications/initialized", "tools/list"]
    last = replay.requests[-1].headers
    assert last["MCP-Protocol-Version"] == "2025-11-25"
    assert last["User-Agent"].startswith("visvarupa-studio/")  # default UA gets 403 (06 A4)


async def test_get_verse_returns_structured_content_and_exact_raw_bytes():
    client, _ = make_client(Replay())
    await client.connect()
    result = await client.call_tool("get_verse", {"locus": "bg:2.47"})
    assert not result.is_error
    assert result.structured["locus"] == "bg:2.47"
    assert result.structured["english"]["alignment"] == "verse"
    assert result.structured["english_section"]["alignment"] == "section"
    assert "bg:2.47" in result.text
    assert result.content_sha256 == hashlib.sha256(result.raw_response).hexdigest()


async def test_tool_level_error_is_surfaced_not_raised():
    client, _ = make_client(Replay())
    await client.connect()
    result = await client.call_tool("get_verse", {"locus": "bg:99.99"})
    assert result.is_error
    assert result.structured["hints"]


@pytest.mark.parametrize(
    ("name", "args", "error"),
    [
        ("delete_everything", {}, ToolNotAllowed),
        ("get_verse", {"locus": "bg:2.47", "bogus": 1}, ToolArgumentsInvalid),  # 06 A3
        ("search_canon", {"query": "karma", "limit": 51}, ToolArgumentsInvalid),
        ("get_entity_network", {}, ToolArgumentsInvalid),
        ("get_verse", ["bg:2.47"], ToolArgumentsInvalid),
        ("get_verse", {"locus": "x" * 5000}, ToolArgumentsInvalid),
    ],
)
async def test_invalid_calls_rejected_before_any_network_request(name, args, error):
    replay = Replay()
    client, _ = make_client(replay)
    await client.connect()
    sent = len(replay.requests)
    with pytest.raises(error):
        await client.call_tool(name, args)
    assert len(replay.requests) == sent


async def test_sse_response_is_parsed():
    def sse(request, body):
        msg = recorded_message(VERSE_KEY)
        msg["id"] = body["id"]
        noise = {"jsonrpc": "2.0", "method": "notifications/message", "params": {}}
        text = f"event: message\ndata: {json.dumps(noise)}\n\ndata: {json.dumps(msg)}\n\n"
        return httpx2.Response(200, text=text, headers={"content-type": "text/event-stream"})

    client, _ = make_client(Replay({VERSE_KEY: sse}))
    await client.connect()
    result = await client.call_tool("get_verse", {"locus": "bg:2.47"})
    assert result.structured["locus"] == "bg:2.47"


async def test_retries_429_honouring_retry_after_then_succeeds():
    attempts = {"n": 0}

    def flaky(request, body):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx2.Response(429, headers={"retry-after": "2"})
        msg = recorded_message(VERSE_KEY)
        msg["id"] = body["id"]
        return httpx2.Response(200, json=msg)

    client, sleeps = make_client(Replay({VERSE_KEY: flaky}))
    await client.connect()
    result = await client.call_tool("get_verse", {"locus": "bg:2.47"})
    assert not result.is_error
    assert sleeps == [2.0]


async def test_persistent_5xx_gives_up_after_bounded_retries():
    replay = Replay({VERSE_KEY: lambda r, b: httpx2.Response(503)})
    client, sleeps = make_client(replay, max_retries=2)
    await client.connect()
    with pytest.raises(McpTransportError):
        await client.call_tool("get_verse", {"locus": "bg:2.47"})
    assert sleeps == [0.5, 1.0]


async def test_timeout_is_retried_then_raises():
    def boom(request, body):
        raise httpx2.ReadTimeout("slow", request=request)

    client, sleeps = make_client(Replay({VERSE_KEY: boom}), max_retries=1)
    await client.connect()
    with pytest.raises(McpTransportError):
        await client.call_tool("get_verse", {"locus": "bg:2.47"})
    assert len(sleeps) == 1


async def test_client_error_is_not_retried():
    client, sleeps = make_client(Replay({VERSE_KEY: lambda r, b: httpx2.Response(403)}))
    await client.connect()
    with pytest.raises(McpProtocolError, match="403"):
        await client.call_tool("get_verse", {"locus": "bg:2.47"})
    assert sleeps == []


@pytest.mark.parametrize(
    "respond",
    [
        lambda r, b: httpx2.Response(200, text="<html>", headers={"content-type": "text/html"}),
        lambda r, b: httpx2.Response(
            200, text="{not json", headers={"content-type": "application/json"}
        ),
        lambda r, b: httpx2.Response(
            200, json={"jsonrpc": "2.0", "id": b["id"] + 99, "result": {}}
        ),
        lambda r, b: httpx2.Response(200, json={"jsonrpc": "2.0", "id": b["id"], "result": {}}),
        lambda r, b: httpx2.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": b["id"],
                "error": {"code": -32602, "message": "Unknown tool"},
            },
        ),
    ],
    ids=["html", "bad-json", "wrong-id", "no-content", "jsonrpc-error"],
)
async def test_malformed_responses_raise_protocol_error(respond):
    client, _ = make_client(Replay({VERSE_KEY: respond}))
    await client.connect()
    with pytest.raises(McpProtocolError):
        await client.call_tool("get_verse", {"locus": "bg:2.47"})


async def test_unsupported_protocol_version_rejected():
    def old(request, body):
        msg = recorded_message("initialize")
        msg["id"] = body["id"]
        msg["result"]["protocolVersion"] = "2023-01-01"
        return httpx2.Response(200, json=msg)

    client, _ = make_client(Replay({"initialize": old}))
    with pytest.raises(McpProtocolError, match="unsupported protocol"):
        await client.connect()


def _pinned_with(name: str, **changes) -> dict[str, ToolDefinition]:
    pinned = load_pinned_tools()
    wire = copy.deepcopy(pinned[name].to_wire())
    wire.update(changes)
    pinned[name] = ToolDefinition.from_wire(wire)
    return pinned


async def test_schema_drift_fails_closed():
    schema = copy.deepcopy(load_pinned_tools()["get_verse"].input_schema)
    schema["properties"]["translation"] = {"type": "string"}
    client, _ = make_client(Replay(), pinned_tools=_pinned_with("get_verse", inputSchema=schema))
    with pytest.raises(SchemaDriftError, match="get_verse: input schema changed"):
        await client.connect()


async def test_tool_losing_read_only_hint_fails_closed():
    def not_read_only(request, body):
        msg = recorded_message("tools/list")
        msg["id"] = body["id"]
        for tool in msg["result"]["tools"]:
            if tool["name"] == "search_canon":
                tool["annotations"]["readOnlyHint"] = False
        return httpx2.Response(200, json=msg)

    client, _ = make_client(Replay({"tools/list": not_read_only}))
    with pytest.raises(SchemaDriftError, match="readOnlyHint"):
        await client.connect()


async def test_description_drift_warns_and_llm_sees_pinned_description():
    pinned = _pinned_with("get_verse", description="Reviewed pinned description")
    client, _ = make_client(Replay(), pinned_tools=pinned)
    await client.connect()
    assert any("get_verse: description changed" in w for w in client.drift_warnings)
    defs = {d["function"]["name"]: d["function"] for d in client.function_definitions()}
    assert defs["get_verse"]["description"] == "Reviewed pinned description"
    assert defs["get_verse"]["parameters"]["additionalProperties"] is False
    assert len(defs) == 6


@pytest.mark.live
async def test_live_endpoint_matches_pin_and_returns_verse():
    """Run with: uv run pytest -m live"""
    async with VisvarupaClient(URL) as client:
        result = await client.call_tool("get_verse", {"locus": "bg:2.47"})
    assert result.structured["english"]["alignment"] == "verse"
