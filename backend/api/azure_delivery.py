"""Owner-gated, same-origin media delivery from a verified immutable Azure Blob.

The caller resolves the semantic artifact role and authorizes the episode before calling
this adapter. No storage URL, SAS, bearer token, or raw user path reaches the browser.
"""

from __future__ import annotations

import re

from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError
from fastapi import Request
from fastapi.responses import Response, StreamingResponse

from backend.storage.azure import AzureBlobArtifactStore
from backend.storage.interface import ArtifactNotFound
from backend.workflows.contracts import BlobPointer

_RANGE = re.compile(r"bytes=(\d{0,20})-(\d{0,20})")


def _range(value: str, size: int) -> tuple[int, int]:
    """A single normalized HTTP byte range, including suffix and open-ended requests."""
    found = _RANGE.fullmatch(value.strip())
    if not found:
        raise ValueError("Invalid or multiple byte ranges")
    first, last = found.groups()
    if not first and not last:
        raise ValueError("Empty byte range")
    if not first:
        suffix = int(last)
        if suffix <= 0:
            raise ValueError("Empty byte range")
        return max(0, size - suffix), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        raise ValueError("Unsatisfiable range")
    return start, end


class AzureArtifactDelivery:
    def __init__(self, store: AzureBlobArtifactStore) -> None:
        self._store = store

    async def respond(self, request: Request, pointer: BlobPointer) -> Response:
        verified = await self._store.verify(pointer.key, pointer.sha256, pointer.size)
        etag = f'"{pointer.sha256}"'
        headers = {
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Accept-Ranges": "bytes",
            "ETag": etag,
        }
        content_type = pointer.content_type
        if content_type in {"text/markdown", "application/ssml+xml"}:
            content_type = "text/plain"
        start, end, status = 0, pointer.size - 1, 200
        range_header = request.headers.get("range")
        if range_header and request.headers.get("if-range", etag) == etag:
            try:
                start, end = _range(range_header, pointer.size)
            except ValueError:
                return Response(
                    status_code=416, headers={**headers, "Content-Range": f"bytes */{pointer.size}"}
                )
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{pointer.size}"
        length = end - start + 1
        headers["Content-Length"] = str(length)
        if request.method == "HEAD":
            return Response(status_code=status, headers=headers, media_type=content_type)
        try:
            # Pin the exact service ETag verified above. A blob modified between verification
            # and the download must fail; do not silently serve different content.
            download = await verified.client.download_blob(
                offset=start,
                length=length,
                etag=verified.etag,
                match_condition=MatchConditions.IfNotModified,
                max_concurrency=1,
            )
        except HttpResponseError as exc:
            if exc.status_code in (404, 412):
                raise ArtifactNotFound(pointer.key) from exc
            raise

        async def chunks():
            sent = 0
            async for chunk in download.chunks():
                sent += len(chunk)
                if sent > length:
                    raise RuntimeError("Azure media stream exceeded committed range")
                yield chunk
            if sent != length:
                # The response started already. Terminate truncated transport rather than
                # pretending it was a complete successful media response.
                raise RuntimeError("Azure media stream truncated")

        return StreamingResponse(
            chunks(), status_code=status, headers=headers, media_type=content_type
        )
