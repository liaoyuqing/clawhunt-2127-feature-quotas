"""Hard reject 429 + reset_at, and hard_reject=false over-quota pass-through."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from tests.conftest import create_quota


def _reserve(client, headers, feature_code="ai.summary", max_tokens=60):
    return client.post(
        "/api/gw/inference/reserve",
        headers=headers,
        json={
            "feature_code": feature_code,
            "max_tokens": max_tokens,
            "prompt": "",
            "prompt_tokens": 0,
        },
    )


def _next_midnight_shanghai() -> datetime:
    tz = ZoneInfo("Asia/Shanghai")
    now = datetime.now(tz)
    return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def test_429_contains_reset_at_at_next_day_start(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=100, call_limit=10, hard_reject=True)

    ok = _reserve(http_client, member_headers, max_tokens=60)
    assert ok.status_code == 200

    rejected = _reserve(http_client, member_headers, max_tokens=60)
    assert rejected.status_code == 429
    body = rejected.json()
    assert body["code"] == "QUOTA_EXCEEDED"
    assert body["detail"]["reason"] == "token_limit"
    assert body["reset_at"] == _next_midnight_shanghai().isoformat()
    assert body["reset_at"].endswith("+08:00")
    assert int(rejected.headers["Retry-After"]) > 0

    usage = http_client.get("/api/gw/quotas/ai.summary/usage", headers=member_headers).json()
    assert usage["used_tokens"] == 60
    assert usage["used_calls"] == 1


def test_call_limit_rejects_the_eleventh_call(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=10**9, call_limit=10, hard_reject=True)
    for _ in range(10):
        assert _reserve(http_client, member_headers, max_tokens=1).status_code == 200
    rejected = _reserve(http_client, member_headers, max_tokens=1)
    assert rejected.status_code == 429
    assert rejected.json()["detail"]["reason"] == "call_limit"
    assert rejected.json()["detail"]["used_calls"] == 10


def test_month_period_resets_at_first_day_of_next_month(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=10**9, call_limit=1, period="month")
    assert _reserve(http_client, member_headers, max_tokens=1).status_code == 200

    rejected = _reserve(http_client, member_headers, max_tokens=1)
    assert rejected.status_code == 429
    reset_at = datetime.fromisoformat(rejected.json()["reset_at"])
    assert reset_at.utcoffset() == timedelta(hours=8)
    assert reset_at.day == 1
    assert (reset_at.hour, reset_at.minute, reset_at.second) == (0, 0, 0)
    assert reset_at > datetime.now(ZoneInfo("Asia/Shanghai"))


def test_hard_reject_false_passes_through_and_marks_over_quota(http_client, admin_headers, member_headers):
    create_quota(
        http_client,
        admin_headers,
        token_limit=100,
        call_limit=100,
        warn_ratio=0.8,
        hard_reject=False,
    )
    first = _reserve(http_client, member_headers, max_tokens=60)
    assert first.status_code == 200
    assert first.json()["over_quota"] is False

    second = _reserve(http_client, member_headers, max_tokens=60)
    assert second.status_code == 200
    body = second.json()
    assert body["over_quota"] is True
    assert body["used_tokens"] == 120
    assert body["used_tokens"] > body["token_limit"]


def test_soft_deleted_quota_is_not_enforced(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=100, call_limit=10)
    assert _reserve(http_client, member_headers, max_tokens=90).status_code == 200

    assert http_client.request("DELETE", "/api/gw/quotas/ai.summary", headers=admin_headers).status_code == 204

    after_delete = _reserve(http_client, member_headers, max_tokens=90)
    assert after_delete.status_code == 404
    assert after_delete.json()["code"] == "QUOTA_NOT_CONFIGURED"
