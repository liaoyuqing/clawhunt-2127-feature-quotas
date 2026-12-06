"""Quota window maths. Every window is aligned to GW_QUOTA_TZ."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:  # pragma: no cover - fallback for images without tzdata
        return ZoneInfo("UTC")


def period_window(period: str, now: datetime, tz_name: str) -> tuple[datetime, datetime, str]:
    """Return (start, end, label) of the window containing the instant now.

    The end value is the reset instant: the first second of the next period.
    """
    tz = _zone(tz_name)
    local = now.astimezone(tz)
    if period == "day":
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        label = start.strftime("%Y-%m-%d")
    elif period == "month":
        start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = (start + timedelta(days=32)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        label = start.strftime("%Y-%m")
    else:  # pragma: no cover - guarded by the DB check constraint
        raise ValueError(f"unsupported period {period!r}")
    return start, end, label


def seconds_until(moment: datetime, now: datetime) -> int:
    return max(1, int((moment - now).total_seconds()))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
