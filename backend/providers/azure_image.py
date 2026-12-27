"""Azure FLUX.2-pro image adapter; no automatic retries after ambiguous submissions.

Azure docs describe URL or base64 results. The first owner-authorized smoke must verify
the deployed response schema. Unknown jobs/statuses fail closed and retain request ID.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import io
import time
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import httpx2 as httpx
from PIL import Image, ImageDraw

MAX_IMAGE_BYTES = 24 * 1024 * 1024
MAX_PIXELS = 4_000_000
FLUX_PATH = "/providers/blackforestlabs/v1/flux-2-pro"


class ImageFailed(RuntimeError):
    def __init__(self, message: str, *, request_id: str | None = None, uncertain: bool = False):
        super().__init__(message)
        self.request_id = request_id
        self.uncertain = uncertain
        self.submission_attempted = False


@dataclass(frozen=True)
class ReferenceImage:
    asset_id: str
    role: str
    data: bytes

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass(frozen=True)
class ImageRequest:
    asset_id: str
    prompt: str
    width: int
    height: int
    seed: int
    references: tuple[ReferenceImage, ...] = ()
    output_format: str = "png"

    def __post_init__(self) -> None:
        if (
            not self.prompt
            or not 64 <= self.width <= 2048
            or not 64 <= self.height <= 2048
            or self.width % 64
            or self.height % 64
            or self.width * self.height > MAX_PIXELS
            or len(self.references) > 3
            or sum(ref.role == "style" for ref in self.references) > 1
            or sum(ref.role != "style" for ref in self.references) > 2
            or self.output_format not in {"png", "jpeg"}
            or not 0 <= self.seed <= 2**31 - 1
        ):
            raise ImageFailed("Invalid bounded image request")
        for ref in self.references:
            validate_image(ref.data)

    def metadata(self) -> dict:
        return {
            "asset_id": self.asset_id,
            "prompt": self.prompt,
            "width": self.width,
            "height": self.height,
            "seed": self.seed,
            "output_format": self.output_format,
            "num_images": 1,
            "references": [
                {"asset_id": r.asset_id, "role": r.role, "sha256": r.sha256}
                for r in self.references
            ],
        }


@dataclass(frozen=True)
class ImageResult:
    data: bytes
    provider: str
    model: str
    request_id: str | None
    elapsed_seconds: float
    response_shape: str
    synthetic: bool = False
    usage: dict | None = None


class ImageProvider(Protocol):
    provider: str
    model: str

    async def generate(self, request: ImageRequest) -> ImageResult: ...


def validate_image(data: bytes, *, expected: tuple[int, int] | None = None) -> dict:
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ImageFailed("Empty or oversized image bytes")
    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            if w * h > MAX_PIXELS or min(w, h) < 64 or im.format not in {"PNG", "JPEG"}:
                raise ImageFailed("Unsupported image dimensions or format")
            fmt = im.format
            im.verify()
        with Image.open(io.BytesIO(data)) as im:
            im.load()  # verify alone may not detect a truncated decoded bitmap
            if im.getexif().get(274, 1) != 1:
                raise ImageFailed("Unexpected EXIF orientation")
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ImageFailed("Image cannot be decoded") from exc
    if expected and abs(w / h / (expected[0] / expected[1]) - 1) > 0.025:
        raise ImageFailed("Generated image aspect ratio differs from requested composition")
    if expected and (w < expected[0] * 0.9 or h < expected[1] * 0.9):
        raise ImageFailed("Generated image resolution is below requested size")
    return {
        "width": w,
        "height": h,
        "format": fmt,
        "mime": f"image/{fmt.lower()}",
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
    }


def normalize_flux_url(value: str) -> str:
    parts = urlsplit(value.strip())
    host = parts.hostname or ""
    if (
        parts.scheme != "https"
        or parts.username
        or parts.password
        or parts.fragment
        or parts.port not in (None, 443)
        or not host.endswith(
            (
                ".api.cognitive.microsoft.com",
                ".cognitiveservices.azure.com",
                ".services.ai.azure.com",
            )
        )
        or parts.path.rstrip("/") not in ("", FLUX_PATH)
        or parts.query not in ("", "api-version=preview")
    ):
        raise ImageFailed("AZURE_FLUX_URL must be a Foundry resource or FLUX.2-pro endpoint")
    return f"https://{host}{FLUX_PATH}?api-version=preview"


def _download_host_allowed(url: str) -> bool:
    p = urlsplit(url)
    host = p.hostname or ""
    return (
        p.scheme == "https"
        and not p.username
        and not p.password
        and not p.fragment
        and p.port in (None, 443)
        and host.endswith(
            (
                ".bfl.ai",
                ".blob.core.windows.net",
                ".core.windows.net",
                ".azureedge.net",
                ".cognitive.microsoft.com",
                ".services.ai.azure.com",
            )
        )
    )


def _image_payload(response: dict) -> tuple[str, str] | None:
    """Only known URL/base64 envelopes; never interpret arbitrary strings as images."""
    candidates = [response]
    if isinstance(response.get("data"), list) and len(response["data"]) == 1:
        if isinstance(response["data"][0], dict):
            candidates.append(response["data"][0])
    if isinstance(response.get("result"), dict):
        candidates.append(response["result"])
    if isinstance(response.get("images"), list) and len(response["images"]) == 1:
        if isinstance(response["images"][0], dict):
            candidates.append(response["images"][0])
    for row in candidates:
        for key in ("b64_json", "base64"):
            if isinstance(row.get(key), str):
                return "base64", row[key]
        for key in ("url", "sample"):
            if isinstance(row.get(key), str) and row[key].startswith("https://"):
                return "url", row[key]
    return None


class AzureFluxImageProvider:
    provider = "azure-flux"

    def __init__(
        self,
        *,
        url: str,
        model: str,
        api_key: str,
        authorize_paid: bool,
        client: httpx.AsyncClient | None = None,
    ):
        if not authorize_paid:
            raise ImageFailed("Paid image generation requires explicit authorization")
        if not api_key.strip() or not model.strip():
            raise ImageFailed("FLUX key and deployment name required")
        self.url = normalize_flux_url(url)
        self.model = model.strip()
        self._api_key = api_key
        self._client = client

    async def generate(self, request: ImageRequest) -> ImageResult:
        payload = {
            "model": self.model,
            "prompt": request.prompt,
            "width": request.width,
            "height": request.height,
            "output_format": request.output_format,
            "n": 1,
            "seed": request.seed,
        }
        for i, ref in enumerate(request.references):
            name = "input_image" if i == 0 else f"input_image_{i + 1}"
            payload[name] = base64.b64encode(ref.data).decode()
        client = self._client or httpx.AsyncClient(timeout=120, follow_redirects=False)
        start = time.monotonic()
        request_id = None
        try:
            try:
                response = await client.post(
                    self.url,
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                )
            except httpx.HTTPError as exc:
                raise ImageFailed(
                    "FLUX submit outcome unknown; do not auto-resubmit", uncertain=True
                ) from exc
            request_id = response.headers.get("x-request-id") or response.headers.get(
                "apim-request-id"
            )
            if response.status_code == 429:
                # Caller reports quota/scheduling. No hidden billed-request retries.
                retry = response.headers.get("retry-after", "")
                delay = f" (Retry-After {retry}s)" if retry.isdigit() else ""
                raise ImageFailed("FLUX rate limited" + delay, request_id=request_id)
            if response.status_code >= 500:
                raise ImageFailed(
                    f"FLUX HTTP {response.status_code}; outcome unknown",
                    request_id=request_id,
                    uncertain=True,
                )
            if not 200 <= response.status_code < 300:
                raise ImageFailed(f"FLUX HTTP {response.status_code}", request_id=request_id)
            try:
                body = response.json()
            except ValueError as exc:
                raise ImageFailed(
                    "Unrecognized FLUX JSON result", request_id=request_id, uncertain=True
                ) from exc
            if not isinstance(body, dict):
                raise ImageFailed(
                    "Unrecognized FLUX response", request_id=request_id, uncertain=True
                )
            raw_id = body.get("id")
            if isinstance(raw_id, str) and len(raw_id) <= 200:
                request_id = raw_id
            parsed = _image_payload(body)
            if parsed is None:
                # Never guess async endpoints or send credentials to a returned polling URL.
                raise ImageFailed(
                    "FLUX returned no recognized image result; inspect request ID "
                    "and deployed response contract",
                    request_id=request_id,
                    uncertain=True,
                )
            shape, content = parsed
            if shape == "base64":
                try:
                    if len(content) > MAX_IMAGE_BYTES * 4 // 3 + 8:
                        raise ImageFailed("Oversized FLUX payload", request_id=request_id)
                    data = base64.b64decode(content, validate=True)
                except binascii.Error as exc:
                    raise ImageFailed("Invalid FLUX base64 payload", request_id=request_id) from exc
            else:
                if not _download_host_allowed(content):
                    raise ImageFailed(
                        "FLUX result host not allowlisted", request_id=request_id, uncertain=True
                    )
                # Download signed URL without Azure auth and without redirects.
                try:
                    async with client.stream("GET", content, follow_redirects=False) as downloaded:
                        if downloaded.status_code != 200:
                            raise ImageFailed(
                                "FLUX image download failed", request_id=request_id, uncertain=True
                            )
                        buffer = bytearray()
                        async for chunk in downloaded.aiter_bytes():
                            buffer.extend(chunk)
                            if len(buffer) > MAX_IMAGE_BYTES:
                                raise ImageFailed(
                                    "Image download exceeds byte limit", request_id=request_id
                                )
                        data = bytes(buffer)
                except httpx.HTTPError as exc:
                    raise ImageFailed(
                        "FLUX download outcome unknown", request_id=request_id, uncertain=True
                    ) from exc
            validate_image(data, expected=(request.width, request.height))
            usage = {
                k: body[k]
                for k in ("cost", "input_mp", "output_mp")
                if isinstance(body.get(k), (int, float))
            }
            return ImageResult(
                data,
                self.provider,
                self.model,
                request_id,
                time.monotonic() - start,
                shape,
                usage=usage,
            )
        finally:
            if self._client is None:
                await client.aclose()


class FixtureImageProvider:
    """Synthetic marked bitmap; independent of creative generation and zero network."""

    provider = "fixture"
    model = "synthetic-test-only"

    async def generate(self, request: ImageRequest) -> ImageResult:
        def make() -> bytes:
            c = hashlib.sha256(request.prompt.encode()).digest()
            image = Image.new(
                "RGB", (request.width, request.height), tuple(60 + int(x) % 100 for x in c[:3])
            )
            draw = ImageDraw.Draw(image)
            draw.rectangle(
                (100, 100, request.width - 100, request.height - 100), outline="white", width=5
            )
            draw.text((120, 120), f"SYNTHETIC FIXTURE {request.asset_id}", fill="white")
            out = io.BytesIO()
            image.save(out, format=request.output_format.upper())
            return out.getvalue()

        result = await asyncio.to_thread(make)
        return ImageResult(result, self.provider, self.model, None, 0.0, "fixture", synthetic=True)
