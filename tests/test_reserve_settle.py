"""Reservation and settlement arithmetic on the real Redis instance."""
from __future__ import annotations

from app.core.timeutil import period_window, utcnow
from app.services.redis_client import get_redis
from app.services.scripts import key_quota
from tests.conftest import create_quota


def _reserve(client, headers, feature_code="ai.summary", max_tokens=100, user_id=None):
    payload = {
        "feature_code": feature_code,
        "max_tokens": max_tokens,
        "prompt": "",
        "prompt_tokens": 0,
    }
    if user_id:
        payload["user_id"] = user_id
    return client.post("/api/gw/inference/reserve", headers=headers, json=payload)


def _settle(client, headers, reservation_id, prompt_tokens=0, completion_tokens=0):
    return client.post(
        "/api/gw/inference/settle",
        headers=headers,
        json={
            "reservation_id": reservation_id,
            "actual_prompt_tokens": prompt_tokens,
            "actual_completion_tokens": completion_tokens,
        },
    )


def test_prompt_is_estimated_into_the_reservation(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=10000, call_limit=100)
    prompt = "x" * 40  # 40 chars / 4 chars per token = 10 prompt tokens
    response = http_client.post(
        "/api/gw/inference/reserve",
        headers=member_headers,
        json={"feature_code": "ai.summary", "prompt": prompt, "max_tokens": 100},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reserved_tokens"] == 110
    assert body["used_tokens"] == 110


def test_under_usage_is_refunded_and_counters_match(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=1000, call_limit=10)
    reserved = _reserve(http_client, member_headers, max_tokens=100).json()
    assert reserved["used_tokens"] == 100

    settled = _settle(http_client, member_headers, reserved["reservation_id"], 10, 20)
    assert settled.status_code == 200, settled.text
    body = settled.json()
    assert body["reserved_tokens"] == 100
    assert body["actual_tokens"] == 30
    assert body["refunded_tokens"] == 70
    assert body["used_tokens"] == 30
    assert body["used_calls"] == 1

    usage = http_client.get("/api/gw/quotas/ai.summary/usage", headers=admin_headers).json()
    assert usage["used_tokens"] == 30
    assert usage["used_calls"] == 1

    _, _, window = period_window("day", utcnow(), "Asia/Shanghai")
    key = key_quota(admin_headers["X-Org-Id"], "ai.summary", "day", window)
    redis = get_redis()
    assert int(redis.hget(key, "tokens")) == 30
    assert int(redis.hget(key, "calls")) == 1
    assert 0 < redis.ttl(key) <= 86400 + 120


def test_over_usage_is_charged_extra_and_settlement_is_idempotent(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=10000, call_limit=10)
    reserved = _reserve(http_client, member_headers, max_tokens=50).json()
    settled = _settle(http_client, member_headers, reserved["reservation_id"], 20, 100)
    assert settled.status_code == 200
    body = settled.json()
    assert body["actual_tokens"] == 120
    assert body["refunded_tokens"] == -70
    assert body["used_tokens"] == 120

    # Second settlement of the same reservation must return the first result
    # verbatim (same refund, same counters) instead of charging again.
    again = _settle(http_client, member_headers, reserved["reservation_id"], 20, 100)
    assert again.status_code == 200
    assert again.json() == body

    # Even a different payload is ignored: the marker is the source of truth.
    replay = _settle(http_client, member_headers, reserved["reservation_id"], 999, 0)
    assert replay.status_code == 200
    assert replay.json() == body

    usage = http_client.get("/api/gw/quotas/ai.summary/usage", headers=admin_headers).json()
    assert usage["used_tokens"] == 120
    assert usage["used_calls"] == 1


def test_settle_replay_creates_no_negative_counters(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=10000, call_limit=10)
    reserved = _reserve(http_client, member_headers, max_tokens=500).json()
    first = _settle(http_client, member_headers, reserved["reservation_id"], 0, 20).json()
    assert first["refunded_tokens"] == 480
    for _ in range(5):
        again = _settle(http_client, member_headers, reserved["reservation_id"], 0, 20)
        assert again.status_code == 200
        assert again.json() == first

    from app.services.redis_client import get_redis
    from app.services.scripts import key_quota, key_settle_marker

    _, _, window = period_window("day", utcnow(), "Asia/Shanghai")
    quota_key = key_quota(admin_headers["X-Org-Id"], "ai.summary", "day", window)
    redis = get_redis()
    assert int(redis.hget(quota_key, "tokens")) == 20
    assert int(redis.hget(quota_key, "calls")) == 1
    marker = redis.hgetall(key_settle_marker(reserved["reservation_id"]))
    assert marker["refunded_tokens"] == "480"
    assert int(redis.ttl(key_settle_marker(reserved["reservation_id"]))) > 0


def test_calls_are_counted_once_per_reservation(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=10000, call_limit=10)
    for _ in range(3):
        reserved = _reserve(http_client, member_headers, max_tokens=10).json()
        assert _settle(http_client, member_headers, reserved["reservation_id"], 0, 5).status_code == 200
    usage = http_client.get("/api/gw/quotas/ai.summary/usage", headers=admin_headers).json()
    assert usage["used_calls"] == 3
    assert usage["used_tokens"] == 15


def test_per_user_daily_limit_is_separate_from_the_feature_budget(http_client, admin_headers, member_headers):
    create_quota(
        http_client,
        admin_headers,
        token_limit=10000,
        call_limit=100,
        per_user_daily_tokens=100,
    )
    first = _reserve(http_client, member_headers, max_tokens=80, user_id="user-a")
    assert first.status_code == 200
    assert first.json()["used_user_tokens"] == 80

    blocked = _reserve(http_client, member_headers, max_tokens=30, user_id="user-a")
    assert blocked.status_code == 429
    assert blocked.json()["detail"]["reason"] == "per_user_daily_tokens"

    other_user = _reserve(http_client, member_headers, max_tokens=80, user_id="user-b")
    assert other_user.status_code == 200

    missing_user = _reserve(http_client, member_headers, max_tokens=10)
    assert missing_user.status_code == 400
    assert missing_user.json()["code"] == "USER_ID_REQUIRED"


def test_complete_runs_reserve_call_settle_end_to_end(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=10000, call_limit=10)
    response = http_client.post(
        "/api/gw/inference/complete",
        headers=member_headers,
        json={"feature_code": "ai.summary", "prompt": "summarise the resource directory", "max_tokens": 200},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["completion"].startswith("[upstream-stub]")
    assert body["quota"]["reserved_tokens"] > 200
    assert body["settle"]["actual_tokens"] < body["quota"]["reserved_tokens"]
    assert body["settle"]["used_calls"] == 1