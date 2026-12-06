"""Quota domain service: configuration, atomic reservation, settlement, usage.

The hot path is a single Redis Lua call (app/lua/reserve.lua) which checks the
day/month token budget, the call budget and the optional per-user daily token
budget and then increments them in one atomic step. Settlement runs
app/lua/settle.lua, which refunds or tops up to the real usage and persists a
per-reservation settlement marker, so a repeated settlement replays the first
result instead of refunding twice.
"""
from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.request_context import get_request_id
from app.core.timeutil import period_window, seconds_until, utcnow
from app.models.quota import GwFeatureQuota
from app.schemas.quota import CompleteRequest, QuotaUpsert, ReserveRequest, SettleRequest
from app.services import scripts
from app.services.audit import record_audit, serialize_quota
from app.services.event_bus import event_bus
from app.services.identity import Principal
from app.services.redis_client import get_redis
from app.services.upstream_stub import complete as upstream_complete

WARNING_TOPIC = "gw.quota.warning"
KEY_GRACE_SECONDS = 120


@dataclass
class ReserveResult:
    reservation_id: uuid.UUID
    feature_code: str
    period: str
    window: str
    window_start: datetime
    reset_at: datetime
    reserved_tokens: int
    reserved_calls: int
    token_limit: int
    call_limit: int
    per_user_daily_tokens: int | None
    used_tokens: int
    used_calls: int
    used_user_tokens: int | None
    over_quota: bool
    warning_emitted: bool
    prompt_tokens: int = field(default=0)


@dataclass
class SettleResult:
    reservation_id: uuid.UUID
    status: str
    reserved_tokens: int
    actual_tokens: int
    refunded_tokens: int
    used_tokens: int
    used_calls: int
    used_user_tokens: int | None
    over_quota: bool
    warning_emitted: bool


