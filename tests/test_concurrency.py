"""Real concurrency against the live server, PostgreSQL and Redis (no mocks)."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from app.core.timeutil import period_window, utcnow
from app.services.redis_client import get_redis
from app.services.scripts import key_quota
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


def test_fifty_concurrent_reservations_get_exactly_ten_slots(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=10_000_000, call_limit=10, hard_reject=True)
    barrier = threading.Barrier(50)

    def attempt(_):
        barrier.wait(timeout=30)
        return _reserve(http_client, member_headers, max_tokens=10).status_code

    with ThreadPoolExecutor(max_workers=50) as pool:
        statuses = list(pool.map(attempt, range(50)))

    print(
        "\n[concurrency] 50 threads, call_limit=10 -> "
        f"200={statuses.count(200)} 429={statuses.count(429)} other={len(statuses) - statuses.count(200) - statuses.count(429)}"
    )
    assert statuses.count(200) == 10
    assert statuses.count(429) == 40
    assert statuses.count(500) == 0

    _, _, window = period_window("day", utcnow(), "Asia/Shanghai")
    key = key_quota(admin_headers["X-Org-Id"], "ai.summary", "day", window)
    redis = get_redis()
    assert int(redis.hget(key, "tokens")) == 10 * 10
    assert int(redis.hget(key, "calls")) == 10

    usage = http_client.get("/api/gw/quotas/ai.summary/usage", headers=admin_headers).json()
    print(f"[concurrency] redis counters -> tokens={redis.hget(key, 'tokens')} calls={redis.hget(key, 'calls')}")
    assert usage["used_calls"] == 10
    assert usage["used_tokens"] == 100


def test_concurrent_reserve_and_settle_keep_the_counters_consistent(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=1_000_000, call_limit=10_000)
    barrier = threading.Barrier(20)

    def run(_):
        barrier.wait(timeout=30)
        reserved = _reserve(http_client, member_headers, max_tokens=100)
        assert reserved.status_code == 200, reserved.text
        settled = http_client.post(
            "/api/gw/inference/settle",
            headers=member_headers,
            json={
                "reservation_id": reserved.json()["reservation_id"],
                "actual_prompt_tokens": 0,
                "actual_completion_tokens": 40,
            },
        )
        assert settled.status_code == 200, settled.text
        return settled.json()["used_tokens"]

    with ThreadPoolExecutor(max_workers=20) as pool:
        list(pool.map(run, range(20)))

    usage = http_client.get("/api/gw/quotas/ai.summary/usage", headers=admin_headers).json()
    assert usage["used_calls"] == 20
    assert usage["used_tokens"] == 20 * 40


def test_settling_the_same_reservation_concurrently_applies_once(http_client, admin_headers, member_headers):
    create_quota(http_client, admin_headers, token_limit=100_000, call_limit=100)
    reserved = _reserve(http_client, member_headers, max_tokens=100).json()
    barrier = threading.Barrier(5)

    def settle(_):
        barrier.wait(timeout=30)
        response = http_client.post(
            "/api/gw/inference/settle",
            headers=member_headers,
            json={
                "reservation_id": reserved["reservation_id"],
                "actual_prompt_tokens": 10,
                "actual_completion_tokens": 20,
            },
        )
        return response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=5) as pool:
        outcomes = list(pool.map(settle, range(5)))

    statuses = [status for status, _ in outcomes]
    bodies = [body for _, body in outcomes]
    print(
        f"\n[idempotency] 5 concurrent settles of one reservation -> "
        f"200={statuses.count(200)} other={len(statuses) - statuses.count(200)}"
    )
    print(
        f"[idempotency] all replies identical={all(body == bodies[0] for body in bodies)} "
        f"refunded={bodies[0]['refunded_tokens']} used={bodies[0]['used_tokens']}"
    )
    assert statuses.count(200) == 5
    assert all(body == bodies[0] for body in bodies)

    usage = http_client.get("/api/gw/quotas/ai.summary/usage", headers=admin_headers).json()
    assert usage["used_tokens"] == 30
    assert usage["used_calls"] == 1


def test_mixed_concurrent_reserve_and_settle_conserves_the_counters(http_client, admin_headers, member_headers):
    """Half the threads only reserve, half reserve then settle to 40 tokens.

    Conservation law after the run:
      used == sum(actual of settled) + sum(reserved of still-open)
      refunded_total == sum(reserved - actual of settled)
    """
    create_quota(http_client, admin_headers, token_limit=10**9, call_limit=10_000)
    barrier = threading.Barrier(20)

    def run(index):
        barrier.wait(timeout=30)
        reserved = _reserve(http_client, member_headers, max_tokens=100)
        assert reserved.status_code == 200, reserved.text
        reservation_id = reserved.json()["reservation_id"]
        if index % 2 == 0:
            settled = http_client.post(
                "/api/gw/inference/settle",
                headers=member_headers,
                json={
                    "reservation_id": reservation_id,
                    "actual_prompt_tokens": 10,
                    "actual_completion_tokens": 30,
                },
            )
            assert settled.status_code == 200, settled.text
            return {"kind": "settled", "reserved": 100, "actual": 40, "refunded": settled.json()["refunded_tokens"]}
        return {"kind": "open", "reserved": 100, "actual": None, "refunded": 0}

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(run, range(20)))

    usage = http_client.get("/api/gw/quotas/ai.summary/usage", headers=admin_headers).json()
    expected_used = sum(item["actual"] if item["kind"] == "settled" else item["reserved"] for item in results)
    refunded_total = sum(item["refunded"] for item in results)
    settled = [item for item in results if item["kind"] == "settled"]
    open_ = [item for item in results if item["kind"] == "open"]
    print(
        f"\n[mixed-concurrency] 20 threads (settled={len(settled)}, reserved_only={len(open_)}) "
        f"used={usage['used_tokens']} expected={expected_used} "
        f"refunded={refunded_total} expected_refund={len(settled) * 60} calls={usage['used_calls']}"
    )
    assert usage["used_tokens"] == expected_used
    assert usage["used_calls"] == 20
    assert refunded_total == len(settled) * 60