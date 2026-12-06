"""create gw_feature_quotas and gw_quota_audit_logs

Revision ID: 20261206_0001
Revises:
Create Date: 2026-12-06 10:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261206_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "gw_feature_quotas",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("feature_code", sa.String(length=64), nullable=False),
        sa.Column("period", sa.String(length=8), nullable=False),
        sa.Column("token_limit", sa.BigInteger(), nullable=False),
        sa.Column("call_limit", sa.BigInteger(), nullable=False),
        sa.Column("per_user_daily_tokens", sa.BigInteger(), nullable=True),
        sa.Column("warn_ratio", sa.Numeric(precision=4, scale=3), nullable=False, server_default=sa.text("0.8")),
        sa.Column("hard_reject", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("created_by", sa.String(length=128), nullable=False, server_default=sa.text("'system'")),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("period IN ('day', 'month')", name="ck_gw_feature_quotas_period"),
        sa.CheckConstraint("token_limit >= 0", name="ck_gw_feature_quotas_token_limit"),
        sa.CheckConstraint("call_limit >= 0", name="ck_gw_feature_quotas_call_limit"),
        sa.CheckConstraint(
            "per_user_daily_tokens IS NULL OR per_user_daily_tokens >= 0",
            name="ck_gw_feature_quotas_per_user_daily_tokens",
        ),
        sa.CheckConstraint(
            "warn_ratio >= 0 AND warn_ratio <= 1",
            name="ck_gw_feature_quotas_warn_ratio",
        ),
    )
    op.create_index(
        "uq_gw_feature_quotas_active_org_feature",
        "gw_feature_quotas",
        ["org_id", "feature_code"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "gw_quota_audit_logs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "quota_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("gw_feature_quotas.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("feature_code", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("before_value", postgresql.JSONB(), nullable=True),
        sa.Column("after_value", postgresql.JSONB(), nullable=True),
        sa.Column("operator", sa.String(length=128), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_gw_quota_audit_logs_org_feature",
        "gw_quota_audit_logs",
        ["org_id", "feature_code", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_gw_quota_audit_logs_org_feature", table_name="gw_quota_audit_logs")
    op.drop_table("gw_quota_audit_logs")
    op.drop_index(
        "uq_gw_feature_quotas_active_org_feature",
        table_name="gw_feature_quotas",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_table("gw_feature_quotas")
