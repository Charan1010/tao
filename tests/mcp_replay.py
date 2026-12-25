"""Replay helpers serving real exchanges captured by scripts/smoke_mcp.py."""

from __future__ import annotations

import json
from pathlib import Path

import httpx2

from backend.providers.visvarupa_mcp import VisvarupaClient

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
_NETWORK_3 = "tools/call:get_entity_network:" + json.dumps(
    {"entity_id": "gita:concept/nishkama-karma", "limit": 3}, sort_keys=True
)
_NETWORK_5 = "tools/call:get_entity_network:" + json.dumps(
    {"entity_id": "gita:concept/nishkama-karma", "limit": 5}, sort_keys=True
)
if _NETWORK_3 in RECORDED and _NETWORK_5 not in RECORDED:
    RECORDED[_NETWORK_5] = RECORDED[_NETWORK_3]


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
