"""Event bus stub standing in for the platform message bus (dependency: S2-EVT).

The stub keeps the last 1000 events in memory and optionally mirrors them to a
JSONL file so a test or an operator can assert on gw.quota.warning deliveries.
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.config import get_settings


class EventBusStub:
    def __init__(self) -> None:
        self._events: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._path: Path | None = None
        self._path_ready = False

    def _ensure_path(self) -> Path | None:
        if self._path_ready:
            return self._path
        raw = get_settings().event_log_path
        if raw:
            path = Path(raw)
            if not path.is_absolute():
                path = Path.cwd() / path
            path.parent.mkdir(parents=True, exist_ok=True)
            self._path = path
        self._path_ready = True
        return self._path

    def publish(self, topic: str, payload: dict[str, Any]) -> dict[str, Any]:
        event = {
            "event_id": str(uuid.uuid4()),
            "topic": topic,
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            **payload,
        }
        with self._lock:
            self._events.append(event)
            if len(self._events) > 1000:
                del self._events[: len(self._events) - 1000]
            path = self._ensure_path()
            if path is not None:
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def events(self, topic: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            snapshot = list(self._events)
        if topic:
            snapshot = [event for event in snapshot if event.get("topic") == topic]
        return snapshot

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


event_bus = EventBusStub()
