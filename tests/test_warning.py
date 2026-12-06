"""gw.quota.warning is published exactly once per period."""
from __future__ import annotations

from tests.conftest import create_quota


def _reserve(client, headers, max_tokens):
    return client.post(
        "/api/gw/inference/reserve",
        headers=headers,
        json={
            "feature_code": "ai.summary",
            "max_tokens": max_tokens,
            "prompt": "",
            "prompt_tokens": 0,
        },
    )


def test_warning_fires_once_when_usage_crosses_the_ratio(http_client, admin_headers, member_headers, tenant):
    create_quota(http_client, admin_headers, token_limit=1000, call_limit=1000, warn_ratio=0.8)

    first = _reserve(http_client, member_headers, 500)
    assert first.status_code == 200
    assert first.json()["warning_emitted"] is False

    second = _reserve(http_client, member_headers, 250)
    assert second.json()["warning_emitted"] is False
    assert second.json()["used_tokens"] == 750

    third = _reserve(http_client, member_headers, 60)
    assert third.status_code == 200
    assert third.json()["warning_emitted"] is True
    assert third.json()["used_tokens"] == 810

    fourth = _reserve(http_client, member_headers, 50)
    assert fourth.json()["warning_emitted"] is False

    events = http_client.get("/api/gw/events?topic=gw.quota.warning", headers=admin_headers)
    assert events.status_code == 200
    body = events.json()
    assert body["count"] == 1
    event = body["items"][0]
    assert event["feature_code"] == "ai.summary"
    assert event["org_id"] == tenant["org_id"]
    assert event["period"] == "day"
    assert event["used_tokens"] == 810
    assert event["token_limit"] == 1000
    assert event["warn_ratio"] == 0.8
    assert event["threshold_tokens"] == 800
    assert event["reset_at"].endswith("+08:00")

    usage = http_client.get("/api/gw/quotas/ai.summary/usage", headers=admin_headers).json()
    assert usage["warning_emitted"] is True


def test_warning_flag_has_a_ttl_that_covers_the_window(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=100, call_limit=100, warn_ratio=0.5)
    assert _reserve(http_client, member_headers, 60).json()["warning_emitted"] is True

    from app.core.timeutil import period_window, utcnow
    from app.services.redis_client import get_redis
    from app.services.scripts import key_quota, key_warn

    _, _, window = period_window("day", utcnow(), "Asia/Shanghai")
    warn_key = key_warn(key_quota(admin_headers["X-Org-Id"], "ai.summary", "day", window))
    ttl = get_redis().ttl(warn_key)
    assert 0 < ttl <= 86400 + 120


def test_warning_requires_admin_to_read(http_client, member_headers):
    response = http_client.get("/api/gw/events", headers=member_headers)
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHENTICATED"