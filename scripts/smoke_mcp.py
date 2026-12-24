"""Live, free, read-only Visvarupa MCP smoke test (M1 / gate G2). No Azure, no keys.

uv run python scripts/smoke_mcp.py                      # initialize, tools/list, get_verse
uv run python scripts/smoke_mcp.py --save-fixtures      # also capture raw replay fixtures
uv run python scripts/smoke_mcp.py --write-pin          # re-pin reviewed tool definitions
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.core.config import DEFAULT_MCP_URL  # noqa: E402
from backend.providers.visvarupa_mcp import (  # noqa: E402
    ALLOWED_TOOLS,
    PIN_PATH,
    VisvarupaClient,
)

FIXTURE_PATH = ROOT / "tests" / "fixtures" / "mcp" / "live_capture.json"
FIXTURE_CALLS: list[tuple[str, dict]] = [
    ("get_verse", {"locus": "bg:2.47"}),
    ("get_verse", {"locus": "bg:99.99"}),
    ("search_canon", {"query": "karma", "text": "bhagavad-gita", "limit": 3}),
    ("get_entity_network", {"entity_id": "gita:concept/nishkama-karma", "limit": 3}),
]


async def run(url: str, save_fixtures: bool, write_pin: bool) -> int:
    captured: list[dict] = []

    async def record(response: httpx2.Response) -> None:
        await response.aread()
        captured.append(
            {
                "request": json.loads(response.request.content.decode("utf-8")),
                "status": response.status_code,
                "content_type": response.headers.get("content-type", ""),
                "body": response.content.decode("utf-8"),
            }
        )

    http = httpx2.AsyncClient(timeout=30, event_hooks={"response": [record]})
    client = VisvarupaClient(url, http_client=http, enforce_pin=not write_pin)
    try:
        t0 = time.perf_counter()
        await client.connect()
        print(f"initialize + tools/list OK in {int((time.perf_counter() - t0) * 1000)} ms")
        print(f"  protocol: {client.protocol_version}")
        print(f"  server:   {client.server_info.get('name')} {client.server_info.get('version')}")
        print(f"  tools:    {sorted(client.live_tools)}")
        for warning in client.drift_warnings:
            print(f"  WARNING:  {warning}")
        missing = ALLOWED_TOOLS - client.live_tools.keys()
        if missing:
            print(f"FAIL: allowlisted tools missing: {sorted(missing)}")
            return 1

        calls = FIXTURE_CALLS if save_fixtures else FIXTURE_CALLS[:1]
        for name, args in calls:
            result = await client.call_tool(name, args)
            print(
                f"{name}({args}) -> isError={result.is_error} {result.latency_ms} ms "
                f"structured={result.structured is not None} sha256={result.content_sha256[:12]}"
            )

        verse = (await client.call_tool("get_verse", {"locus": "bg:2.47"})).structured or {}
        english = verse.get("english") or {}
        ok = (
            verse.get("locus") == "bg:2.47"
            and bool((verse.get("sanskrit") or {}).get("devanagari"))
            and english.get("alignment") == "verse"
            and bool(english.get("translator"))
        )
        print(
            f"  bg:2.47 translator={english.get('translator')!r} "
            f"alignment={english.get('alignment')!r} licence={english.get('licence')!r}"
        )
        print("PASS" if ok else "FAIL: get_verse(bg:2.47) structure unexpected")

        if write_pin:
            pinned = {
                "captured_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "endpoint": url,
                "protocol_version": client.protocol_version,
                "note": "Reviewed snapshot. Re-pin only after a human reviews the diff (06 B2).",
                "tools": [client.live_tools[n].to_wire() for n in sorted(ALLOWED_TOOLS)],
            }
            PIN_PATH.write_text(
                json.dumps(pinned, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(f"Pinned tool snapshot written to {PIN_PATH.relative_to(ROOT)}")
        if save_fixtures:
            FIXTURE_PATH.parent.mkdir(parents=True, exist_ok=True)
            FIXTURE_PATH.write_text(
                json.dumps(
                    {
                        "captured_at": datetime.now(UTC).isoformat(timespec="seconds"),
                        "endpoint": url,
                        "exchanges": captured,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            print(
                f"Fixtures written to {FIXTURE_PATH.relative_to(ROOT)} ({len(captured)} exchanges)"
            )
        return 0 if ok else 1
    finally:
        await client.close()
        await http.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=DEFAULT_MCP_URL)
    parser.add_argument("--save-fixtures", action="store_true")
    parser.add_argument("--write-pin", action="store_true")
    ns = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    return asyncio.run(run(ns.url, ns.save_fixtures, ns.write_pin))


if __name__ == "__main__":
    sys.exit(main())
