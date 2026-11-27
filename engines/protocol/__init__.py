"""Shared value types for the in-process engineering library.

After the engine process layer was retired, only the data types and state
machine consumed by the kept library modules remain (see
``docs/code-engine-session.md``). The HTTP contract/schema moved out with the
Gateway.
"""

from __future__ import annotations

from engines.protocol.errors import (
    ArtifactNotFound,
    EngineError,
    ErrorCode,
    EngineNotFound,
    EngineUnavailable,
    InvalidTransition,
    PermissionDenied,
    TaskNotControllable,
    TaskNotFound,
)
from engines.protocol.models import (
    Artifact,
    ArtifactKind,
    ControlRequest,
    EngineCapability,
    EngineContext,
    EngineInfo,
    EngineResult,
    EngineStatus,
    EventType,
    KnowledgeRef,
    ModelRequirement,
    PermissionLevel,
    ProjectInfo,
    Task,
    TaskControlAction,
    TaskEvent,
    TaskRequest,
    TaskState,
    isoformat,
    new_id,
    permission_at_least,
    utcnow,
)
from engines.protocol.states import (
    TERMINAL,
    allowed_from,
    can_transition,
    ensure_transition,
    is_terminal,
)

__all__ = [
    "Artifact",
    "ArtifactKind",
    "ControlRequest",
    "EngineCapability",
    "EngineContext",
    "EngineInfo",
    "EngineResult",
    "EngineStatus",
    "EventType",
    "KnowledgeRef",
    "ModelRequirement",
    "PermissionLevel",
    "ProjectInfo",
    "Task",
    "TaskControlAction",
    "TaskEvent",
    "TaskRequest",
    "TaskState",
    "isoformat",
    "new_id",
    "permission_at_least",
    "utcnow",
    "TERMINAL",
    "allowed_from",
    "can_transition",
    "ensure_transition",
    "is_terminal",
    "ArtifactNotFound",
    "EngineError",
    "EngineNotFound",
    "ErrorCode",
    "PermissionDenied",
    "TaskNotControllable",
    "EngineUnavailable",
    "InvalidTransition",
    "TaskNotFound",
]
