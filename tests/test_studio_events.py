from __future__ import annotations

import asyncio
import hashlib
import io
import json
import struct
import wave
from uuid import uuid4

import pytest

from backend.core.models import JobMode
from backend.providers.visvarupa_mcp import ToolCallResult
from backend.storage.workflow_state import LocalStateStore, StateConflict
from backend.workflows.contracts import Stage
from backend.workflows.events import source_projection
from backend.workflows.offline_replay import CAPTURE
from backend.workflows.waveform import waveform
from tests.test_workflow_state import make, manifest_for, owner, reserve


async def test_events_persist_cursor_and_reject_stale_claim(tmp_path):
    c = make(tmp_path)
    state = await reserve(c, owner())
    eid, rev, rid, claim = state.episode_id, state.revision, state.active_run_id, uuid4()
    with pytest.raises(StateConflict):
        await c.state.append_event(eid, rev, rid, claim, Stage.M0, "stage_started", {})
    state = await c.claim(eid, rev, rid, JobMode.DRAFT, claim)
    seq = await asyncio.gather(
        *[
            LocalStateStore(tmp_path).append_event(
                eid, rev, rid, claim, Stage.M0, "stage_started", {}
            )
            for _ in range(8)
        ]
    )
    assert sorted(x.sequence for x in seq) == list(range(1, 9))
    new = LocalStateStore(tmp_path)
    assert [e.sequence for e in await new.list_events(eid, after=3, limit=2)] == [4, 5]
    await c.publish_stage(await manifest_for(c, state, Stage.M0), claim)
    with pytest.raises(StateConflict):
        await new.append_event(eid, rev, rid, claim, Stage.M0, "stage_started", {})
    assert (
        await new.append_event(eid, rev, rid, claim, Stage.M1, "stage_started", {})
    ).sequence == 9


@pytest.mark.parametrize("corpus", ["vedas", "yoga"])
def test_graph_edges_match_actual_recorded_tool_data(corpus):
    for call in CAPTURE[corpus]["calls"]:
        if call["name"] not in {"get_verse", "get_entity_network"}:
            continue
        raw = call["raw"].encode()
        result = json.loads(raw)["result"]
        data = result["structuredContent"]
        p = source_projection(
            ToolCallResult(
                call["name"],
                call["arguments"],
                0,
                False,
                "",
                data,
                raw,
                "application/json",
                hashlib.sha256(raw).hexdigest(),
                call["retrieved_at"],
                1,
            ),
            "R01",
        )
        assert p["nodes"] and p["edges"]
        assert all(
            e["source"] in {x["id"] for x in p["nodes"]}
            and e["target"] in {x["id"] for x in p["nodes"]}
            for e in p["edges"]
        )
        if call["name"] == "get_entity_network":
            expected = set()
            for edge in data["connections"]:
                root, other = data["id"], edge["other"]["id"]
                start, end = (other, root) if edge["direction"] == "incoming" else (root, other)
                expected.add((start, end, edge["predicate"], edge.get("locus")))
            assert all(
                (e["source"], e["target"], e["predicate"], e["locus"]) in expected and e["directed"]
                for e in p["edges"]
            )
        else:
            assert all(not e["directed"] for e in p["edges"])
            assert p["locus"] == data["locus"]


def test_waveform_exact_peaks_and_duration():
    stream = io.BytesIO()
    with wave.open(stream, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(4)
        file.writeframes(struct.pack("<hhhh", 0, 16384, -32768, 0))
    result = waveform(stream.getvalue(), bins=2)
    assert result["peaks"] == [0.5, 1.0] and result["duration_seconds"] == 1
