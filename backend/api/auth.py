"""Single-owner API authorization.

In Azure, Easy Auth MUST be enforced by the Container App ingress (including on every
API path). Only then are its injected X-MS-CLIENT-PRINCIPAL claims trusted. The app
also restricts tenant and object ID. Local mode is loopback-only.
"""

from __future__ import annotations

import base64
import binascii
import json
from uuid import UUID

from fastapi import HTTPException, Request

from backend.core.config import Settings
from backend.workflows.contracts import OwnerIdentity

_LOCAL_OWNER = OwnerIdentity(
    tenant_id=UUID("c79d7452-f081-4add-8ec2-347277361875"),
    object_id=UUID("4da85b5e-379e-4851-9b4e-20b7e3aa21dd"),
)
_LOOPBACK = {"127.0.0.1", "::1"}
_TENANT_CLAIMS = {"tid", "http://schemas.microsoft.com/identity/claims/tenantid"}
_OBJECT_CLAIMS = {"oid", "http://schemas.microsoft.com/identity/claims/objectidentifier"}


def owner_for(request: Request, settings: Settings) -> OwnerIdentity:
    if not settings.studio_serving_enabled:
        raise HTTPException(503, "Studio is locked pending deployment authentication verification")
    if settings.studio_auth == "local":
        if request.client is None or request.client.host not in _LOOPBACK:
            raise HTTPException(403, "Local studio accepts loopback connections only")
        if settings.studio_owner_tenant_id and settings.studio_owner_object_id:
            return OwnerIdentity(
                tenant_id=settings.studio_owner_tenant_id,
                object_id=settings.studio_owner_object_id,
            )
        return _LOCAL_OWNER
    raw = request.headers.get("x-ms-client-principal")
    if not raw or len(raw) > 16_384:
        raise HTTPException(401, "Entra sign-in required")
    try:
        principal = json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True))
        if principal.get("auth_typ") != "aad":
            raise ValueError("Not Entra")
        claims = principal["claims"]

        def find(names: set[str]) -> UUID:
            values = {UUID(c["val"]) for c in claims if c["typ"] in names}
            if len(values) != 1:
                raise ValueError("Missing/ambiguous Entra identity")
            return values.pop()

        owner = OwnerIdentity(tenant_id=find(_TENANT_CLAIMS), object_id=find(_OBJECT_CLAIMS))
    except (ValueError, TypeError, AttributeError, KeyError, binascii.Error):
        raise HTTPException(401, "Invalid Entra identity") from None
    if (
        owner.tenant_id != settings.studio_owner_tenant_id
        or owner.object_id != settings.studio_owner_object_id
    ):
        raise HTTPException(403, "Not the configured studio owner")
    return owner


def require_mutation_origin(request: Request, settings: Settings) -> None:
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Cross-site mutations not allowed")
    origin = request.headers.get("origin")
    expected = settings.studio_allowed_origin or f"{request.url.scheme}://{request.url.netloc}"
    if origin and origin.rstrip("/") != expected.rstrip("/"):
        raise HTTPException(403, "Origin does not match studio")
    # Cookie-authenticated browser mutations must be JSON, not HTML form posts.
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Use application/json")
