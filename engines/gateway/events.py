"""In-process fan-out for live task events.

The dispatch loop publishes every engine event to all subscribers of that task;
``GET /v1/tasks/{id}/events`` is one subscriber.  Replay for a reconnecting
client is *not* handled here — it comes from the durable event log in
:mod:`engines.gateway.store`, so a Gateway restart loses nothing.
"""

from __future__ import annotations

import asyncio
from typing import Dict, List, Optional, Set

from engines.protocol.models import TaskEvent

#: Sentinel pushed to a subscriber to signal "no more events for this task".
CLOSE = None


class EventBus:
    """``task_id -> {queue}`` fan-out with bounded per-subscriber buffers."""

    def __init__(self, *, max_queue: int = 1000) -> None:
        self._subscribers: Dict[str, Set[asyncio.Queue]] = {}
        self._closed: Set[str] = set()
        self._max_queue = max_queue

    def subscribe(self, task_id: str) -> asyncio.Queue:
        """Return a fresh queue receiving every subsequent event for *task_id*."""
        queue: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue)
        self._subscribers.setdefault(task_id, set()).add(queue)
        return queue

    def unsubscribe(self, task_id: str, queue: asyncio.Queue) -> None:
        listeners = self._subscribers.get(task_id)
        if not listeners:
            return
        listeners.discard(queue)
        if not listeners:
            self._subscribers.pop(task_id, None)

    def publish(self, event: TaskEvent) -> None:
        """Non-blocking fan-out.  A slow subscriber drops its oldest event."""
        for queue in list(self._subscribers.get(event.task_id, ())):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:  # pragma: no cover - raced with a reader
                    pass
            queue.put_nowait(event)

    def close(self, task_id: str) -> None:
        """Mark the task finished; every current and future subscriber gets ``CLOSE``."""
        self._closed.add(task_id)
        for queue in list(self._subscribers.get(task_id, ())):
            queue.put_nowait(CLOSE)

    def is_closed(self, task_id: str) -> bool:
        return task_id in self._closed

    def subscriber_count(self, task_id: str) -> int:
        return len(self._subscribers.get(task_id, ()))

    def reopen(self, task_id: str) -> None:
        """A retried task starts a new stream; forget the closed marker."""
        self._closed.discard(task_id)

    def listeners(self) -> List[str]:
        return sorted(self._subscribers)
