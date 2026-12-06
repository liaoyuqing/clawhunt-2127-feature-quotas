"""Runtime endpoints: reserve before the model call, settle after it."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_principal
from app.schemas.quota import (
    CompleteOut,
    CompleteRequest,
    ReserveOut,
    ReserveRequest,
    SettleOut,
    SettleRequest,
)
from app.services import quota_service
from app.services.identity import Principal

router = APIRouter(prefix="/api/gw/inference", tags=["quota-runtime"])


def _reserve_out(result: quota_service.ReserveResult) -> ReserveOut:
    return ReserveOut(
        reservation_id=result.reservation_id,
        feature_code=result.feature_code,
        period=result.period,
        window=result.window,
        window_start=result.window_start,
        reset_at=result.reset_at,
        reserved_tokens=result.reserved_tokens,
        reserved_calls=result.reserved_calls,
        token_limit=result.token_limit,
        call_limit=result.call_limit,
        per_user_daily_tokens=result.per_user_daily_tokens,
        used_tokens=result.used_tokens,
        used_calls=result.used_calls,
        used_user_tokens=result.used_user_tokens,
        over_quota=result.over_quota,
        warning_emitted=result.warning_emitted,
    )


def _settle_out(result: quota_service.SettleResult) -> SettleOut:
    return SettleOut(
        reservation_id=result.reservation_id,
        status=result.status,
        reserved_tokens=result.reserved_tokens,
        actual_tokens=result.actual_tokens,
        refunded_tokens=result.refunded_tokens,
        used_tokens=result.used_tokens,
        used_calls=result.used_calls,
        used_user_tokens=result.used_user_tokens,
        over_quota=result.over_quota,
        warning_emitted=result.warning_emitted,
    )


@router.post("/reserve", response_model=ReserveOut)
def reserve(
    payload: ReserveRequest,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> ReserveOut:
    return _reserve_out(quota_service.reserve(db, principal, payload))


@router.post("/settle", response_model=SettleOut)
def settle(
    payload: SettleRequest,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> SettleOut:
    return _settle_out(quota_service.settle(db, principal, payload))


@router.post("/complete", response_model=CompleteOut)
def complete(
    payload: CompleteRequest,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> CompleteOut:
    reservation, text, settled = quota_service.complete(db, principal, payload)
    return CompleteOut(
        reservation_id=reservation.reservation_id,
        completion=text,
        quota=_reserve_out(reservation),
        settle=_settle_out(settled),
    )
