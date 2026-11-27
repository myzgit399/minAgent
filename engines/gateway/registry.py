"""Engine Registry (PAF §6.1 Engine Registry).

Registration is idempotent and refreshable: an engine that restarts calls
``POST /v1/engines`` again with the same ``engine_id`` and its capabilities,
status and last-seen timestamp are replaced.  Nothing here caches a task — the
Registry only answers "which engines exist, where do they listen, what can they
do, and are they alive".
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional

from engines.protocol.errors import EngineNotFound
from engines.protocol.models import EngineCapability, EngineInfo, EngineStatus, isoformat, utcnow


class EngineRegistry:
    """In-memory engine directory.

    Deliberately not persisted: a stale registration pointing at a dead port
    is worse than an empty registry, and engines re-register on start (the
    Gateway's startup probe covers the race).
    """

    def __init__(self) -> None:
        self._engines: Dict[str, EngineInfo] = {}

    # -- registration ----------------------------------------------------
    def register(self, info: EngineInfo, *, endpoint: Optional[str] = None) -> EngineInfo:
        """Create or refresh an engine entry; returns the stored copy."""
        stored = info.model_copy(deep=True)
        if endpoint:
            stored.endpoint = endpoint
        if not stored.endpoint:
            raise ValueError(f"engine {info.engine_id!r} registered without an endpoint")
        stored.last_seen = isoformat(utcnow())
        stored.status = EngineStatus.AVAILABLE if stored.status is EngineStatus.UNAVAILABLE else stored.status
        self._engines[stored.engine_id] = stored
        return stored.model_copy(deep=True)

    def unregister(self, engine_id: str) -> bool:
        return self._engines.pop(engine_id, None) is not None

    # -- lookup ----------------------------------------------------------
    def get(self, engine_id: str) -> EngineInfo:
        info = self._engines.get(engine_id)
        if info is None:
            raise EngineNotFound(f"engine {engine_id!r} is not registered")
        return info.model_copy(deep=True)

    def find(self, engine_id: str) -> Optional[EngineInfo]:
        info = self._engines.get(engine_id)
        return info.model_copy(deep=True) if info else None

    def list(self) -> List[EngineInfo]:
        return [info.model_copy(deep=True) for info in self._engines.values()]

    def with_capability(self, capability: EngineCapability) -> List[EngineInfo]:
        """Engines advertising *capability*, available ones first (Model Router hint)."""
        matches = [info for info in self._engines.values() if capability in info.capabilities]
        return [info.model_copy(deep=True) for info in sorted(matches, key=_availability_rank)]

    # -- liveness --------------------------------------------------------
    def heartbeat(self, engine_id: str, *, status: Optional[EngineStatus] = None) -> EngineInfo:
        info = self.get(engine_id)
        info.heartbeat += 1
        info.last_seen = isoformat(utcnow())
        if status is not None:
            info.status = status
        self._engines[engine_id] = info
        return info.model_copy(deep=True)

    def mark_unavailable(self, engine_id: str) -> None:
        info = self._engines.get(engine_id)
        if info is not None:
            info.status = EngineStatus.UNAVAILABLE
            info.last_seen = isoformat(utcnow())

    def available(self) -> Iterable[EngineInfo]:
        return [info for info in self._engines.values() if info.status is EngineStatus.AVAILABLE]

    def __len__(self) -> int:
        return len(self._engines)

    def __contains__(self, engine_id: object) -> bool:
        return engine_id in self._engines


def _availability_rank(info: EngineInfo) -> int:
    return {
        EngineStatus.AVAILABLE: 0,
        EngineStatus.BUSY: 1,
        EngineStatus.DRAINING: 2,
        EngineStatus.UNAVAILABLE: 3,
    }[info.status]
