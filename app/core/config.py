"""Runtime configuration. Everything comes from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:  # pragma: no cover - defensive
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from exc


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str
    quota_tz: str
    event_log_path: str | None
    admin_token: str | None
    admin_operator: str = "gateway-admin"
    default_warn_ratio: float = 0.8
    settle_marker_ttl_seconds: int = 604800
    reservation_ttl_seconds: int = 7200
    prompt_chars_per_token: int = 4


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        database_url=os.getenv(
            "DATABASE_URL",
            "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/postgres",
        ),
        redis_url=os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
        quota_tz=os.getenv("GW_QUOTA_TZ", "UTC"),
        event_log_path=os.getenv("GW_EVENT_LOG_PATH") or None,
        admin_token=os.getenv("GW_ADMIN_TOKEN") or None,
        admin_operator=os.getenv("GW_ADMIN_OPERATOR", "gateway-admin"),
        default_warn_ratio=float(os.getenv("GW_DEFAULT_WARN_RATIO", "0.8")),
        settle_marker_ttl_seconds=_int("GW_SETTLE_MARKER_TTL_SECONDS", 604800),
        reservation_ttl_seconds=_int("GW_RESERVATION_TTL_SECONDS", 7200),
        prompt_chars_per_token=_int("GW_PROMPT_CHARS_PER_TOKEN", 4),
    )