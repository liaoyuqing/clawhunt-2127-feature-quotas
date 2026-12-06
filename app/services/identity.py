"""Identity / role stub for the dependency on S2-IAM (identity, roles, data scope).

Contract used by this service (to be replaced by the real S2-IAM middleware):
  * authenticated principal comes from the access token and exposes
    user_id, org_id, site_id and roles;
  * in this stub those values arrive as headers so the whole flow can be
    exercised before S2-IAM is integrated:
        X-User-Id : opaque user id
        X-Org-Id  : organisation UUID
        X-Site-Id : site UUID
        X-Roles   : comma separated role codes, e.g. "gateway_admin,member"
  * a principal without any GW_ADMIN_ROLES role may read quotas and consume
    quota but may not write configuration (403 FORBIDDEN).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import Depends, Request

from app.core.config import get_settings
from app.core.errors import ApiError


@dataclass(frozen=True)
class Principal:
    user_id: str
    org_id: uuid.UUID
    site_id: uuid.UUID
    roles: tuple[str, ...]

    @property
    def is_gateway_admin(self) -> bool:
        return bool(set(self.roles) & set(get_settings().admin_roles))


def _uuid_header(request: Request, name: str, *, required: bool = True) -> uuid.UUID | None:
    raw = request.headers.get(name)
    if not raw:
        if required:
            raise ApiError(401, "UNAUTHENTICATED", f"missing identity header {name}")
        return None
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise ApiError(400, "INVALID_IDENTITY", f"header {name} is not a UUID: {raw!r}") from exc


def get_principal(request: Request) -> Principal:
    user_id = request.headers.get("X-User-Id")
    if not user_id:
        raise ApiError(401, "UNAUTHENTICATED", "missing identity header X-User-Id")
    org_id = _uuid_header(request, "X-Org-Id")
    site_id = _uuid_header(request, "X-Site-Id")
    raw_roles = request.headers.get("X-Roles", "")
    roles = tuple(role.strip() for role in raw_roles.split(",") if role.strip())
    return Principal(user_id=user_id, org_id=org_id, site_id=site_id, roles=roles)


def require_admin(principal: Principal = Depends(get_principal)) -> Principal:
    if not principal.is_gateway_admin:
        raise ApiError(
            403,
            "FORBIDDEN",
            "gateway administrator role required",
            details={"required_roles": list(get_settings().admin_roles), "actual_roles": list(principal.roles)},
        )
    return principal
