"""ORM models for gw_feature_quotas and its audit trail."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class GwFeatureQuota(Base):
    """One active quota per (org_id, feature_code). Soft delete via deleted_at."""

    __tablename__ = "gw_feature_quotas"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    feature_code: Mapped[str] = mapped_column(String(64), nullable=False)
    period: Mapped[str] = mapped_column(String(8), nullable=False)
    token_limit: Mapped[int] = mapped_column(BigInteger, nullable=False)
    call_limit: Mapped[int] = mapped_column(BigInteger, nullable=False)
    per_user_daily_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    warn_ratio: Mapped[float] = mapped_column(Numeric(4, 3), nullable=False, server_default=text("0.8"))
    hard_reject: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[str] = mapped_column(String(128), nullable=False, server_default=text("'system'"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("period IN ('day', 'month')", name="ck_gw_feature_quotas_period"),
        CheckConstraint("token_limit >= 0", name="ck_gw_feature_quotas_token_limit"),
        CheckConstraint("call_limit >= 0", name="ck_gw_feature_quotas_call_limit"),
        CheckConstraint(
            "per_user_daily_tokens IS NULL OR per_user_daily_tokens >= 0",
            name="ck_gw_feature_quotas_per_user_daily_tokens",
        ),
        CheckConstraint("warn_ratio >= 0 AND warn_ratio <= 1", name="ck_gw_feature_quotas_warn_ratio"),
        Index(
            "uq_gw_feature_quotas_active_org_feature",
            "org_id",
            "feature_code",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )


class GwQuotaAuditLog(Base):
    """Append-only audit trail for quota configuration changes."""

    __tablename__ = "gw_quota_audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    quota_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("gw_feature_quotas.id", ondelete="SET NULL"),
        nullable=True,
    )
    feature_code: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    before_value: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    after_value: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    operator: Mapped[str] = mapped_column(String(128), nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_gw_quota_audit_logs_org_feature", "org_id", "feature_code", "created_at"),
    )
