"""Identity contract for the two trust boundaries of this gateway.

Admin writes/reads (quota configuration, usage, event-bus inspection) are
authorised ONLY by the gateway administrator bearer token
(Authorization: Bearer <GW_ADMIN_TOKEN>, token value read from the
environment). No client supplied header can grant the administrator role:
X-User-Id / X-Roles are not consulted for authorisation at all.

The runtime inference endpoints (reserve / settle / complete) do not accept the
administrator token. Their end-user identity is injected by the downstream
gateway (S2-GW) after it has authenticated the caller; in production that hop
is a trusted network boundary. This service therefore uses X-Org-Id,
X-Site-Id and X-User-Id there purely as data-scope values, never as proof of a
role.

Production note: S2-IAM resolves the access token and injects the principal;
this service trusts no client supplied identity header for privileges.
"""
from __future__ import annotations

import hmac
import uuid
from dataclasses import dataclass

from fastapi import Depends, Header, Request

from app.core.config import get_settings
from app.core.errors import ApiError


@dataclass(frozen=True)
class Principal:
    user_id: str
    org_id: uuid.UUID
    site_id: uuid.UUID


def _uuid_header(request: Request, name: str) -> uuid.UUID:
    raw = request.headers.get(name)
    if not raw:
        raise ApiError(401, "UNAUTHENTICATED", f"missing identity header {name}")
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise ApiError(400, "INVALID_IDENTITY", f"header {name} is not a UUID: {raw!r}") from exc


def get_principal(request: Request) -> Principal:
    """Runtime principal injected by the downstream gateway for inference calls.

    Only the data-scope identity is read here. Role headers are ignored on
    purpose: they are not an authorisation source anywhere in this service.
    """
    user_id = request.headers.get("X-User-Id")
    if not user_id:
        raise ApiError(401, "UNAUTHENTICATED", "missing identity header X-User-Id")
    return Principal(
        user_id=user_id,
        org_id=_uuid_header(request, "X-Org-Id"),
        site_id=_uuid_header(request, "X-Site-Id"),
    )


def _admin_token_configured() -> str:
    token = get_settings().admin_token
    if not token:
        raise ApiError(
            403,
            "FORBIDDEN",
            "gateway administrator token is not configured on this instance",
        )
    return token


def require_admin(
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> Principal:
    """Authorise an administrator strictly by the env-configured bearer token."""
    expected = _admin_token_configured()
    if not authorization:
        raise ApiError(401, "UNAUTHENTICATED", "missing bearer token")
    scheme, _, presented = authorization.partition(" ")
    if scheme.lower() != "bearer" or not presented:
        raise ApiError(401, "UNAUTHENTICATED", "expected Authorization: Bearer <token>")
    if not hmac.compare_digest(presented, expected):
        raise ApiError(403, "FORBIDDEN", "invalid gateway administrator token")

    # Authenticated as the administrator; the org/site headers only pick the
    # tenant whose configuration is being managed.
    return Principal(
        user_id=get_settings().admin_operator,
        org_id=_uuid_header(request, "X-Org-Id"),
        site_id=_uuid_header(request, "X-Site-Id"),
    )
