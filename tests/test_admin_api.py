"""Management API: role gate, validation, audit trail, soft delete."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.db import get_session_factory
from app.models.quota import GwQuotaAuditLog
from tests.conftest import create_quota


def _audit_rows():
    session = get_session_factory()()
    try:
        return list(session.scalars(select(GwQuotaAuditLog).order_by(GwQuotaAuditLog.created_at)))
    finally:
        session.close()


def test_put_creates_quota_with_documented_defaults(http_client, admin_headers):
    body = create_quota(http_client, admin_headers, token_limit=5000, call_limit=50)
    assert body["feature_code"] == "ai.summary"
    assert body["period"] == "day"
    assert body["token_limit"] == 5000
    assert body["call_limit"] == 50
    assert body["warn_ratio"] == 0.8
    assert body["hard_reject"] is True
    assert body["per_user_daily_tokens"] is None


def test_put_defaults_apply_when_omitted(http_client, admin_headers):
    response = http_client.put(
        "/api/gw/quotas/ai.rewrite",
        headers=admin_headers,
        json={"period": "month", "token_limit": 100, "call_limit": 10},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["warn_ratio"] == 0.8
    assert body["hard_reject"] is True
    assert body["period"] == "month"


def test_get_lists_only_active_quotas_of_the_tenant(http_client, admin_headers):
    create_quota(http_client, admin_headers, feature_code="ai.summary")
    create_quota(http_client, admin_headers, feature_code="ai.rewrite")
    response = http_client.get("/api/gw/quotas", headers=admin_headers)
    assert response.status_code == 200
    codes = [row["feature_code"] for row in response.json()]
    assert codes == ["ai.rewrite", "ai.summary"]


def test_put_without_bearer_token_is_401(http_client, member_headers):
    response = http_client.put(
        "/api/gw/quotas/ai.summary",
        headers=member_headers,
        json={"period": "day", "token_limit": 100, "call_limit": 10},
    )
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHENTICATED"
    assert response.json()["message"] == "missing bearer token"


def test_forged_role_header_does_not_grant_admin(http_client, member_headers):
    # The pre-fix contract trusted X-Roles; this must now be inert.
    headers = {**member_headers, "X-Roles": "gateway_admin", "X-User-Id": "u-admin"}
    response = http_client.put(
        "/api/gw/quotas/ai.summary",
        headers=headers,
        json={"period": "day", "token_limit": 100, "call_limit": 10},
    )
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHENTICATED"


def test_wrong_bearer_token_is_403(http_client, tenant):
    response = http_client.put(
        "/api/gw/quotas/ai.summary",
        headers={
            "Authorization": "Bearer not-the-admin-token",
            "X-Org-Id": tenant["org_id"],
            "X-Site-Id": tenant["site_id"],
        },
        json={"period": "day", "token_limit": 100, "call_limit": 10},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN"


def test_admin_reads_require_the_bearer_token(http_client, tenant):
    response = http_client.get(
        "/api/gw/quotas",
        headers={"X-Org-Id": tenant["org_id"], "X-Site-Id": tenant["site_id"]},
    )
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHENTICATED"


@pytest.mark.parametrize(
    "payload",
    [
        {"period": "week", "token_limit": 100, "call_limit": 10},
        {"period": "day", "token_limit": -1, "call_limit": 10},
        {"period": "day", "token_limit": 100, "call_limit": -5},
        {"period": "day", "token_limit": 100, "call_limit": 10, "warn_ratio": 1.5},
        {"period": "day", "token_limit": 100, "call_limit": 10, "warn_ratio": -0.1},
        {"period": "day", "token_limit": 100, "call_limit": 10, "per_user_daily_tokens": -2},
    ],
)
def test_put_rejects_invalid_payload(http_client, admin_headers, payload):
    response = http_client.put("/api/gw/quotas/ai.summary", headers=admin_headers, json=payload)
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_update_writes_before_and_after_audit(http_client, admin_headers):
    created = create_quota(http_client, admin_headers, token_limit=1000, call_limit=10)
    response = http_client.put(
        "/api/gw/quotas/ai.summary",
        headers={**admin_headers, "X-Request-Id": "req-audit-001"},
        json={"period": "month", "token_limit": 2000, "call_limit": 20, "hard_reject": False},
    )
    assert response.status_code == 200
    assert response.json()["id"] == created["id"]
    assert response.json()["token_limit"] == 2000

    rows = _audit_rows()
    assert [row.action for row in rows] == ["create", "update"]
    create_row, update_row = rows
    assert create_row.before_value is None
    assert create_row.after_value["token_limit"] == 1000
    assert update_row.before_value["token_limit"] == 1000
    assert update_row.after_value["token_limit"] == 2000
    assert update_row.after_value["period"] == "month"
    assert update_row.operator == "gateway-admin"
    assert update_row.request_id == "req-audit-001"


def test_response_carries_request_id(http_client, admin_headers):
    response = http_client.get(
        "/api/gw/quotas", headers={**admin_headers, "X-Request-Id": "req-trace-777"}
    )
    assert response.headers["X-Request-Id"] == "req-trace-777"


def test_soft_delete_hides_quota_and_keeps_the_row(http_client, admin_headers):
    create_quota(http_client, admin_headers)
    response = http_client.request(
        "DELETE", "/api/gw/quotas/ai.summary", headers={**admin_headers, "X-Request-Id": "req-del-1"}
    )
    assert response.status_code == 204
    assert http_client.get("/api/gw/quotas", headers=admin_headers).json() == []

    rows = _audit_rows()
    assert rows[-1].action == "soft_delete"
    assert rows[-1].before_value["token_limit"] == 1000
    assert rows[-1].after_value["deleted_at"] is not None
    assert rows[-1].request_id == "req-del-1"

    usage = http_client.get("/api/gw/quotas/ai.summary/usage", headers=admin_headers)
    assert usage.status_code == 404
    assert usage.json()["code"] == "QUOTA_NOT_CONFIGURED"