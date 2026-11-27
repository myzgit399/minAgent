"""Wire contract between the Engine Gateway and every engine.

Modules:
    models  — Pydantic wire models (task, event, artifact, context, capabilities)
    states  — the task state machine
    errors  — error codes and exception hierarchy
    schema  — the eight-API contract as data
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
from engines.protocol.schema import API_CONTRACT, contract_document, routes
from engines.protocol.states import (
    TERMINAL,
    allowed_from,
    can_transition,
    ensure_transition,
    is_terminal,
)

__all__ = [
    # models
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
    # states
    "TERMINAL",
    "allowed_from",
    "can_transition",
    "ensure_transition",
    "is_terminal",
    # errors
    "ArtifactNotFound",
    "EngineError",
    "EngineNotFound",
    "ErrorCode",
    "PermissionDenied",
    "TaskNotControllable",
    "EngineUnavailable",
    "InvalidTransition",
    "TaskNotFound",
    # schema
    "API_CONTRACT",
    "contract_document",
    "routes",
]
