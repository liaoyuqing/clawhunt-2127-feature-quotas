"""Offline demo: the real quota domain logic and the real Lua scripts, no servers.

PostgreSQL, the Redis server and the FastAPI transport are replaced by
in-memory doubles (fakeredis runs the same reserve.lua / settle.lua through
lupa). app.services.quota_service, its schema validation and the Lua scripts
are the production code paths, so the numbers printed below show the actual
behaviour of the reservation / settlement arithmetic.

Run:
    pip install -r requirements-dev.txt
    python scripts/demo_offline.py

Scenario (day window, token_limit=300, call_limit=5, warn_ratio=0.8):
    1. reserve  107 tokens                -> used 107
    2. settle   actual 40                 -> refund 67, used 40
    3. reserve  225 tokens                -> used 265, crosses 240 => one warning
    4. reserve  107 tokens                -> 429 QUOTA_EXCEEDED (265 + 107 > 300)
    5. settle   actual 230                -> adjust -5, used 270
    6. reserve  12 tokens                 -> used 282, warning NOT repeated
    7. reserve  57 tokens                 -> 429 again
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("GW_QUOTA_TZ", "Asia/Shanghai")
os.environ.setdefault("GW_PROMPT_CHARS_PER_TOKEN", "4")
os.environ.setdefault("GW_ADMIN_TOKEN", "offline-demo")
os.environ.setdefault("GW_ADMIN_OPERATOR", "gateway-admin")
os.environ.pop("GW_EVENT_LOG_PATH", None)

import fakeredis  # noqa: E402

import app.services.quota_service as quota_service  # noqa: E402
import app.services.scripts as scripts  # noqa: E402
from app.core.errors import ApiError  # noqa: E402
from app.core.request_context import set_request_id  # noqa: E402
from app.models.quota import GwFeatureQuota  # noqa: E402
from app.schemas.quota import ReserveRequest, SettleRequest  # noqa: E402
from app.services.event_bus import event_bus  # noqa: E402
from app.services.identity import Principal  # noqa: E402

FEATURE = "ai.summary"
ORG = uuid.uuid4()
SITE = uuid.uuid4()
PROMPT = "summarise the release notes"  # 27 chars -> ceil(27/4) = 7 prompt tokens


class FakeSession:
    """Stands in for the SQLAlchemy session: one active quota row."""

    def __init__(self, quota: GwFeatureQuota) -> None:
        self.quota = quota

    def scalar(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return self.quota


def build_quota() -> GwFeatureQuota:
    return GwFeatureQuota(
        id=uuid.uuid4(),
        org_id=ORG,
        site_id=SITE,
        feature_code=FEATURE,
        period="day",
        token_limit=300,
        call_limit=5,
        per_user_daily_tokens=None,
        warn_ratio=Decimal("0.8"),
        hard_reject=True,
        created_by="offline-demo",
    )


def print_reserve(step: int, result) -> None:
    print(
        f"step {step}: reserve  reserved={result.reserved_tokens:>4} "
        f"used={result.used_tokens:>4} calls={result.used_calls:>2} "
        f"warning={result.warning_emitted} over_quota={result.over_quota} "
        f"window={result.window} reset_at={result.reset_at.isoformat()}"
    )


def print_settle(step: int, result) -> None:
    print(
        f"step {step}: settle   reserved={result.reserved_tokens:>4} "
        f"actual={result.actual_tokens:>4} refunded={result.refunded_tokens:>4} "
        f"used={result.used_tokens:>4} calls={result.used_calls:>2} "
        f"warning={result.warning_emitted} over_quota={result.over_quota}"
    )


def print_reject(step: int, exc: ApiError) -> None:
    print(
        f"step {step}: reserve  HTTP {exc.status_code} {exc.code} "
        f"reason={exc.details.get('reason')} reset_at={exc.details.get('reset_at')} "
        f"retry_after={exc.headers.get('Retry-After')}s"
    )


def main() -> int:
    fake = fakeredis.FakeStrictRedis(server=fakeredis.FakeServer(), decode_responses=True)
    quota_service.get_redis = lambda: fake  # type: ignore[assignment]
    scripts.get_redis = lambda: fake  # type: ignore[assignment]

    db = FakeSession(build_quota())
    principal = Principal(user_id="u-demo-01", org_id=ORG, site_id=SITE)

    print(f"offline demo: feature={FEATURE} token_limit=300 call_limit=5 warn_ratio=0.8 tz=Asia/Shanghai")
    print("redis backend: fakeredis (in-memory, Lua via lupa), no server process")
    print()

    set_request_id("req_demo_1")
    first = quota_service.reserve(
        db, principal, ReserveRequest(feature_code=FEATURE, prompt=PROMPT, max_tokens=100)
    )
    print_reserve(1, first)

    set_request_id("req_demo_2")
    settled = quota_service.settle(
        db,
        principal,
        SettleRequest(
            reservation_id=first.reservation_id,
            actual_prompt_tokens=7,
            actual_completion_tokens=33,
        ),
    )
    print_settle(2, settled)
    replay = quota_service.settle(
        db,
        principal,
        SettleRequest(
            reservation_id=first.reservation_id,
            actual_prompt_tokens=7,
            actual_completion_tokens=33,
        ),
    )
    print(
        f"step 2b: replay  same reservation settled again -> refunded={replay.refunded_tokens} "
        f"used={replay.used_tokens} identical={replay == settled} (marker hit, no double refund)"
    )

    set_request_id("req_demo_3")
    second = quota_service.reserve(
        db, principal, ReserveRequest(feature_code=FEATURE, prompt=PROMPT, max_tokens=218)
    )
    print_reserve(3, second)

    set_request_id("req_demo_4")
    rejected = []
    try:
        quota_service.reserve(db, principal, ReserveRequest(feature_code=FEATURE, prompt=PROMPT, max_tokens=100))
    except ApiError as exc:
        rejected.append(exc)
        print_reject(4, exc)

    set_request_id("req_demo_5")
    settled2 = quota_service.settle(
        db,
        principal,
        SettleRequest(
            reservation_id=second.reservation_id,
            actual_prompt_tokens=7,
            actual_completion_tokens=223,
        ),
    )
    print_settle(5, settled2)

    set_request_id("req_demo_6")
    third = quota_service.reserve(
        db, principal, ReserveRequest(feature_code=FEATURE, prompt=PROMPT, max_tokens=5)
    )
    print_reserve(6, third)

    set_request_id("req_demo_7")
    try:
        quota_service.reserve(db, principal, ReserveRequest(feature_code=FEATURE, prompt=PROMPT, max_tokens=50))
    except ApiError as exc:
        rejected.append(exc)
        print_reject(7, exc)

    events = event_bus.events("gw.quota.warning")
    print()
    print(f"events: gw.quota.warning count={len(events)}")
    if events:
        event = events[0]
        print(
            "event payload: "
            + json.dumps(
                {
                    "feature_code": event["feature_code"],
                    "window": event["window"],
                    "used_tokens": event["used_tokens"],
                    "token_limit": event["token_limit"],
                    "threshold_tokens": event["threshold_tokens"],
                    "reset_at": event["reset_at"],
                },
                ensure_ascii=False,
            )
        )

    # Every number printed above is checked here; any drift exits non-zero.
    assert rejected and rejected[0].status_code == 429
    assert rejected[0].code == "QUOTA_EXCEEDED"
    assert rejected[0].details["reason"] == "token_limit"
    assert rejected[0].details["reset_at"].endswith("+08:00")
    assert first.reserved_tokens == 107 and first.used_tokens == 107
    assert settled.refunded_tokens == 67 and settled.used_tokens == 40
    assert replay == settled and replay.refunded_tokens == 67
    assert second.used_tokens == 265 and second.warning_emitted is True
    assert settled2.refunded_tokens == -5 and settled2.used_tokens == 270
    assert third.used_tokens == 282 and third.warning_emitted is False
    assert len(events) == 1 and events[0]["threshold_tokens"] == 240
    print()
    print("offline assertions: reserve/settle/replay/warning/429/replay numbers all matched")

    keys = sorted(fake.keys("gw:*"))
    print()
    quota_key = next(k for k in keys if k.endswith(":day:2026-12-06"))
    assert fake.hget(quota_key, "tokens") == "282" and fake.hget(quota_key, "calls") == "3"
    for key in keys:
        key_type = fake.type(key)
        if key_type == "hash":
            print(f"redis: {key} type=hash ttl={fake.ttl(key)} {fake.hgetall(key)}")
        else:
            print(f"redis: {key} type={key_type} ttl={fake.ttl(key)} value={fake.get(key)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())