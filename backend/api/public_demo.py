"""Read-only, credential-free public showcase of the pinned recorded examples.

No episode or job APIs, user-supplied blob names, provider clients or Azure adapters
are constructed here. Only an explicit projection and selected media are exposed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import tempfile
import wave
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from backend.core.config import Settings
from backend.providers.visvarupa_mcp import ToolCallResult
from backend.workflows import recorded_replay as replay
from backend.workflows.events import source_projection
from backend.workflows.waveform import waveform

log = logging.getLogger(__name__)
PUBLIC_PATHS = (
    "/",
    "/public-demo/config",
    "/public-demo/data",
    "/public-demo/media",
    "/public-demo/script.js",
    "/public-demo/style.css",
)
SAMPLE_NAMES = ("gita", "katha")
STATIC = Path(__file__).with_name("public_demo_assets")
HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "media-src 'self'; connect-src 'self'; base-uri 'none'; "
        "object-src 'none'; frame-ancestors 'none'; form-action 'none'"
    ),
}
MEDIA_TYPES = {"video/mp4", "audio/wav", "image/png", "image/jpeg"}
MAX_MEDIA_BYTES = 200 * 1024 * 1024
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_SELECTED_IMAGES = 24
MAX_PUBLIC_IMAGE_BYTES = 12 * 1024 * 1024
MAX_PUBLIC_IMAGE_TOTAL_BYTES = 96 * 1024 * 1024


@dataclass(frozen=True)
class PublicSample:
    question: str
    data: dict
    media: dict[str, tuple[Path, str]]


def _text(value: object, limit: int = 500) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _rows(value: object, limit: int) -> list[dict]:
    return (
        [row for row in value[:limit] if isinstance(row, dict)] if isinstance(value, list) else []
    )


def _public_research(plan: dict, transcript: dict, index: dict, read_receipt) -> list[dict]:
    """Only graph projections from pinned, successful recorded source responses.

    Raw messages, arguments, identifiers, timings, receipts and paths never enter
    the public payload. Graph IDs are local to each objective. Caps ensure that
    even the largest source response cannot expand the public representation.
    """
    receipts = {
        row.get("receipt_id"): row
        for row in _rows(index.get("receipts"), 128)
        if isinstance(row.get("receipt_id"), str)
    }
    reports = {
        row.get("question_id"): row
        for row in _rows(transcript.get("question_reports"), 8)
        if isinstance(row.get("question_id"), str)
    }
    result = []
    remaining = 32
    for objective in _rows(plan.get("research_questions"), 8):
        qid = objective.get("id")
        report = reports.get(qid, {}) if isinstance(qid, str) else {}
        nodes: dict[str, str] = {}
        events = []
        for call in _rows(report.get("tool_calls"), 32):
            rid = call.get("receipt_id")
            if remaining <= 0 or not isinstance(rid, str) or not re.fullmatch(r"R[0-9]{1,6}", rid):
                continue
            receipt = receipts.get(rid, {})
            tool = receipt.get("tool_name")
            if tool not in {"get_entity_network", "get_verse"} or receipt.get("is_tool_error"):
                continue
            raw = read_receipt(rid)
            if raw is None:
                continue
            response = (
                raw.get("result", {}).get("structuredContent")
                if isinstance(raw.get("result"), dict)
                else None
            )
            if not isinstance(response, dict):
                continue
            projection = source_projection(
                ToolCallResult(
                    tool_name=tool,
                    arguments={},
                    mcp_message_id=0,
                    is_error=False,
                    text="",
                    structured=response,
                    raw_response=b"",
                    content_type="application/json",
                    content_sha256="",
                    retrieved_at="",
                    latency_ms=0,
                ),
                "",
            )
            public_nodes = []
            for node in projection["nodes"][:32]:
                key = node["id"]
                if key not in nodes:
                    if len(nodes) >= 80:
                        continue
                    nodes[key] = f"n{len(nodes) + 1}"
                public_nodes.append(
                    {
                        "id": nodes[key],
                        "label": _text(node.get("label"), 100),
                        "kind": "verse" if node.get("kind") == "verse" else "entity",
                    }
                )
            edges = [
                {
                    "source": nodes[edge["source"]],
                    "target": nodes[edge["target"]],
                    "predicate": _text(edge.get("predicate"), 80),
                }
                for edge in projection["edges"][:40]
                if edge["source"] in nodes and edge["target"] in nodes
            ]
            event = {"tool": tool, "nodes": public_nodes, "edges": edges}
            # Present verse text only when source metadata supplies attribution and licence.
            if "verse_preview" in projection:
                verse = projection["verse_preview"]
                event["verse"] = {
                    "locus": _text(projection.get("locus"), 80),
                    "text": _text(verse.get("text"), 600),
                    "language": _text(verse.get("language"), 20),
                    "attribution": _text(verse.get("attribution"), 120),
                    "licence": _text(verse.get("licence"), 120),
                }
            if public_nodes or edges or "verse" in event:
                events.append(event)
                remaining -= 1
        result.append({"events": events})
    return result


def _public_quotes(value: object) -> list[dict]:
    """Attributed exact excerpts only; no source URLs, raw evidence IDs or metadata."""
    if not isinstance(value, dict):
        return []
    result = []
    for text_key, attribution_key, licence_key, language in (
        ("original_text", "original_text_source", "original_text_license", "Sanskrit"),
        ("english_excerpt", "translator", "translation_license", "English"),
    ):
        text = _text(value.get(text_key), 600)
        author = _text(value.get(attribution_key), 120)
        licence = _text(value.get(licence_key), 120)
        if text and author and licence:
            result.append(
                {
                    "text": text,
                    "language": language,
                    "attribution": author,
                    "licence": licence,
                    "locus": _text(value.get("locus"), 80),
                }
            )
    return result


def _load_sample(archive: ZipFile, directory: Path, name: str, episode: dict) -> PublicSample:
    question = replay.QUESTIONS[name]
    if episode["question"] != question:
        raise ValueError("Recorded demo question differs from approved sample")
    stages = episode["stages"]

    def entry(stage: str, role: str, kinds: set[str], limit: int) -> dict:
        item = stages[stage][role]
        if (
            not item["file"].startswith(f"{name}/{stage}/{role}.")
            or item["content_type"] not in kinds
            or not 0 < item["size"] <= limit
        ):
            raise ValueError("Recorded artifact outside public allowlist")
        return item

    def document(stage: str, role: str) -> dict:
        item = entry(stage, role, {"application/json"}, MAX_JSON_BYTES)
        return json.loads(replay.read_asset(archive, item))

    media: dict[str, tuple[Path, str]] = {}

    def media_file(stage: str, role: str, public_role: str, kinds: set[str]) -> None:
        item = entry(stage, role, kinds, MAX_MEDIA_BYTES)
        raw = replay.read_asset(archive, item)
        target = directory / f"{name}-{public_role}"
        target.write_bytes(raw)
        media[public_role] = (target, item["content_type"])

    plan = document("M2", "plan")
    evidence = document("M2", "evidence")
    script = document("M3", "script")
    storyboard = document("M4", "storyboard")
    assets = document("M6", "asset_manifest")
    # Raw provenance, transcripts, MCP receipts, prompts and storage paths
    # never become a public response. Present only a few readable fields.
    objectives = [_text(row.get("objective")) for row in _rows(plan.get("research_questions"), 8)]
    graph = []
    if "transcript" in stages["M2"] and "receipt_index" in stages["M2"]:

        def receipt_doc(rid):
            role = "receipt_" + rid
            return document("M2", role) if role in stages["M2"] else None

        graph = _public_research(
            plan, document("M2", "transcript"), document("M2", "receipt_index"), receipt_doc
        )
    sources = [
        {"work": _text(row.get("work"), 120), "locus": _text(row.get("locus"), 80)}
        for row in _rows(evidence.get("evidence"), 8)
    ]
    scenes = [
        {
            "purpose": _text(row.get("purpose"), 240),
            "narration": _text(row.get("narration")),
            "quotes": _public_quotes(row.get("hydrated_quote")),
        }
        for row in _rows(script.get("story_beats"), 12)
    ]
    media_file("M5", "narration_master", "narration", {"audio/wav"})
    media_file("M7", "video", "reel", {"video/mp4"})
    # Only selected, review-ready stills; never expose generation attempts.
    image_roles = {}
    image_total = 0
    for row in _rows(assets.get("assets"), 64):
        aid = row.get("asset_id", "")
        if row.get("status") not in {"ready_for_review", "selected"}:
            continue
        if not isinstance(aid, str) or not re.fullmatch(r"A[0-9]{1,6}", aid):
            continue
        if aid in image_roles:
            continue
        if len(image_roles) >= MAX_SELECTED_IMAGES:
            break
        role = f"asset_{aid}"
        kinds = {"image/png", "image/jpeg"}
        item = entry("M6", role, kinds, MAX_MEDIA_BYTES)
        if (
            item["size"] > MAX_PUBLIC_IMAGE_BYTES
            or image_total + item["size"] > MAX_PUBLIC_IMAGE_TOTAL_BYTES
        ):
            continue
        public_role = f"image-{len(image_roles) + 1}"
        media_file("M6", role, public_role, kinds)
        image_roles[aid] = public_role
        image_total += item["size"]

    def project_shots(value):
        shots = []
        for row in _rows(value, 24):
            aid = row.get("asset_id")
            overlay = row.get("verse_overlay")
            source = overlay.get("source") if isinstance(overlay, dict) else None
            shots.append(
                {
                    "framing": _text(row.get("framing"), 240),
                    "motion": _text(row.get("motion"), 80),
                    "transition": _text(row.get("transition"), 80),
                    "narration": _text(row.get("narration_text_exact"), 500),
                    "verse_locus": _text(source.get("locus"), 80)
                    if isinstance(source, dict)
                    else "",
                    "verse_card": row.get("visual_role") == "verse_card",
                    "quotes": _public_quotes(source),
                    "image": image_roles.get(aid) if isinstance(aid, str) else None,
                }
            )
        return shots

    shots = project_shots(storyboard.get("shots"))
    visual_shots = shots
    if "shot_manifest" in stages["M6"]:
        visual_shots = project_shots(document("M6", "shot_manifest").get("shots")) or shots
    peaks = []
    try:
        peaks = waveform(media["narration"][0].read_bytes(), bins=180)["peaks"]
    except (ValueError, EOFError, OSError, wave.Error):
        # Legacy sample or invalid test WAV: still show the actual player, never
        # invent a waveform. The public media integrity checks already passed.
        pass
    return PublicSample(
        question,
        {
            "question": question,
            "title": _text(script.get("title"), 160),
            "objectives": objectives,
            "sources": sources,
            "scenes": scenes,
            "shot_count": len(_rows(storyboard.get("shots"), 24)),
            "shots": shots,
            "visual_shots": visual_shots,
            "research": graph,
            "waveform": peaks,
            "images": [key for key in media if key.startswith("image-")],
        },
        media,
    )


def _load_samples(directory: Path) -> dict[str, PublicSample]:
    """Extract only pinned media and an explicitly redacted, finite presentation."""
    with ZipFile(replay.PACK) as archive:
        manifest = replay.pack_manifest(archive)
        return {
            name: _load_sample(archive, directory, name, manifest["episodes"][name])
            for name in SAMPLE_NAMES
        }


def create_public_app(settings: Settings) -> FastAPI:
    """A separate routing table: not a read-only wrapper around the private app."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with tempfile.TemporaryDirectory(prefix="tao-public-media-") as tmp:
            app.state.samples = None
            try:
                app.state.samples = await asyncio.to_thread(_load_samples, Path(tmp))
            except Exception:
                log.error("Pinned public replay unavailable; demo stays closed")
            yield

    app = FastAPI(
        title="Tao Public Demo", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method not in {"GET", "HEAD"}:
            return JSONResponse(
                {"detail": "Public demo is read-only"}, status_code=405, headers=HEADERS
            )
        if request.url.path not in PUBLIC_PATHS:
            return JSONResponse({"detail": "Not found"}, status_code=404, headers=HEADERS)
        if not settings.studio_serving_enabled or not request.app.state.samples:
            return JSONResponse(
                {"detail": "Public demo unavailable"}, status_code=503, headers=HEADERS
            )
        response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    def sample(request: Request, keys: set[str]) -> PublicSample:
        if set(request.query_params) != keys or len(request.query_params.multi_items()) != len(
            keys
        ):
            raise HTTPException(404, "Unknown demo selection")
        name = request.query_params.get("sample", "")
        if name not in SAMPLE_NAMES:
            raise HTTPException(404, "Unknown demo selection")
        return request.app.state.samples[name]

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def page():
        return FileResponse(STATIC / "index.html", media_type="text/html")

    @app.api_route("/public-demo/script.js", methods=["GET", "HEAD"], include_in_schema=False)
    async def script():
        return FileResponse(STATIC / "demo.js", media_type="text/javascript")

    @app.api_route("/public-demo/style.css", methods=["GET", "HEAD"], include_in_schema=False)
    async def style():
        return FileResponse(STATIC / "demo.css", media_type="text/css")

    @app.api_route("/public-demo/config", methods=["GET", "HEAD"])
    async def config(request: Request):
        if request.query_params:
            raise HTTPException(404, "Unknown demo selection")
        return {
            "mode": "public-demo",
            "read_only": True,
            "samples": [
                {"id": key, "question": item.question}
                for key, item in request.app.state.samples.items()
            ],
        }

    @app.api_route("/public-demo/data", methods=["GET", "HEAD"])
    async def data(request: Request):
        return sample(request, {"sample"}).data

    @app.api_route("/public-demo/media", methods=["GET", "HEAD"])
    async def media(request: Request):
        selected = sample(request, {"sample", "role"})
        item = selected.media.get(request.query_params["role"])
        if not item or item[1] not in MEDIA_TYPES:
            raise HTTPException(404, "Unknown demo media")
        # Single byte ranges are sufficient for media seeking and avoid multipart
        # amplification. FileResponse validates the requested bounds.
        requested = request.headers.get("range")
        if requested and not re.fullmatch(
            r"bytes=(?:[0-9]{1,15}-[0-9]{0,15}|-[0-9]{1,15})", requested
        ):
            raise HTTPException(416, "Unsupported media range")
        return FileResponse(item[0], media_type=item[1])

    return app
