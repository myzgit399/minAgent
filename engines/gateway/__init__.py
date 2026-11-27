"""Engine Gateway: registry, dispatcher, durable store, event stream, artifacts.

Modules:
    registry    — ``EngineRegistry``: which engines exist, where, and what they can do
    store       — ``TaskStore``: SQLite task / event / artifact persistence
    events      — ``EventBus``: live per-task fan-out to SSE subscribers
    artifacts   — ``ArtifactStore``: inline bodies plus disk spill for large ones
    client      — ``EngineClient``: HTTP+SSE client used to reach an engine
    dispatcher  — ``TaskDispatcher``: submit / run / control / recover
    app         — ``create_gateway_app``: the HTTP+SSE API
"""

from __future__ import annotations

from engines.gateway.app import create_gateway_app, format_sse
from engines.gateway.artifacts import INLINE_LIMIT, ArtifactStore
from engines.gateway.client import EngineClient
from engines.gateway.dispatcher import TaskDispatcher
from engines.gateway.events import EventBus
from engines.gateway.registry import EngineRegistry
from engines.gateway.store import TaskStore, default_store_path

__all__ = [
    "create_gateway_app",
    "format_sse",
    "INLINE_LIMIT",
    "ArtifactStore",
    "EngineClient",
    "TaskDispatcher",
    "EventBus",
    "EngineRegistry",
    "TaskStore",
    "default_store_path",
]
