"""Lua script registry. Scripts are loaded from app/lua at first use."""
from __future__ import annotations

from pathlib import Path

from redis.commands.core import Script

from app.services.redis_client import get_redis

LUA_DIR = Path(__file__).resolve().parent.parent / "lua"

_reserve: Script | None = None
_settle: Script | None = None


def reserve_script() -> Script:
    global _reserve
    if _reserve is None:
        _reserve = get_redis().register_script((LUA_DIR / "reserve.lua").read_text(encoding="utf-8"))
    return _reserve


def settle_script() -> Script:
    global _settle
    if _settle is None:
        _settle = get_redis().register_script((LUA_DIR / "settle.lua").read_text(encoding="utf-8"))
    return _settle


def key_quota(org_id: str, feature_code: str, period: str, window: str) -> str:
    return f"gw:quota:{org_id}:{feature_code}:{period}:{window}"


def key_user(org_id: str, feature_code: str, user_id: str, day: str) -> str:
    return f"gw:quota:user:{org_id}:{feature_code}:{day}:{user_id}"


def key_warn(quota_key: str) -> str:
    return f"{quota_key}:warned"


def key_reservation(reservation_id: str) -> str:
    return f"gw:resv:{reservation_id}"


def key_settle_marker(reservation_id: str) -> str:
    return f"gw:quota:settle:{reservation_id}"