def estimate_prompt_tokens(text: str) -> int:
    """Cheap, deterministic prompt estimate (1 token per GW_PROMPT_CHARS_PER_TOKEN)."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / get_settings().prompt_chars_per_token))


def _active_quota(db: Session, org_id: uuid.UUID, feature_code: str) -> GwFeatureQuota | None:
    return db.scalar(
        select(GwFeatureQuota).where(
            GwFeatureQuota.org_id == org_id,
            GwFeatureQuota.feature_code == feature_code,
            GwFeatureQuota.deleted_at.is_(None),
        )
    )


def _ttl(reset_at: datetime, now: datetime) -> int:
    return seconds_until(reset_at, now) + KEY_GRACE_SECONDS


def _emit_warning(
    *,
    principal: Principal,
    quota: GwFeatureQuota,
    window: str,
    used_tokens: int,
    reset_at: datetime,
) -> None:
    token_limit = int(quota.token_limit)
    warn_ratio = float(Decimal(quota.warn_ratio))
    event_bus.publish(
        WARNING_TOPIC,
        {
            "org_id": str(principal.org_id),
            "site_id": str(principal.site_id),
            "feature_code": quota.feature_code,
            "period": quota.period,
            "window": window,
            "used_tokens": used_tokens,
            "token_limit": token_limit,
            "warn_ratio": warn_ratio,
            "threshold_tokens": int(token_limit * warn_ratio),
            "reset_at": reset_at.isoformat(),
            "request_id": get_request_id(),
        },
    )


def reserve(db: Session, principal: Principal, payload: ReserveRequest) -> ReserveResult:
    quota = _active_quota(db, principal.org_id, payload.feature_code)
    if quota is None:
        raise ApiError(
            404,
            "QUOTA_NOT_CONFIGURED",
            f"no active quota for feature {payload.feature_code!r}",
            details={"feature_code": payload.feature_code},
        )
    if quota.per_user_daily_tokens is not None and not payload.user_id:
        raise ApiError(
            400,
            "USER_ID_REQUIRED",
            "this quota defines per_user_daily_tokens, user_id is required",
            details={"feature_code": payload.feature_code},
        )

    settings = get_settings()
    now = utcnow()
    window_start, reset_at, window_label = period_window(quota.period, now, settings.quota_tz)
    _, day_end, day_label = period_window("day", now, settings.quota_tz)

    prompt_tokens = (
        payload.prompt_tokens if payload.prompt_tokens is not None else estimate_prompt_tokens(payload.prompt)
    )
    reserved_tokens = prompt_tokens + payload.max_tokens

    quota_key = scripts.key_quota(str(principal.org_id), quota.feature_code, quota.period, window_label)
    user_key = ""
    if quota.per_user_daily_tokens is not None and payload.user_id:
        user_key = scripts.key_user(str(principal.org_id), quota.feature_code, payload.user_id, day_label)
    warn_key = scripts.key_warn(quota_key)

    reservation_id = uuid.uuid4()
    reservation_key = scripts.key_reservation(str(reservation_id))
    quota_ttl = _ttl(reset_at, now)
    user_ttl = _ttl(day_end, now)

    args = [
        reserved_tokens,
        1,
        int(quota.token_limit),
        int(quota.call_limit),
        int(quota.per_user_daily_tokens or 0),
        float(Decimal(quota.warn_ratio)),
        "1" if quota.hard_reject else "0",
        quota_ttl,
        user_ttl,
        settings.reservation_ttl_seconds,
        quota.feature_code,
        str(principal.org_id),
        payload.user_id or "",
        quota.period,
        window_label,
        reset_at.isoformat(),
    ]
    try:
        reply = scripts.reserve_script()(
            keys=[quota_key, user_key, warn_key, reservation_key],
            args=args,
            client=get_redis(),
        )
    except RedisError as exc:
        raise ApiError(503, "QUOTA_BACKEND_UNAVAILABLE", "quota store is unavailable") from exc

    allowed = int(reply[0])
    reason = str(reply[1])
    used_tokens = int(reply[2])
    used_calls = int(reply[3])
    used_user_tokens = int(reply[4]) if user_key else None
    warning_emitted = bool(int(reply[5]))
    over_quota = bool(int(reply[6]))

    if not allowed:
        retry_after = seconds_until(reset_at, now)
        raise ApiError(
            429,
            "QUOTA_EXCEEDED",
            f"feature quota exceeded ({reason})",
            details={
                "feature_code": quota.feature_code,
                "period": quota.period,
                "reason": reason,
                "reset_at": reset_at.isoformat(),
                "token_limit": int(quota.token_limit),
                "call_limit": int(quota.call_limit),
                "used_tokens": used_tokens,
                "used_calls": used_calls,
                "requested_tokens": reserved_tokens,
                "requested_calls": 1,
            },
            headers={"Retry-After": str(retry_after)},
        )

    if warning_emitted:
        _emit_warning(
            principal=principal,
            quota=quota,
            window=window_label,
            used_tokens=used_tokens,
            reset_at=reset_at,
        )

    return ReserveResult(
        reservation_id=reservation_id,
        feature_code=quota.feature_code,
        period=quota.period,
        window=window_label,
        window_start=window_start,
        reset_at=reset_at,
        reserved_tokens=reserved_tokens,
        reserved_calls=1,
        token_limit=int(quota.token_limit),
        call_limit=int(quota.call_limit),
        per_user_daily_tokens=None
        if quota.per_user_daily_tokens is None
        else int(quota.per_user_daily_tokens),
        used_tokens=used_tokens,
        used_calls=used_calls,
        used_user_tokens=used_user_tokens,
        over_quota=over_quota,
        warning_emitted=warning_emitted,
        prompt_tokens=prompt_tokens,
    )


def _settle_replay(principal: Principal, payload: SettleRequest, marker: dict[str, str]) -> SettleResult:
    """Rebuild the first settlement result from its idempotency marker."""
    if marker.get("org_id") != str(principal.org_id):
        raise ApiError(404, "RESERVATION_NOT_FOUND", "reservation belongs to another organisation")
    user_key = marker.get("user_key", "")
    return SettleResult(
        reservation_id=payload.reservation_id,
        status="settled",
        reserved_tokens=int(marker["reserved_tokens"]),
        actual_tokens=int(marker["actual_tokens"]),
        refunded_tokens=int(marker["refunded_tokens"]),
        used_tokens=int(marker["used_tokens"]),
        used_calls=int(marker["used_calls"]),
        used_user_tokens=int(marker["used_user_tokens"]) if user_key else None,
        over_quota=bool(int(marker.get("over_quota", "0"))),
        warning_emitted=bool(int(marker.get("warn_new", "0"))),
    )


def settle(db: Session, principal: Principal, payload: SettleRequest) -> SettleResult:
    redis = get_redis()
    reservation_key = scripts.key_reservation(str(payload.reservation_id))
    marker_key = scripts.key_settle_marker(str(payload.reservation_id))

    # A settlement marker means this reservation was already settled: replay
    # the first result verbatim instead of refunding a second time. The marker
    # is written atomically with the counter update (app/lua/settle.lua), so a
    # concurrent duplicate can never slip between the check and the refund.
    marker = redis.hgetall(marker_key)
    if marker:
        return _settle_replay(principal, payload, marker)

    data = redis.hgetall(reservation_key)
    if not data:
        # Another request may have completed the settlement between our marker
        # lookup and this read (marker written, reservation deleted). Re-check
        # the marker before reporting the reservation as unknown.
        marker = redis.hgetall(marker_key)
        if marker:
            return _settle_replay(principal, payload, marker)
        raise ApiError(
            409,
            "RESERVATION_NOT_FOUND",
            "reservation is unknown or has already been settled",
            details={"reservation_id": str(payload.reservation_id)},
        )
    if data.get("org_id") != str(principal.org_id):
        raise ApiError(404, "RESERVATION_NOT_FOUND", "reservation belongs to another organisation")

    reserved_tokens = int(data["tokens"])
    actual_tokens = payload.actual_prompt_tokens + payload.actual_completion_tokens
    token_limit = int(float(data["token_limit"]))
    warn_ratio = float(data["warn_ratio"])
    quota_ttl = int(float(data["quota_ttl"]))
    user_ttl = int(float(data["user_ttl"]))
    user_key = data.get("user_key", "")

    keys = [reservation_key, data["quota_key"], user_key, data["warn_key"], marker_key]
    args = [
        actual_tokens,
        token_limit,
        warn_ratio,
        quota_ttl,
        user_ttl,
        get_settings().settle_marker_ttl_seconds,
        str(principal.org_id),
    ]
    try:
        reply = scripts.settle_script()(keys=keys, args=args, client=redis)
    except RedisError as exc:
        raise ApiError(503, "QUOTA_BACKEND_UNAVAILABLE", "quota store is unavailable") from exc

    status = int(reply[0])
    if status == 0:
        raise ApiError(
            409,
            "RESERVATION_NOT_FOUND",
            "reservation is unknown or has already been settled",
            details={"reservation_id": str(payload.reservation_id)},
        )

    # status 1 = first settlement applied; status 2 = another request settled
    # this reservation between the marker lookup and the script call, so the
    # script returns the values the winner persisted.
    used_tokens = int(reply[4])
    used_calls = int(reply[5])
    used_user_tokens = int(reply[6]) if user_key else None
    warning_emitted = bool(int(reply[7]))
    over_quota = bool(int(reply[8]))

    # Only the winning request publishes the warning event; replays read the
    # stored flag and must not send a duplicate.
    if status == 1 and warning_emitted:
        quota = GwFeatureQuota(
            feature_code=data["feature_code"],
            org_id=uuid.UUID(data["org_id"]),
            site_id=principal.site_id,
            period=data["period"],
            token_limit=token_limit,
            call_limit=0,
            warn_ratio=Decimal(str(warn_ratio)),
            hard_reject=True,
        )
        _emit_warning(
            principal=principal,
            quota=quota,
            window=data["window"],
            used_tokens=used_tokens,
            reset_at=datetime.fromisoformat(data["reset_at"]),
        )

    return SettleResult(
        reservation_id=payload.reservation_id,
        status="settled",
        reserved_tokens=int(reply[1]),
        actual_tokens=int(reply[2]),
        refunded_tokens=int(reply[3]),
        used_tokens=used_tokens,
        used_calls=used_calls,
        used_user_tokens=used_user_tokens,
        over_quota=over_quota,
        warning_emitted=warning_emitted,
    )


def complete(db: Session, principal: Principal, payload: CompleteRequest) -> tuple[ReserveResult, str, SettleResult]:
    reservation = reserve(
        db,
        principal,
        ReserveRequest(
            feature_code=payload.feature_code,
            user_id=payload.user_id,
            prompt=payload.prompt,
            max_tokens=payload.max_tokens,
        ),
    )
    text, completion_tokens = upstream_complete(payload.prompt, payload.max_tokens)
    settled = settle(
        db,
        principal,
        SettleRequest(
            reservation_id=reservation.reservation_id,
            actual_prompt_tokens=reservation.prompt_tokens,
            actual_completion_tokens=completion_tokens,
        ),
    )
    return reservation, text, settled


def list_quotas(db: Session, principal: Principal) -> list[GwFeatureQuota]:
    return list(
        db.scalars(
            select(GwFeatureQuota)
            .where(GwFeatureQuota.org_id == principal.org_id, GwFeatureQuota.deleted_at.is_(None))
            .order_by(GwFeatureQuota.feature_code)
        )
    )


def upsert_quota(
    db: Session,
    principal: Principal,
    feature_code: str,
    payload: QuotaUpsert,
    *,
    operator: str,
    request_id: str,
) -> GwFeatureQuota:
    quota = _active_quota(db, principal.org_id, feature_code)
    before = serialize_quota(quota)
    now = utcnow()
    if quota is None:
        quota = GwFeatureQuota(
            org_id=principal.org_id,
            site_id=principal.site_id,
            feature_code=feature_code,
            period=payload.period,
            token_limit=payload.token_limit,
            call_limit=payload.call_limit,
            per_user_daily_tokens=payload.per_user_daily_tokens,
            warn_ratio=Decimal(str(payload.warn_ratio)),
            hard_reject=payload.hard_reject,
            created_by=operator,
            updated_at=now,
        )
        db.add(quota)
        action = "create"
    else:
        quota.period = payload.period
        quota.token_limit = payload.token_limit
        quota.call_limit = payload.call_limit
        quota.per_user_daily_tokens = payload.per_user_daily_tokens
        quota.warn_ratio = Decimal(str(payload.warn_ratio))
        quota.hard_reject = payload.hard_reject
        quota.updated_at = now
        action = "update"

    try:
        db.flush()
        record_audit(
            db,
            org_id=principal.org_id,
            quota_id=quota.id,
            feature_code=feature_code,
            action=action,
            before=before,
            after=serialize_quota(quota),
            operator=operator,
            request_id=request_id,
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(409, "QUOTA_CONFLICT", "concurrent configuration change, please retry") from exc
    db.refresh(quota)
    return quota


def soft_delete_quota(
    db: Session,
    principal: Principal,
    feature_code: str,
    *,
    operator: str,
    request_id: str,
) -> None:
    quota = _active_quota(db, principal.org_id, feature_code)
    if quota is None:
        raise ApiError(
            404,
            "QUOTA_NOT_CONFIGURED",
            f"no active quota for feature {feature_code!r}",
            details={"feature_code": feature_code},
        )
    before = serialize_quota(quota)
    quota.deleted_at = utcnow()
    quota.updated_at = quota.deleted_at
    db.flush()
    record_audit(
        db,
        org_id=principal.org_id,
        quota_id=quota.id,
        feature_code=feature_code,
        action="soft_delete",
        before=before,
        after=serialize_quota(quota),
        operator=operator,
        request_id=request_id,
    )
    db.commit()


def get_usage(
    db: Session, principal: Principal, feature_code: str, user_id: str | None = None
) -> dict[str, Any]:
    quota = _active_quota(db, principal.org_id, feature_code)
    if quota is None:
        raise ApiError(
            404,
            "QUOTA_NOT_CONFIGURED",
            f"no active quota for feature {feature_code!r}",
            details={"feature_code": feature_code},
        )
    settings = get_settings()
    now = utcnow()
    window_start, reset_at, window_label = period_window(quota.period, now, settings.quota_tz)
    quota_key = scripts.key_quota(str(principal.org_id), feature_code, quota.period, window_label)
    redis = get_redis()
    used_tokens = int(redis.hget(quota_key, "tokens") or 0)
    used_calls = int(redis.hget(quota_key, "calls") or 0)
    warned = bool(redis.exists(scripts.key_warn(quota_key)))
    used_user_tokens = None
    if user_id:
        _, _, day_label = period_window("day", now, settings.quota_tz)
        used_user_tokens = int(redis.get(scripts.key_user(str(principal.org_id), feature_code, user_id, day_label)) or 0)
    return {
        "feature_code": feature_code,
        "period": quota.period,
        "window": window_label,
        "window_start": window_start,
        "reset_at": reset_at,
        "token_limit": int(quota.token_limit),
        "call_limit": int(quota.call_limit),
        "per_user_daily_tokens": None
        if quota.per_user_daily_tokens is None
        else int(quota.per_user_daily_tokens),
        "warn_ratio": float(Decimal(quota.warn_ratio)),
        "hard_reject": bool(quota.hard_reject),
        "used_tokens": used_tokens,
        "used_calls": used_calls,
        "used_user_tokens": used_user_tokens,
        "warning_emitted": warned,
    }