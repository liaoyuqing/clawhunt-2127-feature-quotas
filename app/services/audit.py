"""Helpers for the append-only quota audit trail."""
from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.models.quota import GwFeatureQuota, GwQuotaAuditLog


def serialize_quota(quota: GwFeatureQuota | None) -> dict[str, Any] | None:
    if quota is None:
        return None
    return {
        "id": str(quota.id),
        "org_id": str(quota.org_id),
        "site_id": str(quota.site_id),
        "feature_code": quota.feature_code,
        "period": quota.period,
        "token_limit": int(quota.token_limit),
        "call_limit": int(quota.call_limit),
        "per_user_daily_tokens": None
        if quota.per_user_daily_tokens is None
        else int(quota.per_user_daily_tokens),
        "warn_ratio": float(Decimal(quota.warn_ratio)),
        "hard_reject": bool(quota.hard_reject),
        "deleted_at": quota.deleted_at.isoformat() if quota.deleted_at else None,
    }


def record_audit(
    db: Session,
    *,
    org_id: uuid.UUID,
    quota_id: uuid.UUID | None,
    feature_code: str,
    action: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    operator: str,
    request_id: str,
) -> GwQuotaAuditLog:
    row = GwQuotaAuditLog(
        org_id=org_id,
        quota_id=quota_id,
        feature_code=feature_code,
        action=action,
        before_value=before,
        after_value=after,
        operator=operator,
        request_id=request_id,
    )
    db.add(row)
    return row
