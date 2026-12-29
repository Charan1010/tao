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
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from backend.core.config import Settings
from backend.workflows import recorded_replay as replay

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


@dataclass(frozen=True)
class PublicSample:
    question: str
    data: dict
    media: dict[str, tuple[Path, str]]


def _text(value: object, limit: int = 500) -> str:
    return value[:limit] if isinstance(value, str) else ""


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
    objectives = [_text(row.get("objective")) for row in plan.get("research_questions", [])[:8]]
    sources = [
        {"work": _text(row.get("work"), 120), "locus": _text(row.get("locus"), 80)}
        for row in evidence.get("evidence", [])[:8]
    ]
    scenes = [
        {
            "purpose": _text(row.get("purpose"), 240),
            "narration": _text(row.get("narration")),
        }
        for row in script.get("story_beats", [])[:12]
    ]
    media_file("M5", "narration_master", "narration", {"audio/wav"})
    media_file("M7", "video", "reel", {"video/mp4"})
    # Only selected, review-ready stills; never expose generation attempts.
    for row in assets.get("assets", []):
        aid = row.get("asset_id", "")
        if row.get("status") not in {"ready_for_review", "selected"}:
            continue
        if not re.fullmatch(r"A[0-9]{1,6}", aid):
            continue
        public_role = f"image-{len(media) - 1}"
        media_file("M6", f"asset_{aid}", public_role, {"image/png", "image/jpeg"})
        if len(media) >= 5:
            break
    return PublicSample(
        question,
        {
            "question": question,
            "title": _text(script.get("title"), 160),
            "objectives": objectives,
            "sources": sources,
            "scenes": scenes,
            "shot_count": len(storyboard.get("shots", [])),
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
