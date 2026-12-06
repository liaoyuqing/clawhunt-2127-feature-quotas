"""Read-only view of the event-bus stub, for operators and assertions."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.api.deps import require_admin
from app.services.event_bus import event_bus

router = APIRouter(prefix="/api/gw/events", tags=["events"])


@router.get("")
def list_events(
    topic: str | None = Query(default=None, max_length=128),
    _: object = Depends(require_admin),
) -> dict:
    items = event_bus.events(topic)
    return {"count": len(items), "items": items}
