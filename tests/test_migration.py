"""The schema exists because the Alembic migration ran, not because of create_all."""
from __future__ import annotations

from sqlalchemy import inspect, text

from app.core.db import get_engine
from app.models.quota import Base


def test_alembic_head_is_applied():
    with get_engine().connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert version == "20261206_0001"


def test_gw_feature_quotas_columns():
    inspector = inspect(get_engine())
    columns = {column["name"] for column in inspector.get_columns("gw_feature_quotas")}
    expected = {
        "id",
        "org_id",
        "site_id",
        "feature_code",
        "period",
        "token_limit",
        "call_limit",
        "per_user_daily_tokens",
        "warn_ratio",
        "hard_reject",
        "created_at",
        "created_by",
        "updated_at",
        "deleted_at",
    }
    assert expected <= columns

    defaults = {column["name"]: column["default"] for column in inspector.get_columns("gw_feature_quotas")}
    assert "0.8" in str(defaults["warn_ratio"])
    assert "true" in str(defaults["hard_reject"]).lower()


def test_soft_delete_unique_index_is_partial():
    with get_engine().connect() as conn:
        indexdef = conn.execute(
            text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE tablename = 'gw_feature_quotas' "
                "AND indexname = 'uq_gw_feature_quotas_active_org_feature'"
            )
        ).scalar_one()
    assert "UNIQUE INDEX" in indexdef
    assert "deleted_at IS NULL" in indexdef


def test_audit_table_exists():
    inspector = inspect(get_engine())
    columns = {column["name"] for column in inspector.get_columns("gw_quota_audit_logs")}
    assert {"id", "quota_id", "feature_code", "action", "before_value", "after_value", "operator", "request_id", "created_at"} <= columns


def test_model_metadata_matches_migration_table_names():
    assert "gw_feature_quotas" in Base.metadata.tables
    assert "gw_quota_audit_logs" in Base.metadata.tables
