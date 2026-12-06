"""Soft delete semantics: row retained, enforcement removed, recreation allowed."""
from __future__ import annotations

from sqlalchemy import select

from app.core.db import get_session_factory
from app.models.quota import GwFeatureQuota
from tests.conftest import create_quota


def _all_rows():
    session = get_session_factory()()
    try:
        return list(session.scalars(select(GwFeatureQuota)))
    finally:
        session.close()


def test_deleted_row_stays_in_the_table_but_is_not_listed(http_client, admin_headers, member_headers):
    created = create_quota(http_client, admin_headers, token_limit=500)
    assert http_client.request("DELETE", "/api/gw/quotas/ai.summary", headers=admin_headers).status_code == 204

    rows = _all_rows()
    assert len(rows) == 1
    assert rows[0].id.hex == created["id"].replace("-", "")
    assert rows[0].deleted_at is not None
    assert http_client.get("/api/gw/quotas", headers=admin_headers).json() == []


def test_recreating_after_soft_delete_makes_a_new_active_row(http_client, admin_headers):
    first = create_quota(http_client, admin_headers, token_limit=100)
    assert http_client.request("DELETE", "/api/gw/quotas/ai.summary", headers=admin_headers).status_code == 204
    second = create_quota(http_client, admin_headers, token_limit=200)
    assert first["id"] != second["id"]

    rows = _all_rows()
    assert len(rows) == 2
    active = [row for row in rows if row.deleted_at is None]
    assert len(active) == 1
    assert int(active[0].token_limit) == 200


def test_delete_unknown_feature_is_404(http_client, admin_headers):
    response = http_client.request("DELETE", "/api/gw/quotas/ai.unknown", headers=admin_headers)
    assert response.status_code == 404
    assert response.json()["code"] == "QUOTA_NOT_CONFIGURED"


def test_delete_requires_the_admin_bearer_token(http_client, member_headers):
    response = http_client.request("DELETE", "/api/gw/quotas/ai.summary", headers=member_headers)
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHENTICATED"