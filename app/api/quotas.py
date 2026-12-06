"""Quota administration endpoints (gateway administrators only for writes)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_principal, require_admin
from app.core.request_context import get_request_id
from app.schemas.quota import QuotaOut, QuotaUpsert
from app.services import quota_service
from app.services.identity import Principal

router = APIRouter(prefix="/api/gw/quotas", tags=["quota-admin"])

FEATURE_CODE = Path(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_.-]*$")


@router.get("", response_model=list[QuotaOut])
def list_quotas(
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> list[QuotaOut]:
    rows = quota_service.list_quotas(db, principal)
    return [QuotaOut.model_validate(row) for row in rows]


@router.get("/{feature_code}/usage")
def get_usage(
    feature_code: str = FEATURE_CODE,
    user_id: str | None = Query(default=None, max_length=64),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict:
    return quota_service.get_usage(db, principal, feature_code, user_id)


@router.put("/{feature_code}", response_model=QuotaOut)
def put_quota(
    payload: QuotaUpsert,
    feature_code: str = FEATURE_CODE,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> QuotaOut:
    quota = quota_service.upsert_quota(
        db,
        principal,
        feature_code,
        payload,
        operator=principal.user_id,
        request_id=get_request_id(),
    )
    return QuotaOut.model_validate(quota)


@router.delete("/{feature_code}", status_code=204)
def delete_quota(
    feature_code: str = FEATURE_CODE,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> Response:
    quota_service.soft_delete_quota(
        db,
        principal,
        feature_code,
        operator=principal.user_id,
        request_id=get_request_id(),
    )
    return Response(status_code=204)
